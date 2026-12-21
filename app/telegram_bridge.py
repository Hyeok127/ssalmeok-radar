from __future__ import annotations

import subprocess
from datetime import date
from pathlib import Path
from typing import Any

from .db import get_conn, get_settings

SEND_SCRIPT = Path.home() / ".gemini/config/skills/geminishkbot-telegram/scripts/send.py"


def send_telegram_message(text: str, chat_id: str | None = None) -> dict[str, Any]:
    settings = get_settings()
    if settings.get("telegram_enabled", "true") != "true":
        return {"ok": False, "reason": "telegram_disabled"}
    target = chat_id or settings.get("telegram_chat_id", "").strip()
    if not target:
        return {"ok": False, "reason": "telegram_chat_id_not_set"}
    if not SEND_SCRIPT.exists():
        return {"ok": False, "reason": f"send.py not found at {SEND_SCRIPT}"}
    try:
        proc = subprocess.run(
            ["python3", str(SEND_SCRIPT), str(target), "--text", text],
            capture_output=True,
            text=True,
            timeout=20,
        )
        ok = proc.returncode == 0 and "True" in proc.stdout
        return {"ok": ok, "stdout": proc.stdout.strip(), "stderr": proc.stderr.strip()}
    except Exception as e:
        return {"ok": False, "reason": str(e)}


def build_daily_briefing_text(scan_summary: dict[str, Any] | None = None) -> str:
    today = date.today().isoformat()
    with get_conn() as conn:
        active_rows = conn.execute(
            """
            SELECT kind, title, prize, due_date, src, url
            FROM radar_items
            WHERE status = 'active' AND is_hidden = 0 AND is_applied = 0
            ORDER BY
                CASE WHEN due_date IS NULL THEN 1 ELSE 0 END,
                due_date ASC,
                confidence DESC
            LIMIT 12
            """
        ).fetchall()
        counts = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN kind = '경품·설문' THEN 1 ELSE 0 END) AS prize_cnt,
                SUM(CASE WHEN kind = '체험단' THEN 1 ELSE 0 END) AS exp_cnt,
                SUM(CASE WHEN is_applied = 1 THEN 1 ELSE 0 END) AS applied_cnt
            FROM radar_items
            WHERE status = 'active' AND is_hidden = 0
            """
        ).fetchone()
        today_ann = conn.execute(
            """
            SELECT title, prize, url
            FROM entry_tickets
            WHERE announce_date = ? AND result = 'pending'
            """,
            (today,),
        ).fetchall()

    lines = [
        f"📡 [오늘의 쌀먹 레이더] {today} 브리핑",
        f"• 활성 {counts['total'] or 0}건 (경품·설문 {counts['prize_cnt'] or 0} · 체험단 {counts['exp_cnt'] or 0} / 응모완료 {counts['applied_cnt'] or 0})",
    ]
    if scan_summary:
        lines.append(
            f"• 방금 스캔: 수집 {scan_summary.get('fetched', 0)} → 통과 {scan_summary.get('passed', 0)} (제외 {scan_summary.get('rejected', 0)})"
        )

    if today_ann:
        lines.append("\n🎟 오늘 당첨 발표 티켓:")
        for t in today_ann[:5]:
            lines.append(f"  - {t['title']} ({t['prize']})")

    if active_rows:
        lines.append("\n🔥 마감 임박 · 추천 미응모:")
        for r in active_rows[:7]:
            due = r["due_date"] or "상시"
            lines.append(f"  • [{r['kind']}|{due}] {r['title']} ({r['prize']})")

    lines.append("\n▶ 앱 열기: http://127.0.0.1:8787")
    return "\n".join(lines)


def send_announce_reminders() -> dict[str, Any]:
    today = date.today().isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT title, prize, src, url
            FROM entry_tickets
            WHERE announce_date = ? AND result = 'pending'
            """,
            (today,),
        ).fetchall()
    if not rows:
        return {"ok": True, "sent": 0}
    lines = [f"🎟 [응모 노트] 오늘({today}) 당첨 발표 예정 {len(rows)}건!"]
    for r in rows:
        lines.append(f"• {r['title']} — {r['prize']} ({r['src']})\n  {r['url']}")
    res = send_telegram_message("\n".join(lines))
    res["sent"] = len(rows)
    return res
