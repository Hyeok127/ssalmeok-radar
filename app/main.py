from __future__ import annotations

import asyncio
import json
import re
import uuid
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .db import (
    BASE_DIR,
    get_conn,
    get_settings,
    init_db,
    now_iso,
    today_str,
    update_settings,
)
from .models import (
    CustomBlogRequest,
    DirectUrlRequest,
    ReportItemRequest,
    ScanTriggerRequest,
    SourceToggleRequest,
    TicketCreateRequest,
    TicketUpdateRequest,
    ToggleApplyRequest,
)
from .scrapers import (
    analyze_and_add_direct_url,
    run_cleanup_scan,
    run_scan,
    sync_sources_from_yaml,
)
from .telegram_bridge import (
    build_daily_briefing_text,
    send_announce_reminders,
    send_telegram_message,
)

STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

scan_lock = asyncio.Lock()
scheduler = AsyncIOScheduler(timezone="Asia/Seoul")


async def _scheduled_morning_prize() -> None:
    async with scan_lock:
        res = await run_scan("morning_prize")
    send_telegram_message(build_daily_briefing_text(res))


async def _scheduled_mid_exp() -> None:
    async with scan_lock:
        res = await run_scan("mid_exp")
    send_telegram_message(build_daily_briefing_text(res))


async def _scheduled_cleanup() -> None:
    await run_cleanup_scan()


async def _scheduled_announce_reminder() -> None:
    send_announce_reminders()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    sync_sources_from_yaml()
    scheduler.add_job(_scheduled_cleanup, CronTrigger(hour=7, minute=30), id="cleanup_0730", replace_existing=True)
    scheduler.add_job(_scheduled_morning_prize, CronTrigger(hour=8, minute=30), id="prize_0830", replace_existing=True)
    scheduler.add_job(_scheduled_announce_reminder, CronTrigger(hour=9, minute=0), id="announce_0900", replace_existing=True)
    scheduler.add_job(_scheduled_mid_exp, CronTrigger(hour=10, minute=30), id="exp_1030", replace_existing=True)
    scheduler.start()
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="쌀먹 레이더 (Ssalmeok Radar)", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _compute_dday(due_str: str | None) -> tuple[str, int | None]:
    if not due_str:
        return "상시", None
    try:
        d = date.fromisoformat(due_str)
        diff = (d - date.today()).days
        if diff < 0:
            return "마감", diff
        if diff == 0:
            return "D-DAY", 0
        return f"D-{diff}", diff
    except ValueError:
        return "상시", None


def _serialize_radar_row(row: Any) -> dict[str, Any]:
    d = dict(row)
    d_label, d_days = _compute_dday(d.get("due_date"))
    d["d_label"] = d_label
    d["d_days"] = d_days
    try:
        d["sources"] = json.loads(d.get("sources_json") or "[]")
    except Exception:
        d["sources"] = [d.get("src", "")]
    d["is_applied"] = bool(d.get("is_applied"))
    d["is_opened"] = bool(d.get("is_opened"))
    d["is_hidden"] = bool(d.get("is_hidden"))
    return d


@app.get("/")
async def serve_index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/manifest.json")
async def serve_manifest():
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def serve_sw():
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")


# ============================================================
# Radar API
# ============================================================
@app.get("/api/radar")
async def list_radar_items(
    kind: str = Query("all"),
    include_hidden: bool = Query(False),
):
    with get_conn() as conn:
        sql = "SELECT * FROM radar_items WHERE status = 'active'"
        params: list[Any] = []
        if not include_hidden:
            sql += " AND is_hidden = 0"
        if kind != "all":
            sql += " AND kind = ?"
            params.append(kind)
        sql += """
            ORDER BY
                is_applied ASC,
                CASE WHEN kind = '경품·설문' THEN 0 ELSE 1 END,
                CASE WHEN due_date IS NULL THEN 1 ELSE 0 END,
                due_date ASC,
                confidence DESC,
                created_at DESC
        """
        rows = conn.execute(sql, params).fetchall()
        items = [_serialize_radar_row(r) for r in rows]

        last_scan = conn.execute(
            "SELECT * FROM scan_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        src_stats = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS enabled_cnt,
                SUM(CASE WHEN enabled = 1 AND health = 'ok' THEN 1 ELSE 0 END) AS ok_cnt
            FROM sources
            """
        ).fetchone()

    active_total = len(items)
    applied_total = sum(1 for i in items if i["is_applied"])
    prize_cnt = sum(1 for i in items if i["kind"] == "경품·설문")
    exp_cnt = sum(1 for i in items if i["kind"] == "체험단")
    urgent_cnt = sum(
        1 for i in items if not i["is_applied"] and i["d_days"] is not None and 0 <= i["d_days"] <= 2
    )
    est_remaining = sum(i["estimated_value"] for i in items if not i["is_applied"])

    return {
        "date": today_str(),
        "scan_running": scan_lock.locked(),
        "hud": {
            "active_total": active_total,
            "applied_total": applied_total,
            "prize_count": prize_cnt,
            "exp_count": exp_cnt,
            "urgent_count": urgent_cnt,
            "est_value_remaining": est_remaining,
            "last_scan_at": last_scan["finished_at"] or last_scan["started_at"] if last_scan else None,
            "sources_total": src_stats["total"] or 0,
            "sources_enabled": src_stats["enabled_cnt"] or 0,
            "sources_ok": src_stats["ok_cnt"] or 0,
        },
        "items": items,
    }


@app.get("/api/radar/rejected")
async def list_rejected_items(limit: int = Query(60, ge=1, le=200)):
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM radar_items
            WHERE status != 'active' OR is_hidden = 1
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return {"items": [_serialize_radar_row(r) for r in rows]}


@app.post("/api/radar/direct")
async def add_direct_url(req: DirectUrlRequest):
    try:
        ev = await analyze_and_add_direct_url(
            url=req.url,
            kind=req.kind,
            title_override=req.title,
            prize_override=req.prize,
            hint_override=req.hint,
            due_override=req.due_date,
        )
        return {"ok": True, "item": ev}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/radar/{item_id}/open")
async def mark_item_opened(item_id: str):
    ts = now_iso()
    with get_conn() as conn:
        conn.execute(
            "UPDATE radar_items SET is_opened = 1, opened_at = ?, updated_at = ? WHERE id = ?",
            (ts, ts, item_id),
        )
    return {"ok": True}


@app.post("/api/radar/{item_id}/apply")
async def toggle_apply(item_id: str, req: ToggleApplyRequest):
    ts = now_iso()
    today = today_str()
    created_ticket_id = None

    with get_conn() as conn:
        row = conn.execute("SELECT * FROM radar_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="항목을 찾을 수 없습니다.")

        new_applied = (not bool(row["is_applied"])) if req.applied is None else req.applied
        conn.execute(
            "UPDATE radar_items SET is_applied = ?, applied_at = ?, updated_at = ? WHERE id = ?",
            (1 if new_applied else 0, ts if new_applied else None, ts, item_id),
        )

        if new_applied and req.create_ticket:
            existing_t = conn.execute(
                "SELECT id FROM entry_tickets WHERE radar_item_id = ?", (item_id,)
            ).fetchone()
            if not existing_t:
                tid = "tk_" + uuid.uuid4().hex[:10]
                conn.execute(
                    """
                    INSERT INTO entry_tickets (
                        id, radar_item_id, title, prize, prize_value, src,
                        applied_date, announce_date, hint_memo, url, result,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        tid, item_id, row["title"], row["prize"], row["estimated_value"],
                        row["src"], today, row["announce_date"], row["hint"], row["url"],
                        ts, ts,
                    ),
                )
                created_ticket_id = tid
            else:
                created_ticket_id = existing_t["id"]

    return {"ok": True, "is_applied": new_applied, "ticket_id": created_ticket_id}


@app.post("/api/radar/{item_id}/report")
async def report_item(item_id: str, req: ReportItemRequest):
    ts = now_iso()
    with get_conn() as conn:
        if req.reason == "restore":
            conn.execute(
                "UPDATE radar_items SET status = 'active', is_hidden = 0, reject_reason = '', updated_at = ? WHERE id = ?",
                (ts, item_id),
            )
        elif req.reason == "hidden":
            conn.execute(
                "UPDATE radar_items SET is_hidden = 1, updated_at = ? WHERE id = ?",
                (ts, item_id),
            )
        elif req.reason == "closed":
            conn.execute(
                "UPDATE radar_items SET status = 'expired', reject_reason = '사용자 신고: 조기 마감', updated_at = ? WHERE id = ?",
                (ts, item_id),
            )
        elif req.reason == "auth_required":
            conn.execute(
                "UPDATE radar_items SET status = 'reported', reject_reason = '사용자 신고: 로그인/본인인증 필요', updated_at = ? WHERE id = ?",
                (ts, item_id),
            )
        else:
            raise HTTPException(status_code=400, detail="알 수 없는 신고 사유")
    return {"ok": True}


# ============================================================
# Entry Note (Tickets) API
# ============================================================
@app.get("/api/tickets")
async def list_tickets():
    today = today_str()
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM entry_tickets
            ORDER BY
                CASE WHEN result = 'pending' THEN 0 WHEN result = 'won' THEN 1 ELSE 2 END,
                CASE WHEN announce_date IS NULL OR announce_date = '' THEN 1 ELSE 0 END,
                announce_date ASC,
                applied_date DESC,
                created_at DESC
            """
        ).fetchall()
    tickets = []
    for r in rows:
        t = dict(r)
        t["is_received"] = bool(t.get("is_received"))
        d_label, d_days = _compute_dday(t.get("announce_date"))
        t["announce_d_label"] = d_label if t.get("announce_date") else "미정"
        t["announce_d_days"] = d_days
        tickets.append(t)

    summary = {
        "total": len(tickets),
        "pending": sum(1 for t in tickets if t["result"] == "pending"),
        "won": sum(1 for t in tickets if t["result"] == "won"),
        "lost": sum(1 for t in tickets if t["result"] == "lost"),
        "won_value": sum(t["prize_value"] for t in tickets if t["result"] == "won"),
        "today_announce": sum(
            1 for t in tickets if t["result"] == "pending" and t.get("announce_date") == today
        ),
    }
    return {"date": today, "summary": summary, "tickets": tickets}


@app.post("/api/tickets")
async def create_ticket(req: TicketCreateRequest):
    ts = now_iso()
    tid = "tk_" + uuid.uuid4().hex[:10]
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO entry_tickets (
                id, radar_item_id, title, prize, prize_value, src,
                applied_date, announce_date, hint_memo, url, result,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                tid, req.radar_item_id, req.title, req.prize, req.prize_value,
                req.src, req.applied_date or today_str(), req.announce_date or None,
                req.hint_memo, req.url, ts, ts,
            ),
        )
    return {"ok": True, "id": tid}


@app.patch("/api/tickets/{ticket_id}")
async def update_ticket(ticket_id: str, req: TicketUpdateRequest):
    ts = now_iso()
    fields: list[str] = []
    vals: list[Any] = []
    data = req.model_dump(exclude_none=True)
    if "result" in data and data["result"] not in ("pending", "won", "lost"):
        raise HTTPException(status_code=400, detail="result must be pending | won | lost")
    for k, v in data.items():
        if k == "is_received":
            v = 1 if v else 0
        fields.append(f"{k} = ?")
        vals.append(v)
    if not fields:
        return {"ok": True}
    fields.append("updated_at = ?")
    vals.extend([ts, ticket_id])
    with get_conn() as conn:
        cur = conn.execute(f"UPDATE entry_tickets SET {', '.join(fields)} WHERE id = ?", vals)
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="티켓을 찾을 수 없습니다.")
    return {"ok": True}


@app.delete("/api/tickets/{ticket_id}")
async def delete_ticket(ticket_id: str):
    with get_conn() as conn:
        conn.execute("DELETE FROM entry_tickets WHERE id = ?", (ticket_id,))
    return {"ok": True}


# ============================================================
# Ops, Sources, Settings, Telegram API
# ============================================================
@app.get("/api/ops")
async def get_ops_overview():
    sync_sources_from_yaml()
    settings = get_settings()
    with get_conn() as conn:
        sources = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM sources ORDER BY track ASC, last_passed_count DESC, name ASC"
            ).fetchall()
        ]
        runs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM scan_runs ORDER BY started_at DESC LIMIT 12"
            ).fetchall()
        ]
        monthly = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    substr(applied_date, 1, 7) AS month,
                    COUNT(*) AS applied,
                    SUM(CASE WHEN result = 'won' THEN 1 ELSE 0 END) AS won,
                    SUM(CASE WHEN result = 'won' THEN prize_value ELSE 0 END) AS won_value
                FROM entry_tickets
                GROUP BY substr(applied_date, 1, 7)
                ORDER BY month DESC
                LIMIT 6
                """
            ).fetchall()
        ]
    for s in sources:
        s["enabled"] = bool(s["enabled"])
    return {
        "scan_running": scan_lock.locked(),
        "sources": sources,
        "runs": runs,
        "monthly": monthly,
        "settings": settings,
        "schedules": [
            {"time": "07:30", "label": "조기 마감·링크 청소"},
            {"time": "08:30", "label": "경품·설문·공공RSS 메인 스캔 + 텔레그램 브리핑"},
            {"time": "09:00", "label": "당첨 발표일 D-Day 티켓 리마인더"},
            {"time": "10:30", "label": "수원/배송 체험단·쿠폰 스캔 + 텔레그램 브리핑"},
        ],
    }


@app.post("/api/ops/scan")
async def trigger_scan(req: ScanTriggerRequest):
    if scan_lock.locked():
        return JSONResponse(status_code=409, content={"ok": False, "detail": "이미 스캔이 진행 중입니다."})
    async with scan_lock:
        if req.track == "cleanup":
            res = await run_cleanup_scan()
        else:
            res = await run_scan(req.track)
    tg_res = None
    if req.notify_telegram:
        tg_res = send_telegram_message(build_daily_briefing_text(res))
    return {"ok": True, "result": res, "telegram": tg_res}


@app.patch("/api/ops/sources/{source_id}")
async def toggle_source(source_id: str, req: SourceToggleRequest):
    with get_conn() as conn:
        conn.execute(
            "UPDATE sources SET enabled = ? WHERE id = ?",
            (1 if req.enabled else 0, source_id),
        )
    return {"ok": True}


@app.post("/api/ops/custom-blogs")
async def add_custom_blog(req: CustomBlogRequest):
    bid = re.sub(r"[^a-zA-Z0-9_-]", "", req.blog_id.strip())
    if not bid:
        raise HTTPException(status_code=400, detail="올바른 네이버 블로그 ID를 입력하세요.")
    settings = get_settings()
    blogs = json.loads(settings.get("custom_naver_blogs", "[]"))
    if not any(b.get("blog_id") == bid for b in blogs):
        blogs.append({"blog_id": bid, "name": req.name.strip() or bid})
    update_settings({"custom_naver_blogs": blogs})
    sync_sources_from_yaml()
    return {"ok": True, "custom_naver_blogs": blogs}


@app.delete("/api/ops/custom-blogs/{blog_id}")
async def remove_custom_blog(blog_id: str):
    settings = get_settings()
    blogs = json.loads(settings.get("custom_naver_blogs", "[]"))
    blogs = [b for b in blogs if b.get("blog_id") != blog_id]
    update_settings({"custom_naver_blogs": blogs})
    with get_conn() as conn:
        conn.execute("DELETE FROM sources WHERE id = ?", (f"rss_custom_{blog_id}",))
    return {"ok": True, "custom_naver_blogs": blogs}


@app.put("/api/ops/settings")
async def save_settings(payload: dict[str, Any]):
    updated = update_settings(payload)
    sync_sources_from_yaml()
    return {"ok": True, "settings": updated}


@app.post("/api/ops/telegram/briefing")
async def push_telegram_briefing():
    text = build_daily_briefing_text()
    res = send_telegram_message(text)
    return {"ok": res.get("ok", False), "detail": res, "preview": text}


@app.post("/api/ops/telegram/reminders")
async def push_telegram_reminders():
    res = send_announce_reminders()
    return {"ok": res.get("ok", False), "detail": res}
