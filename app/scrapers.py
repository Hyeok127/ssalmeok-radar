from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Any

import feedparser
import httpx
import yaml
from bs4 import BeautifulSoup

from .db import BASE_DIR, get_conn, get_settings, now_iso
from .verifier import (
    clean_text,
    evaluate_candidate,
    jaccard_similarity,
    normalize_url,
    title_tokens,
)

SOURCES_YAML = BASE_DIR / "sources.yaml"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

DIRECT_FORM_RE = re.compile(
    r"https?://(?:docs\.google\.com/forms/[^\s\"'<>]+|forms\.gle/[^\s\"'<>]+|"
    r"form\.naver\.com/[^\s\"'<>]+|naver\.me/[^\s\"'<>]+|moaform\.com/[^\s\"'<>]+|"
    r"walla\.my/[^\s\"'<>]+|tally\.so/[^\s\"'<>]+)",
    re.IGNORECASE,
)


def sync_sources_from_yaml() -> int:
    if not SOURCES_YAML.exists():
        return 0
    raw = yaml.safe_load(SOURCES_YAML.read_text(encoding="utf-8")) or {}
    items = raw.get("sources", [])

    # Also merge user custom Naver blogs from settings
    settings = get_settings()
    try:
        custom_blogs = json.loads(settings.get("custom_naver_blogs", "[]"))
    except Exception:
        custom_blogs = []
    for cb in custom_blogs:
        bid = re.sub(r"[^a-zA-Z0-9_-]", "", str(cb.get("blog_id", "")))
        bname = clean_text(str(cb.get("name", bid)))
        if bid:
            items.append(
                {
                    "id": f"rss_custom_{bid}",
                    "name": f"{bname} (커스텀 RSS)",
                    "track": "public_rss",
                    "adapter": "rss",
                    "url": f"https://rss.blog.naver.com/{bid}.xml",
                    "kind_default": "경품·설문",
                    "sub_tag_default": "커스텀RSS",
                    "config": {
                        "keyword_filter": [
                            "이벤트", "설문", "만족도", "퀴즈", "기프티콘",
                            "추첨", "체험", "무료", "경품", "응모", "쿠폰",
                        ]
                    },
                }
            )

    with get_conn() as conn:
        for s in items:
            cfg_json = json.dumps(s.get("config") or {}, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO sources (id, name, track, adapter, url, kind_default, sub_tag_default, config_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    track = excluded.track,
                    adapter = excluded.adapter,
                    url = excluded.url,
                    kind_default = excluded.kind_default,
                    sub_tag_default = excluded.sub_tag_default,
                    config_json = excluded.config_json
                """,
                (
                    s["id"],
                    s["name"],
                    s["track"],
                    s["adapter"],
                    s["url"],
                    s.get("kind_default", "경품·설문"),
                    s.get("sub_tag_default", "이벤트"),
                    cfg_json,
                ),
            )
    return len(items)


def _decode_response(resp: httpx.Response) -> str:
    ct = (resp.headers.get("content-type") or "").lower()
    if "euc-kr" in ct or "cp949" in ct:
        return resp.content.decode("cp949", errors="ignore")
    text = resp.text
    if "euc-kr" in text[:800].lower() and "charset=utf-8" not in ct:
        try:
            return resp.content.decode("cp949", errors="ignore")
        except Exception:
            pass
    return text


async def fetch_rss_source(client: httpx.AsyncClient, source: dict[str, Any]) -> list[dict[str, Any]]:
    cfg = json.loads(source.get("config_json") or "{}")
    kw_filter = [k.lower() for k in cfg.get("keyword_filter", [])]
    max_items = int(cfg.get("max_items", 20))

    resp = await client.get(source["url"], follow_redirects=True)
    resp.raise_for_status()
    feed = feedparser.parse(resp.content)

    results: list[dict[str, Any]] = []
    for entry in feed.entries[: max_items * 2]:
        title = clean_text(getattr(entry, "title", ""))
        link = getattr(entry, "link", "")
        summary_html = getattr(entry, "summary", "") or getattr(entry, "description", "") or ""
        summary_text = clean_text(BeautifulSoup(summary_html, "lxml").get_text(" ", strip=True))
        combined = f"{title} {summary_text}"

        if kw_filter and not any(k in combined.lower() for k in kw_filter):
            continue

        # Check if summary embeds a direct form URL
        m_form = DIRECT_FORM_RE.search(summary_html)
        target_url = m_form.group(0) if m_form else link
        results.append(
            {
                "title": title,
                "url": target_url,
                "canonical_url": target_url,
                "base_url": source["url"],
                "snippet": summary_text[:500],
                "kind": source["kind_default"],
                "sub_tag": source["sub_tag_default"],
                "src": source["name"],
                "track": source["track"],
            }
        )
        if len(results) >= max_items:
            break
    return results


async def fetch_html_list_source(client: httpx.AsyncClient, source: dict[str, Any]) -> list[dict[str, Any]]:
    cfg = json.loads(source.get("config_json") or "{}")
    href_pattern = cfg.get("href_regex", "")
    href_re = re.compile(href_pattern, re.IGNORECASE) if href_pattern else None
    kw_filter = [k.lower() for k in cfg.get("keyword_filter", [])]
    min_title_len = int(cfg.get("min_title_len", 6))
    max_items = int(cfg.get("max_items", 25))

    resp = await client.get(source["url"], follow_redirects=True)
    resp.raise_for_status()
    html = _decode_response(resp)
    soup = BeautifulSoup(html, "lxml")

    # Group anchors by normalized URL so we pick the real title instead of <img alt="campaign"> or date badge links!
    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        if href_re and not href_re.search(href):
            continue

        full_url = normalize_url(href, str(resp.url))
        if not full_url:
            continue

        txt = clean_text(a.get_text(" ", strip=True))
        if len(txt) < min_title_len:
            txt = clean_text(a.get("title", ""))
            if len(txt) < min_title_len:
                img = a.find("img", alt=True)
                alt = clean_text(img.get("alt", "")) if img else ""
                if len(alt) >= min_title_len and alt.lower() not in ("campaign", "image", "thumbnail", "banner"):
                    txt = alt

        parent = a.parent
        parent_txt = clean_text(parent.get_text(" ", strip=True)) if parent else ""
        if len(parent_txt) > 320:
            parent_txt = txt

        if full_url not in grouped:
            grouped[full_url] = {"texts": [], "snippets": []}
            order.append(full_url)
        if txt and txt.lower() not in ("campaign", "image", "상세보기", "더보기"):
            grouped[full_url]["texts"].append(txt)
        if parent_txt:
            grouped[full_url]["snippets"].append(parent_txt)

    results: list[dict[str, Any]] = []
    for full_url in order:
        info = grouped[full_url]
        cands = [t for t in info["texts"] if len(t) >= min_title_len]
        if not cands:
            continue
        # Prefer descriptive title over short "사이트명 MM.DD 마감" badges
        cands.sort(key=lambda s: (0 if re.match(r"^[가-힣A-Za-z]+\s+\d{1,2}\.\d{1,2}\s*마감$", s) else 1, len(s)), reverse=True)
        best_title = cands[0]
        extra_snippet = " ".join(dict.fromkeys(info["texts"] + info["snippets"]))[:450]

        if kw_filter:
            # For community boards, match keywords strictly against title so paid deals don't leak via sidebar text
            check_target = best_title.lower() if source["track"] == "community" else f"{best_title} {extra_snippet}".lower()
            if not any(k in check_target for k in kw_filter):
                continue

        results.append(
            {
                "title": best_title[:160],
                "url": full_url,
                "canonical_url": full_url,
                "base_url": str(resp.url),
                "snippet": extra_snippet,
                "kind": source["kind_default"],
                "sub_tag": source["sub_tag_default"],
                "src": source["name"],
                "track": source["track"],
            }
        )
        if len(results) >= max_items:
            break
    return results


async def fetch_search_api_source(
    client: httpx.AsyncClient, source: dict[str, Any], settings: dict[str, str]
) -> tuple[list[dict[str, Any]], str | None]:
    cfg = json.loads(source.get("config_json") or "{}")
    provider = cfg.get("provider", "")
    queries = cfg.get("queries", [])
    results: list[dict[str, Any]] = []

    if provider == "naver":
        cid = settings.get("naver_client_id", "").strip()
        csec = settings.get("naver_client_secret", "").strip()
        if not cid or not csec:
            return [], "skipped: 네이버 API 키 미설정"
        hdrs = {"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": csec}
        for q in queries:
            r = await client.get(
                "https://openapi.naver.com/v1/search/blog.json",
                params={"query": q, "display": 10, "sort": "date"},
                headers=hdrs,
            )
            r.raise_for_status()
            data = r.json()
            for item in data.get("items", []):
                title = clean_text(re.sub(r"<[^>]+>", "", item.get("title", "")))
                desc = clean_text(re.sub(r"<[^>]+>", "", item.get("description", "")))
                link = item.get("link", "")
                kind = "체험단" if "체험단" in q else "경품·설문"
                results.append(
                    {
                        "title": title,
                        "url": link,
                        "canonical_url": link,
                        "snippet": desc,
                        "kind": kind,
                        "sub_tag": "다이렉트폼" if kind == "경품·설문" else "체험단",
                        "src": f"네이버검색({item.get('bloggername', '블로그')})",
                        "track": "search",
                    }
                )
        return results, None

    if provider == "kakao":
        kkey = settings.get("kakao_rest_api_key", "").strip()
        if not kkey:
            return [], "skipped: 카카오 API 키 미설정"
        hdrs = {"Authorization": f"KakaoAK {kkey}"}
        for q in queries:
            r = await client.get(
                "https://dapi.kakao.com/v2/search/blog",
                params={"query": q, "size": 10, "sort": "recency"},
                headers=hdrs,
            )
            r.raise_for_status()
            data = r.json()
            for doc in data.get("documents", []):
                title = clean_text(re.sub(r"<[^>]+>", "", doc.get("title", "")))
                desc = clean_text(re.sub(r"<[^>]+>", "", doc.get("contents", "")))
                link = doc.get("url", "")
                kind = "체험단" if "체험단" in q else "경품·설문"
                results.append(
                    {
                        "title": title,
                        "url": link,
                        "canonical_url": link,
                        "snippet": desc,
                        "kind": kind,
                        "sub_tag": "다이렉트폼" if kind == "경품·설문" else "체험단",
                        "src": f"카카오검색({doc.get('blogname', '블로그')})",
                        "track": "search",
                    }
                )
        return results, None

    return [], "skipped: 알 수 없는 검색 제공자"


def upsert_evaluated_items(items: list[dict[str, Any]]) -> dict[str, int]:
    """Cross-source deduplication + upsert preserving user state."""
    ts = now_iso()
    passed = 0
    merged = 0
    rejected = 0

    with get_conn() as conn:
        # Load existing active/review titles for similarity merge
        existing_rows = conn.execute(
            "SELECT id, canonical_url, title, sources_json, source_count, hint, prize, due_date, announce_date, confidence "
            "FROM radar_items WHERE status IN ('active', 'review')"
        ).fetchall()
        existing_by_url = {r["canonical_url"]: dict(r) for r in existing_rows}
        existing_tokens = [(r["id"], r["canonical_url"], title_tokens(r["title"])) for r in existing_rows]

        for ev in items:
            if ev["status"] != "active":
                rejected += 1
                # Store rejected/expired items for Ops inspection (unless already active)
                conn.execute(
                    """
                    INSERT INTO radar_items (
                        id, canonical_url, kind, sub_tag, title, src, sources_json, source_count,
                        prize, estimated_value, due_date, announce_date, hint, url,
                        form_type, barrier_flags, confidence, status, reject_reason,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(canonical_url) DO NOTHING
                    """,
                    (
                        ev["id"], ev["canonical_url"], ev["kind"], ev["sub_tag"], ev["title"],
                        ev["src"], json.dumps([ev["src"]], ensure_ascii=False),
                        ev["prize"], ev["estimated_value"], ev["due_date"], ev["announce_date"],
                        ev["hint"], ev["url"], ev["form_type"], ev["barrier_flags"],
                        ev["confidence"], ev["status"], ev["reject_reason"], ts, ts,
                    ),
                )
                continue

            # Exact URL match or fuzzy title match
            matched_url = ev["canonical_url"] if ev["canonical_url"] in existing_by_url else None
            if not matched_url:
                cand_toks = title_tokens(ev["title"])
                if len(cand_toks) >= 3:
                    for _, ex_url, ex_toks in existing_tokens:
                        if jaccard_similarity(cand_toks, ex_toks) >= 0.78:
                            matched_url = ex_url
                            break

            if matched_url and matched_url in existing_by_url:
                ex = existing_by_url[matched_url]
                srcs = json.loads(ex["sources_json"] or "[]")
                if ev["src"] not in srcs:
                    srcs.append(ev["src"])
                new_src_cnt = len(srcs)
                new_conf = min(99, max(ex["confidence"], ev["confidence"]) + (3 if new_src_cnt > ex["source_count"] else 0))
                new_hint = ex["hint"] or ev["hint"]
                new_prize = ex["prize"] if len(ex["prize"] or "") >= len(ev["prize"] or "") else ev["prize"]
                new_due = ex["due_date"] or ev["due_date"]
                new_ann = ex["announce_date"] or ev["announce_date"]

                conn.execute(
                    """
                    UPDATE radar_items
                    SET sources_json = ?, source_count = ?, confidence = ?,
                        hint = ?, prize = ?, due_date = ?, announce_date = ?, updated_at = ?
                    WHERE canonical_url = ?
                    """,
                    (
                        json.dumps(srcs, ensure_ascii=False), new_src_cnt, new_conf,
                        new_hint, new_prize, new_due, new_ann, ts, matched_url,
                    ),
                )
                ex["sources_json"] = json.dumps(srcs, ensure_ascii=False)
                ex["source_count"] = new_src_cnt
                merged += 1
            else:
                srcs_json = json.dumps([ev["src"]], ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO radar_items (
                        id, canonical_url, kind, sub_tag, title, src, sources_json, source_count,
                        prize, estimated_value, due_date, announce_date, hint, url,
                        form_type, barrier_flags, confidence, status, reject_reason,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(canonical_url) DO UPDATE SET
                        title = excluded.title,
                        prize = CASE WHEN length(excluded.prize) > length(radar_items.prize) THEN excluded.prize ELSE radar_items.prize END,
                        due_date = COALESCE(radar_items.due_date, excluded.due_date),
                        announce_date = COALESCE(radar_items.announce_date, excluded.announce_date),
                        hint = CASE WHEN radar_items.hint = '' THEN excluded.hint ELSE radar_items.hint END,
                        status = CASE WHEN radar_items.status IN ('reported', 'expired') THEN radar_items.status ELSE excluded.status END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        ev["id"], ev["canonical_url"], ev["kind"], ev["sub_tag"], ev["title"],
                        ev["src"], srcs_json, ev["prize"], ev["estimated_value"], ev["due_date"],
                        ev["announce_date"], ev["hint"], ev["url"], ev["form_type"],
                        ev["barrier_flags"], ev["confidence"], ev["status"], ev["reject_reason"],
                        ts, ts,
                    ),
                )
                existing_by_url[ev["canonical_url"]] = {
                    "id": ev["id"],
                    "canonical_url": ev["canonical_url"],
                    "title": ev["title"],
                    "sources_json": srcs_json,
                    "source_count": 1,
                    "hint": ev["hint"],
                    "prize": ev["prize"],
                    "due_date": ev["due_date"],
                    "announce_date": ev["announce_date"],
                    "confidence": ev["confidence"],
                }
                existing_tokens.append((ev["id"], ev["canonical_url"], title_tokens(ev["title"])))
                passed += 1

    return {"passed": passed, "merged": merged, "rejected": rejected}


async def run_scan(track: str = "all") -> dict[str, Any]:
    """Execute async multi-source scan with circuit breaker & logging."""
    sync_sources_from_yaml()
    settings = get_settings()
    run_id = "scan_" + uuid.uuid4().hex[:10]
    started = now_iso()

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO scan_runs (id, run_type, started_at, status) VALUES (?, ?, ?, 'running')",
            (run_id, track, started),
        )
        if track == "all":
            rows = conn.execute("SELECT * FROM sources WHERE enabled = 1").fetchall()
        elif track == "morning_prize":
            rows = conn.execute(
                "SELECT * FROM sources WHERE enabled = 1 AND track IN ('prize_survey', 'public_rss', 'community', 'search')"
            ).fetchall()
        elif track == "mid_exp":
            rows = conn.execute(
                "SELECT * FROM sources WHERE enabled = 1 AND track IN ('experience', 'community')"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM sources WHERE enabled = 1 AND track = ?", (track,)
            ).fetchall()
        sources = [dict(r) for r in rows]

    sem = asyncio.Semaphore(12)
    all_evaluated: list[dict[str, Any]] = []
    source_logs: list[dict[str, Any]] = []
    total_fetched = 0

    async def process_source(client: httpx.AsyncClient, src: dict[str, Any]) -> None:
        nonlocal total_fetched
        t0 = time.perf_counter()
        async with sem:
            try:
                adapter = src["adapter"]
                skip_msg = None
                if adapter == "rss":
                    raw_items = await fetch_rss_source(client, src)
                elif adapter == "html_list":
                    raw_items = await fetch_html_list_source(client, src)
                elif adapter == "search_api":
                    raw_items, skip_msg = await fetch_search_api_source(client, src, settings)
                else:
                    raw_items = []

                latency_ms = int((time.perf_counter() - t0) * 1000)
                if skip_msg:
                    source_logs.append(
                        {
                            "source_id": src["id"],
                            "status": "skipped",
                            "found": 0,
                            "passed": 0,
                            "latency_ms": latency_ms,
                            "error": skip_msg,
                        }
                    )
                    return

                total_fetched += len(raw_items)
                evaluated = [evaluate_candidate(r, settings) for r in raw_items]
                pass_cnt = sum(1 for e in evaluated if e["status"] == "active")
                all_evaluated.extend(evaluated)
                source_logs.append(
                    {
                        "source_id": src["id"],
                        "status": "ok",
                        "found": len(raw_items),
                        "passed": pass_cnt,
                        "latency_ms": latency_ms,
                        "error": "",
                    }
                )
            except Exception as e:
                latency_ms = int((time.perf_counter() - t0) * 1000)
                source_logs.append(
                    {
                        "source_id": src["id"],
                        "status": "error",
                        "found": 0,
                        "passed": 0,
                        "latency_ms": latency_ms,
                        "error": f"{type(e).__name__}: {str(e)[:120]}",
                    }
                )

    async with httpx.AsyncClient(headers=HEADERS, timeout=12.0, verify=False) as client:
        await asyncio.gather(*(process_source(client, s) for s in sources))

    counts = upsert_evaluated_items(all_evaluated)
    finished = now_iso()

    # Record logs and update circuit breaker states
    with get_conn() as conn:
        for lg in source_logs:
            conn.execute(
                """
                INSERT INTO source_run_logs (scan_run_id, source_id, status, found_count, passed_count, latency_ms, error_msg, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, lg["source_id"], lg["status"], lg["found"], lg["passed"], lg["latency_ms"], lg["error"], finished),
            )
            if lg["status"] == "ok":
                conn.execute(
                    """
                    UPDATE sources
                    SET health = 'ok', fail_streak = 0, last_ok_at = ?, last_error = '',
                        last_found_count = ?, last_passed_count = ?, last_latency_ms = ?
                    WHERE id = ?
                    """,
                    (finished, lg["found"], lg["passed"], lg["latency_ms"], lg["source_id"]),
                )
            elif lg["status"] == "error":
                conn.execute(
                    """
                    UPDATE sources
                    SET fail_streak = fail_streak + 1,
                        health = CASE WHEN fail_streak + 1 >= 3 THEN 'degraded' ELSE 'ok' END,
                        last_error = ?, last_latency_ms = ?
                    WHERE id = ?
                    """,
                    (lg["error"], lg["latency_ms"], lg["source_id"]),
                )
            elif lg["status"] == "skipped":
                conn.execute(
                    "UPDATE sources SET last_error = ? WHERE id = ?",
                    (lg["error"], lg["source_id"]),
                )

        summary = {
            "sources_total": len(sources),
            "sources_ok": sum(1 for l in source_logs if l["status"] == "ok"),
            "sources_err": sum(1 for l in source_logs if l["status"] == "error"),
            "sources_skipped": sum(1 for l in source_logs if l["status"] == "skipped"),
            "fetched": total_fetched,
            **counts,
        }
        conn.execute(
            """
            UPDATE scan_runs
            SET finished_at = ?, status = 'done',
                fetched_count = ?, merged_count = ?, passed_count = ?, rejected_count = ?,
                summary_json = ?
            WHERE id = ?
            """,
            (
                finished, total_fetched, counts["merged"], counts["passed"],
                counts["rejected"], json.dumps(summary, ensure_ascii=False), run_id,
            ),
        )

    return {"run_id": run_id, "track": track, **summary}


async def run_cleanup_scan() -> dict[str, Any]:
    """Expire past-due items cleanly."""
    today = date.today().isoformat()
    ts = now_iso()
    with get_conn() as conn:
        cur = conn.execute(
            """
            UPDATE radar_items
            SET status = 'expired', reject_reason = '마감일 경과 자동 정리', updated_at = ?
            WHERE status = 'active' AND due_date IS NOT NULL AND due_date < ?
            """,
            (ts, today),
        )
        expired_cnt = cur.rowcount
    return {"expired_cleaned": expired_cnt, "checked_at": ts}


async def analyze_and_add_direct_url(
    url: str,
    kind: str | None = None,
    title_override: str | None = None,
    prize_override: str | None = None,
    hint_override: str | None = None,
    due_override: str | None = None,
) -> dict[str, Any]:
    """DirectUrlAdapter: fetch live page, parse metadata, validate, and upsert."""
    settings = get_settings()
    norm = normalize_url(url)
    if not norm:
        raise ValueError("유효한 http/https URL을 입력해 주세요.")

    fetched_title = ""
    snippet = ""
    final_url = norm

    try:
        async with httpx.AsyncClient(headers=HEADERS, timeout=10.0, verify=False) as client:
            r = await client.get(norm, follow_redirects=True)
            final_url = normalize_url(str(r.url)) or norm
            html = _decode_response(r)
            soup = BeautifulSoup(html, "lxml")
            og_title = soup.find("meta", property="og:title")
            og_desc = soup.find("meta", property="og:description")
            meta_desc = soup.find("meta", attrs={"name": "description"})
            fetched_title = clean_text(
                (og_title.get("content") if og_title else "")
                or (soup.title.string if soup.title and soup.title.string else "")
            )
            body_txt = clean_text(soup.get_text(" ", strip=True))[:1500]
            snippet = clean_text(
                " ".join(
                    filter(
                        None,
                        [
                            og_desc.get("content") if og_desc else "",
                            meta_desc.get("content") if meta_desc else "",
                            body_txt,
                        ],
                    )
                )
            )
    except Exception as e:
        snippet = f"직접 등록 (페이지 미리보기 생략: {type(e).__name__})"

    ev = evaluate_candidate(
        {
            "title": title_override or fetched_title or final_url,
            "url": final_url,
            "canonical_url": final_url,
            "snippet": snippet,
            "kind": kind or "경품·설문",
            "sub_tag": "직접등록",
            "src": "직접 제보",
            "prize": prize_override or "",
            "hint": hint_override or "",
            "due_date": due_override,
            "track": "direct",
        },
        settings,
    )
    # Direct user additions stay active unless user explicitly wants them hidden
    if ev["status"] != "active" and title_override:
        ev["status"] = "active"
        ev["reject_reason"] = ""

    upsert_evaluated_items([ev])
    return ev
