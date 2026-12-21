#!/usr/bin/env python3
"""
Generate a self-contained static PWA / standalone HTML build for GitHub Pages,
Vercel, and Meta Muse (@Museshbot).

Usage:
    python3 export_muse.py                     # Export current DB -> ssalmeok-radar-muse.html
    python3 export_muse.py --scan              # Fresh 60-source live scan -> ssalmeok-radar-muse.html
    python3 export_muse.py --scan --out-dir dist  # Build dist/ (index.html, data.json, manifest.json, sw.js)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from app.db import BASE_DIR, get_conn, get_settings, init_db
from app.scrapers import run_scan, sync_sources_from_yaml

KST = timezone(timedelta(hours=9))
STATIC_DIR = BASE_DIR / "static"
STATIC_HTML = STATIC_DIR / "index.html"
OUT_HTML = BASE_DIR / "ssalmeok-radar-muse.html"


def kst_now() -> datetime:
    return datetime.now(KST)


def _compute_dday(due_str: str | None) -> tuple[str, int | None]:
    if not due_str:
        return "상시", None
    try:
        d = date.fromisoformat(due_str)
        diff = (d - kst_now().date()).days
        if diff < 0:
            return "마감", diff
        if diff == 0:
            return "D-DAY", 0
        return f"D-{diff}", diff
    except ValueError:
        return "상시", None


def build_snapshot_payload() -> dict[str, Any]:
    init_db()
    sync_sources_from_yaml()
    settings = get_settings()
    safe_settings = dict(settings)
    # Never expose private credentials or chat IDs in static builds
    for secret_key in ("naver_client_id", "naver_client_secret", "kakao_rest_api_key", "telegram_chat_id"):
        safe_settings[secret_key] = ""

    with get_conn() as conn:
        active_rows = conn.execute(
            """
            SELECT * FROM radar_items
            WHERE status = 'active' AND is_hidden = 0
            ORDER BY
                CASE WHEN kind = '경품·설문' THEN 0 ELSE 1 END,
                CASE WHEN due_date IS NULL THEN 1 ELSE 0 END,
                due_date ASC,
                confidence DESC,
                created_at DESC
            """
        ).fetchall()
        rejected_rows = conn.execute(
            """
            SELECT * FROM radar_items
            WHERE status != 'active' OR is_hidden = 1
            ORDER BY updated_at DESC
            LIMIT 40
            """
        ).fetchall()
        sources = [
            dict(r)
            for r in conn.execute(
                "SELECT id, name, track, adapter, url, enabled, health, last_found_count, last_passed_count, last_latency_ms, last_error "
                "FROM sources ORDER BY track ASC, last_passed_count DESC, name ASC"
            ).fetchall()
        ]
        runs = [
            dict(r)
            for r in conn.execute(
                "SELECT id, run_type, started_at, finished_at, fetched_count, merged_count, passed_count, rejected_count "
                "FROM scan_runs ORDER BY started_at DESC LIMIT 6"
            ).fetchall()
        ]

    def ser(row: Any) -> dict[str, Any]:
        d = dict(row)
        d_label, d_days = _compute_dday(d.get("due_date"))
        d["d_label"] = d_label
        d["d_days"] = d_days
        try:
            d["sources"] = json.loads(d.get("sources_json") or "[]")
        except Exception:
            d["sources"] = [d.get("src", "")]
        d["is_applied"] = False
        d["is_opened"] = False
        d["is_hidden"] = bool(d.get("is_hidden"))
        return d

    for s in sources:
        s["enabled"] = bool(s["enabled"])

    now_kst = kst_now()
    return {
        "exported_at": now_kst.strftime("%Y-%m-%d %H:%M KST"),
        "date": now_kst.strftime("%Y-%m-%d"),
        "repo_actions_url": os.environ.get(
            "REPO_ACTIONS_URL",
            "https://github.com/Hyeok127/ssalmeok-radar/actions/workflows/update-radar.yml",
        ),
        "items": [ser(r) for r in active_rows],
        "rejected": [ser(r) for r in rejected_rows],
        "sources": sources,
        "runs": runs,
        "tickets": [],
        "settings": safe_settings,
    }


STANDALONE_SHIM_JS = r"""
  <script>
    // =========================================================================
    // Static Cloud / Musebot Standalone API Shim (auto-fetches ./data.json + localStorage)
    // =========================================================================
    (function () {
      let DATA = window.__STANDALONE_DATA__;
      if (!DATA) return;

      const LS_KEY = "ssalmeok_radar_muse_v1";
      function loadStore() {
        try {
          const saved = JSON.parse(localStorage.getItem(LS_KEY) || "null");
          if (saved && typeof saved === "object") return saved;
        } catch (e) {}
        return {
          applied: {},
          opened: {},
          reports: {},
          restored: {},
          addedItems: [],
          tickets: DATA.tickets || [],
          sourceEnabled: {},
          settings: Object.assign({}, DATA.settings || {}),
        };
      }
      function saveStore(st) {
        try { localStorage.setItem(LS_KEY, JSON.stringify(st)); } catch (e) {}
      }

      function todayStr() {
        const now = new Date(Date.now() + 9 * 3600 * 1000);
        return now.toISOString().slice(0, 10);
      }
      function computeDday(dueStr) {
        if (!dueStr) return ["상시", null];
        const diff = Math.round((new Date(dueStr + "T00:00:00") - new Date(todayStr() + "T00:00:00")) / 86400000);
        if (isNaN(diff)) return ["상시", null];
        if (diff < 0) return ["마감", diff];
        if (diff === 0) return ["D-DAY", 0];
        return ["D-" + diff, diff];
      }
      function jsonResp(obj, status = 200) {
        return new Response(JSON.stringify(obj), {
          status,
          headers: { "Content-Type": "application/json" },
        });
      }

      const realFetch = window.fetch.bind(window);
      let initialRefreshPromise = null;
      async function refreshCloudData() {
        if (location.protocol === "file:") return false;
        try {
          const r = await realFetch("./data.json?ts=" + Date.now(), { cache: "no-store" });
          if (r.ok) {
            const fresh = await r.json();
            if (fresh && Array.isArray(fresh.items)) {
              DATA = fresh;
              window.__STANDALONE_DATA__ = fresh;
              return true;
            }
          }
        } catch (e) {}
        return false;
      }

      function getMergedItems(st) {
        const all = [...(st.addedItems || []), ...(DATA.items || [])];
        const restoredMap = st.restored || {};
        for (const r of (DATA.rejected || [])) {
          if (restoredMap[r.id]) all.unshift(Object.assign({}, r, { status: "active", is_hidden: false, reject_reason: "" }));
        }
        return all.map((raw) => {
          const it = Object.assign({}, raw);
          if (st.applied && Object.prototype.hasOwnProperty.call(st.applied, it.id)) it.is_applied = !!st.applied[it.id];
          if (st.opened && st.opened[it.id]) it.is_opened = true;
          const rep = st.reports && st.reports[it.id];
          if (rep === "hidden") it.is_hidden = true;
          else if (rep === "closed") { it.status = "expired"; it.reject_reason = "사용자 신고: 조기 마감"; }
          else if (rep === "auth_required") { it.status = "reported"; it.reject_reason = "사용자 신고: 인증/로그인 필요"; }
          const [dl, dd] = computeDday(it.due_date);
          it.d_label = dl;
          it.d_days = dd;
          return it;
        });
      }

      window.fetch = async function (input, init = {}) {
        const urlStr = typeof input === "string" ? input : input.url;
        if (!urlStr.startsWith("/api/")) return realFetch(input, init);

        if (!initialRefreshPromise) {
          initialRefreshPromise = refreshCloudData();
        }
        await initialRefreshPromise;

        const method = (init.method || "GET").toUpperCase();
        const body = init.body ? JSON.parse(init.body) : {};
        const st = loadStore();
        const path = urlStr.split("?")[0];

        if (path === "/api/radar" && method === "GET") {
          const items = getMergedItems(st).filter((i) => i.status === "active" && !i.is_hidden);
          const sources = (DATA.sources || []).map((s) => ({
            ...s,
            enabled: Object.prototype.hasOwnProperty.call(st.sourceEnabled || {}, s.id) ? !!st.sourceEnabled[s.id] : s.enabled,
          }));
          const active_total = items.length;
          const applied_total = items.filter((i) => i.is_applied).length;
          const prize_count = items.filter((i) => i.kind === "경품·설문").length;
          const exp_count = items.filter((i) => i.kind === "체험단").length;
          const urgent_count = items.filter((i) => !i.is_applied && i.d_days !== null && i.d_days >= 0 && i.d_days <= 2).length;
          const est_value_remaining = items.filter((i) => !i.is_applied).reduce((a, b) => a + (b.estimated_value || 0), 0);
          return jsonResp({
            date: DATA.date || todayStr(),
            scan_running: false,
            hud: {
              active_total,
              applied_total,
              prize_count,
              exp_count,
              urgent_count,
              est_value_remaining,
              last_scan_at: DATA.exported_at || "",
              sources_total: sources.length,
              sources_enabled: sources.filter((s) => s.enabled).length,
              sources_ok: sources.filter((s) => s.enabled && s.health === "ok").length,
            },
            items,
          });
        }

        if (path === "/api/radar/rejected" && method === "GET") {
          const userRejected = getMergedItems(st).filter((i) => i.status !== "active" || i.is_hidden);
          const baseRejected = (DATA.rejected || []).filter((r) => !(st.restored && st.restored[r.id]));
          return jsonResp({ items: [...userRejected, ...baseRejected].slice(0, 50) });
        }

        if (path === "/api/radar/direct" && method === "POST") {
          const id = "ev_u_" + Math.random().toString(36).slice(2, 10);
          const item = {
            id,
            canonical_url: body.url,
            kind: body.kind || "경품·설문",
            sub_tag: "직접등록",
            title: body.title || body.url,
            src: "직접 제보",
            sources: ["직접 제보"],
            source_count: 1,
            prize: "기프티콘·경품",
            estimated_value: 5000,
            due_date: body.due_date || null,
            announce_date: null,
            hint: body.hint || "",
            url: body.url,
            form_type: /docs\.google|forms\.gle/.test(body.url) ? "google_form" : (/naver\.me|form\.naver/.test(body.url) ? "naver_form" : "web"),
            barrier_flags: "none",
            confidence: 90,
            status: "active",
            reject_reason: "",
            is_applied: false,
            is_opened: false,
            is_hidden: false,
          };
          st.addedItems = st.addedItems || [];
          st.addedItems.unshift(item);
          saveStore(st);
          return jsonResp({ ok: true, item });
        }

        let m = path.match(/^\/api\/radar\/([^/]+)\/open$/);
        if (m && method === "POST") {
          st.opened = st.opened || {};
          st.opened[m[1]] = true;
          saveStore(st);
          return jsonResp({ ok: true });
        }

        m = path.match(/^\/api\/radar\/([^/]+)\/apply$/);
        if (m && method === "POST") {
          const id = m[1];
          const item = getMergedItems(st).find((x) => x.id === id);
          if (!item) return jsonResp({ detail: "항목 없음" }, 404);
          const next = body.applied !== undefined ? !!body.applied : !item.is_applied;
          st.applied = st.applied || {};
          st.applied[id] = next;
          let ticket_id = null;
          if (next && body.create_ticket !== false) {
            st.tickets = st.tickets || [];
            const ex = st.tickets.find((t) => t.radar_item_id === id);
            if (ex) {
              ticket_id = ex.id;
            } else {
              ticket_id = "tk_" + Math.random().toString(36).slice(2, 10);
              st.tickets.unshift({
                id: ticket_id,
                radar_item_id: id,
                title: item.title,
                prize: item.prize,
                prize_value: item.estimated_value || 0,
                src: item.src,
                applied_date: todayStr(),
                announce_date: item.announce_date || null,
                hint_memo: item.hint || "",
                url: item.url || "",
                result: "pending",
                is_received: false,
              });
            }
          }
          saveStore(st);
          return jsonResp({ ok: true, is_applied: next, ticket_id });
        }

        m = path.match(/^\/api\/radar\/([^/]+)\/report$/);
        if (m && method === "POST") {
          const id = m[1];
          st.reports = st.reports || {};
          st.restored = st.restored || {};
          if (body.reason === "restore") {
            delete st.reports[id];
            st.restored[id] = true;
          } else {
            st.reports[id] = body.reason;
            delete st.restored[id];
          }
          saveStore(st);
          return jsonResp({ ok: true });
        }

        if (path === "/api/tickets" && method === "GET") {
          const tks = (st.tickets || []).map((t) => {
            const [al, ad] = computeDday(t.announce_date);
            return Object.assign({}, t, { announce_d_label: t.announce_date ? al : "미정", announce_d_days: ad });
          });
          const today = todayStr();
          return jsonResp({
            date: today,
            summary: {
              total: tks.length,
              pending: tks.filter((t) => t.result === "pending").length,
              won: tks.filter((t) => t.result === "won").length,
              lost: tks.filter((t) => t.result === "lost").length,
              won_value: tks.filter((t) => t.result === "won").reduce((a, b) => a + Number(b.prize_value || 0), 0),
              today_announce: tks.filter((t) => t.result === "pending" && t.announce_date === today).length,
            },
            tickets: tks,
          });
        }
        if (path === "/api/tickets" && method === "POST") {
          const id = "tk_" + Math.random().toString(36).slice(2, 10);
          st.tickets = st.tickets || [];
          st.tickets.unshift({
            id,
            radar_item_id: null,
            title: body.title,
            prize: body.prize || "",
            prize_value: Number(body.prize_value || 0),
            src: body.src || "직접 등록",
            applied_date: body.applied_date || todayStr(),
            announce_date: body.announce_date || null,
            hint_memo: body.hint_memo || "",
            url: body.url || "",
            result: "pending",
            is_received: false,
          });
          saveStore(st);
          return jsonResp({ ok: true, id });
        }
        m = path.match(/^\/api\/tickets\/([^/]+)$/);
        if (m && method === "PATCH") {
          st.tickets = (st.tickets || []).map((t) => (t.id === m[1] ? Object.assign({}, t, body) : t));
          saveStore(st);
          return jsonResp({ ok: true });
        }
        if (m && method === "DELETE") {
          st.tickets = (st.tickets || []).filter((t) => t.id !== m[1]);
          saveStore(st);
          return jsonResp({ ok: true });
        }

        if (path === "/api/ops" && method === "GET") {
          const sources = (DATA.sources || []).map((s) => ({
            ...s,
            enabled: Object.prototype.hasOwnProperty.call(st.sourceEnabled || {}, s.id) ? !!st.sourceEnabled[s.id] : s.enabled,
          }));
          const byMonth = {};
          for (const t of (st.tickets || [])) {
            const mo = (t.applied_date || todayStr()).slice(0, 7);
            byMonth[mo] = byMonth[mo] || { month: mo, applied: 0, won: 0, won_value: 0 };
            byMonth[mo].applied += 1;
            if (t.result === "won") {
              byMonth[mo].won += 1;
              byMonth[mo].won_value += Number(t.prize_value || 0);
            }
          }
          return jsonResp({
            scan_running: false,
            sources,
            runs: DATA.runs || [],
            monthly: Object.values(byMonth),
            settings: st.settings || DATA.settings || {},
            schedules: [
              { time: "08:30", label: "GitHub Actions 클라우드 전수 스캔 (자동 배포)" },
              { time: "10:30", label: "수원/배송 체험단·쿠폰 클라우드 갱신" },
              { time: "18:00", label: "저녁 마감 임박·선착순 보충 스캔" },
            ],
          });
        }
        m = path.match(/^\/api\/ops\/sources\/([^/]+)$/);
        if (m && method === "PATCH") {
          st.sourceEnabled = st.sourceEnabled || {};
          st.sourceEnabled[m[1]] = !!body.enabled;
          saveStore(st);
          return jsonResp({ ok: true });
        }
        if (path === "/api/ops/settings" && method === "PUT") {
          st.settings = Object.assign({}, st.settings || {}, body);
          saveStore(st);
          return jsonResp({ ok: true, settings: st.settings });
        }
        if (path === "/api/ops/scan" && method === "POST") {
          const ok = await refreshCloudData();
          if (ok) {
            return jsonResp({
              ok: true,
              result: {
                fetched: (DATA.items || []).length + (DATA.rejected || []).length,
                passed: (DATA.items || []).length,
                merged: 0,
                rejected: (DATA.rejected || []).length,
                expired_cleaned: 0,
              },
            });
          }
          return jsonResp(
            { ok: false, detail: "클라우드 자동 갱신(매일 08:30·10:30·18:00)으로 최신화됩니다." },
            409
          );
        }
        if (path.startsWith("/api/ops/telegram/")) {
          return jsonResp({ ok: false, detail: { reason: "클라우드 정적 모드입니다. 로컬 서버(run.sh)에서 텔레그램 수동 발송이 가능합니다." } });
        }

        return jsonResp({ ok: true });
      };
    })();
  </script>
"""


def render_standalone_html(payload: dict[str, Any], hosted_pwa: bool = False) -> str:
    html = STATIC_HTML.read_text(encoding="utf-8")
    if hosted_pwa:
        html = html.replace('href="/manifest.json"', 'href="./manifest.json"')
        html = html.replace('register("/sw.js")', 'register("./sw.js")')
    else:
        html = html.replace('<link rel="manifest" href="/manifest.json" />', "")
        html = html.replace('navigator.serviceWorker.register("/sw.js").catch(() => {});', "")

    payload_json = json.dumps(payload, ensure_ascii=False).replace("</script>", "<\\/script>")
    inject = f"\n  <script>window.__STANDALONE_DATA__ = {payload_json};</script>\n{STANDALONE_SHIM_JS}\n  <script>"

    idx = html.rfind("  <script>")
    if idx == -1:
        raise RuntimeError("Could not find main <script> block in static/index.html")
    return html[:idx] + inject + html[idx + len("  <script>") :]


def export_outputs(out_dir: Path | None = None) -> list[Path]:
    payload = build_snapshot_payload()
    written: list[Path] = []
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        index_path = out_dir / "index.html"
        data_path = out_dir / "data.json"
        manifest_path = out_dir / "manifest.json"
        sw_path = out_dir / "sw.js"

        index_path.write_text(render_standalone_html(payload, hosted_pwa=True), encoding="utf-8")
        data_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest_src = (STATIC_DIR / "manifest.json").read_text(encoding="utf-8").replace('"/', '"./')
        manifest_path.write_text(manifest_src, encoding="utf-8")
        sw_path.write_text(
            'const CACHE_NAME = "ssalmeok-radar-pages-v1";\n'
            'self.addEventListener("install", () => self.skipWaiting());\n'
            'self.addEventListener("fetch", (e) => {\n'
            '  if (e.request.url.includes("data.json")) return;\n'
            '  e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));\n'
            '});\n',
            encoding="utf-8",
        )
        written.extend([index_path, data_path, manifest_path, sw_path])
    else:
        OUT_HTML.write_text(render_standalone_html(payload, hosted_pwa=False), encoding="utf-8")
        written.append(OUT_HTML)
    return written


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scan", action="store_true", help="Run full 60-source live scan before exporting")
    parser.add_argument("--out-dir", type=str, default="", help="Output directory for static site build (e.g. dist)")
    args = parser.parse_args()
    if args.scan:
        init_db()
        res = asyncio.run(run_scan("all"))
        print("Live scan:", json.dumps(res, ensure_ascii=False))
    target_dir = Path(args.out_dir) if args.out_dir else None
    paths = export_outputs(target_dir)
    for p in paths:
        print(f"Exported: {p} ({p.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
