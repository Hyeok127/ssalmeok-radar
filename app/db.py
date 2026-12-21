from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "ssalmeok_radar.db"

DEFAULT_SETTINGS: dict[str, str] = {
    "regions": os.environ.get("RADAR_REGIONS", "수원,광교,영통,인계동,수원역,망포,호매실,행궁동"),
    "auto_ticket": "true",
    "show_sns_events": "true",
    "show_blog_exp": "true",
    "naver_client_id": os.environ.get("NAVER_CLIENT_ID", ""),
    "naver_client_secret": os.environ.get("NAVER_CLIENT_SECRET", ""),
    "kakao_rest_api_key": os.environ.get("KAKAO_REST_API_KEY", ""),
    "telegram_enabled": "true",
    "telegram_chat_id": os.environ.get("TELEGRAM_CHAT_ID", ""),
    "custom_naver_blogs": "[]",
    "exclude_keywords": "유료,결제필수,본인인증,PASS인증,신용카드발급,보험상담,대출",
}


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(DB_PATH), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sources (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                track TEXT NOT NULL,
                adapter TEXT NOT NULL,
                url TEXT NOT NULL,
                kind_default TEXT NOT NULL DEFAULT '경품·설문',
                sub_tag_default TEXT NOT NULL DEFAULT '이벤트',
                config_json TEXT NOT NULL DEFAULT '{}',
                enabled INTEGER NOT NULL DEFAULT 1,
                health TEXT NOT NULL DEFAULT 'ok',
                fail_streak INTEGER NOT NULL DEFAULT 0,
                last_ok_at TEXT,
                last_error TEXT,
                last_found_count INTEGER NOT NULL DEFAULT 0,
                last_passed_count INTEGER NOT NULL DEFAULT 0,
                last_latency_ms INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS scan_runs (
                id TEXT PRIMARY KEY,
                run_type TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL DEFAULT 'running',
                fetched_count INTEGER NOT NULL DEFAULT 0,
                merged_count INTEGER NOT NULL DEFAULT 0,
                passed_count INTEGER NOT NULL DEFAULT 0,
                rejected_count INTEGER NOT NULL DEFAULT 0,
                summary_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS source_run_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scan_run_id TEXT NOT NULL,
                source_id TEXT NOT NULL,
                status TEXT NOT NULL,
                found_count INTEGER NOT NULL DEFAULT 0,
                passed_count INTEGER NOT NULL DEFAULT 0,
                latency_ms INTEGER NOT NULL DEFAULT 0,
                error_msg TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (scan_run_id) REFERENCES scan_runs(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS radar_items (
                id TEXT PRIMARY KEY,
                canonical_url TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL,
                sub_tag TEXT NOT NULL DEFAULT '이벤트',
                title TEXT NOT NULL,
                src TEXT NOT NULL,
                sources_json TEXT NOT NULL DEFAULT '[]',
                source_count INTEGER NOT NULL DEFAULT 1,
                prize TEXT NOT NULL DEFAULT '',
                estimated_value INTEGER NOT NULL DEFAULT 0,
                due_date TEXT,
                announce_date TEXT,
                hint TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL,
                form_type TEXT NOT NULL DEFAULT 'web',
                barrier_flags TEXT NOT NULL DEFAULT 'none',
                confidence INTEGER NOT NULL DEFAULT 80,
                status TEXT NOT NULL DEFAULT 'active',
                reject_reason TEXT NOT NULL DEFAULT '',
                is_applied INTEGER NOT NULL DEFAULT 0,
                applied_at TEXT,
                is_opened INTEGER NOT NULL DEFAULT 0,
                opened_at TEXT,
                is_hidden INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_radar_status_kind ON radar_items(status, kind);
            CREATE INDEX IF NOT EXISTS idx_radar_due ON radar_items(due_date);

            CREATE TABLE IF NOT EXISTS entry_tickets (
                id TEXT PRIMARY KEY,
                radar_item_id TEXT UNIQUE,
                title TEXT NOT NULL,
                prize TEXT NOT NULL DEFAULT '',
                prize_value INTEGER NOT NULL DEFAULT 0,
                src TEXT NOT NULL DEFAULT '',
                applied_date TEXT NOT NULL,
                announce_date TEXT,
                hint_memo TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                result TEXT NOT NULL DEFAULT 'pending',
                is_received INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (radar_item_id) REFERENCES radar_items(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        for k, v in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v)
            )


def get_settings() -> dict[str, str]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        data = dict(DEFAULT_SETTINGS)
        for r in rows:
            data[r["key"]] = r["value"]
        return data


def update_settings(updates: dict[str, Any]) -> dict[str, str]:
    with get_conn() as conn:
        for k, v in updates.items():
            if isinstance(v, (dict, list)):
                sval = json.dumps(v, ensure_ascii=False)
            elif isinstance(v, bool):
                sval = "true" if v else "false"
            else:
                sval = str(v)
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (k, sval),
            )
    return get_settings()
