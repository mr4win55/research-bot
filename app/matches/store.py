"""قاعدة التذاكر: حفظ نظيف مع منع التكرار وتتبّع المعروض.

الملف منفصل عن ``bot_state.db`` حتى يبقى الأرشيف وقاعدة الحالة كما هما.
جدول ``tickets`` يحتفظ بكل تذكرة مع مفتاح منع تكرار، وعلامة ``shown_at``
لتمنع عرض نفس التذكرة في استفهام سابق.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence

from app.config import Settings
from app.matches.model import Ticket

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key TEXT NOT NULL UNIQUE,
    date TEXT NOT NULL DEFAULT '',
    time TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    league TEXT NOT NULL DEFAULT '',
    home TEXT NOT NULL DEFAULT '',
    away TEXT NOT NULL DEFAULT '',
    market TEXT NOT NULL DEFAULT '',
    pick TEXT NOT NULL DEFAULT '',
    odds TEXT NOT NULL DEFAULT '',
    stake TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT '',
    msg_key TEXT NOT NULL DEFAULT '',
    confidence TEXT NOT NULL DEFAULT 'low',
    note TEXT NOT NULL DEFAULT '',
    raw TEXT NOT NULL DEFAULT '',
    fixed INTEGER NOT NULL DEFAULT 0,
    shown_at INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS tickets_date ON tickets(date, time);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

_COLUMNS = (
    "dedupe_key", "date", "time", "country", "league", "home", "away", "market",
    "pick", "odds", "stake", "status", "channel", "msg_key", "confidence", "note",
    "raw",
)


class MatchStore:
    """يخزّن التذاكر المستخرجة ويعيدها للعرض."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        parent = os.path.dirname(settings.state_db_path) or "."
        os.makedirs(parent, exist_ok=True)
        self.db_path = os.path.join(parent, "matches.db")
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = sqlite3.connect(
            self.db_path, timeout=30, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        """يغلق الاتصال."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    # ------------------------------------------------------------------ sync
    def sync(self, tickets: Sequence[Ticket]) -> Dict[str, int]:
        """يضيف التذاكر الجديدة ويحدّث الناقصة، بلا مسح المعروض."""
        new = 0
        updated = 0
        with self._lock:
            assert self._conn is not None
            for ticket in tickets:
                row = ticket.as_row()
                existing = self._conn.execute(
                    "SELECT id, confidence, fixed FROM tickets WHERE dedupe_key=?",
                    (row["dedupe_key"],),
                ).fetchone()
                if existing is None:
                    values = [row[name] for name in _COLUMNS] + [int(time.time())]
                    self._conn.execute(
                        "INSERT INTO tickets (" + ",".join(_COLUMNS) + ",created_at) VALUES ("
                        + ",".join("?" * (len(_COLUMNS) + 1)) + ")",
                        values,
                    )
                    new += 1
                    continue
                if int(existing["fixed"]) == 1:
                    continue
                assignments = ",".join(f"{name}=?" for name in _COLUMNS[1:])
                self._conn.execute(
                    f"UPDATE tickets SET {assignments} WHERE id=?",
                    [row[name] for name in _COLUMNS[1:]] + [existing["id"]],
                )
                updated += 1
            self._conn.commit()
            total = int(self._conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0])
        if new or updated:
            logger.info("تذاكر: %d جديدة، %d محدّثة، %d إجمالاً", new, updated, total)
        return {"new": new, "updated": updated, "total": total}

    # ------------------------------------------------------------------ read
    def rows(
        self,
        date: str = "",
        include_shown: bool = False,
        limit: int = 0,
    ) -> List[Dict[str, Any]]:
        """يعيد التذاكر مرتبة بالتاريخ، مع استبعاد المعروض افتراضياً."""
        where: List[str] = []
        params: List[Any] = []
        if date:
            where.append("date=?")
            params.append(date)
        if not include_shown:
            where.append("shown_at=0")
        sql = "SELECT * FROM tickets"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY date, time, league, id"
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        with self._lock:
            assert self._conn is not None
            return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def dates(self) -> List[str]:
        """التواريخ المتاحة في القاعدة."""
        with self._lock:
            assert self._conn is not None
            return [
                str(row[0])
                for row in self._conn.execute(
                    "SELECT DISTINCT date FROM tickets WHERE date<>'' ORDER BY date"
                ).fetchall()
            ]

    def needs_work(self, limit: int = 8) -> List[Dict[str, Any]]:
        """التذاكر التي فيها حقل ناقص، من الأقل اكتمالاً أولاً."""
        sql = (
            "SELECT * FROM tickets WHERE fixed=0 AND (home='' OR away='' OR date='' "
            "OR pick='' OR note<>'' OR league='') "
            "ORDER BY (date='')+(home='')+(away='')+(pick=''), shown_at, id LIMIT ?"
        )
        with self._lock:
            assert self._conn is not None
            return [dict(row) for row in self._conn.execute(sql, (limit,)).fetchall()]

    def stats(self) -> Dict[str, int]:
        """ملخص سريع: الإجمالي، المعروض، الناقص، والثابت بالبحث."""
        with self._lock:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT COUNT(*) AS total, SUM(shown_at>0) AS shown, "
                "SUM(CASE WHEN home='' OR away='' OR date='' OR pick='' THEN 1 ELSE 0 END) AS broken "
                "FROM tickets"
            ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "shown": int(row["shown"] or 0),
            "broken": int(row["broken"] or 0),
        }

    # ----------------------------------------------------------------- write
    def mark_shown(self, ids: Iterable[int]) -> None:
        """يعلّم تذاكر بأنها عُرضت حتى لا تتكرر."""
        values = [(int(time.time()), int(item)) for item in ids]
        if not values:
            return
        with self._lock:
            assert self._conn is not None
            self._conn.executemany("UPDATE tickets SET shown_at=? WHERE id=?", values)
            self._conn.commit()

    def apply_fix(
        self, ticket_id: int, fields: Dict[str, str], complete: bool = False
    ) -> None:
        """يطبّق ما أكملته البحث.

        ``complete=True`` فقط عندما تكتمل الحقول المطلوبة كلها؛ وإلا يبقى
        الصف قابلاً للمحاولة مرة أخرى في ``/fill`` التالي.
        """
        allowed = {"date", "time", "country", "league", "home", "away", "pick", "market", "odds", "note"}
        update = {k: str(v)[:200] for k, v in fields.items() if k in allowed and str(v).strip()}
        if not update:
            return
        if complete:
            update["fixed"] = "1"
        assignments = ",".join(f"{name}=?" for name in update)
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                f"UPDATE tickets SET {assignments} WHERE id=?",
                list(update.values()) + [int(ticket_id)],
            )
            self._conn.commit()

    def reset_shown(self) -> int:
        """يلغي تعليم العرض للسماح بعرض كل التذاكر من جديد."""
        with self._lock:
            assert self._conn is not None
            cursor = self._conn.execute("UPDATE tickets SET shown_at=0 WHERE shown_at>0")
            self._conn.commit()
            return int(cursor.rowcount or 0)


__all__ = ["MatchStore"]
