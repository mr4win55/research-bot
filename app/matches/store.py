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
from app.matches.parse import append_channel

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
                current = self._conn.execute(
                    "SELECT * FROM tickets WHERE id=?", (existing["id"],)
                ).fetchone()
                values: Dict[str, Any] = {}
                for name in _COLUMNS[1:]:
                    old = str(current[name] or "").strip() if current else ""
                    new = str(row[name] or "").strip()
                    if name == "channel":
                        values[name] = append_channel(old, new)
                    else:
                        values[name] = new or old
                if current is not None and current["confidence"] == "high":
                    values["confidence"] = "high"
                assignments = ",".join(f"{name}=?" for name in values)
                self._conn.execute(
                    f"UPDATE tickets SET {assignments} WHERE id=?",
                    list(values.values()) + [existing["id"]],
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
        # الوقت الفارغ في آخر اليوم، ثم الدوري ثم الفريق
        sql += " ORDER BY date, (time=''), time, league, home, id"
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        with self._lock:
            assert self._conn is not None
            return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def merge_duplicates(self) -> int:
        """يدمج الصفوف المكررة: نفس المباراة ونفس التوقع.

        يحتفظ بالصف الأكثر اكتمالاً، ويجمع أسماء القنوات، ويحذف الباقي.
        يعيد عدد الصفوف المحذوفة.
        """
        with self._lock:
            assert self._conn is not None
            rows = [dict(row) for row in self._conn.execute("SELECT * FROM tickets")]
            groups: Dict[tuple, List[Dict[str, Any]]] = {}
            for row in rows:
                home = str(row.get("home") or "").strip().lower()
                away = str(row.get("away") or "").strip().lower()
                if not (home or away):
                    continue
                # ترتيب الفريقين يُلغى: Bayern - Real Madrid = Real Madrid - Bayern
                key = (str(row.get("date") or "").strip(), tuple(sorted((home, away))))
                groups.setdefault(key, []).append(row)

            removed = 0
            for same_match in groups.values():
                for group in self._split_by_pick(same_match):
                    removed += self._merge_group(group)
            if removed:
                self._conn.commit()
            return removed

    def _split_by_pick(
        self, rows: List[Dict[str, Any]]
    ) -> List[List[Dict[str, Any]]]:
        """يقسّم صفوف نفس المباراة بحسب التوقع، ويضم التوقع الفارغ لتوأمه."""
        by_pick: Dict[str, List[Dict[str, Any]]] = {}
        empty: List[Dict[str, Any]] = []
        for row in rows:
            pick = str(row.get("pick") or row.get("market") or "").strip().lower()
            if pick:
                by_pick.setdefault(pick, []).append(row)
            else:
                empty.append(row)
        for row in empty:
            odds = str(row.get("odds") or "").strip()
            twin = next(
                (
                    group
                    for group in by_pick.values()
                    if len(group) == 1
                    and odds
                    and str(group[0].get("odds") or "").strip() == odds
                ),
                None,
            )
            if twin is not None:
                twin.append(row)
            else:
                by_pick.setdefault("", []).append(row)
        return list(by_pick.values())

    def _merge_group(self, group: List[Dict[str, Any]]) -> int:
        """يدمج مجموعة صفوف في صف واحد، ويعيد عدد المحذوف."""
        if len(group) < 2:
            return 0
        removed = 0
        group = sorted(group, key=self._completeness, reverse=True)
        keeper = group[0]
        channel = str(keeper.get("channel") or "")
        shown_at = int(keeper.get("shown_at") or 0)
        values = {name: keeper.get(name) for name in _COLUMNS[1:]}
        for extra in group[1:]:
            channel = append_channel(channel, str(extra.get("channel") or ""))
            shown_at = max(shown_at, int(extra.get("shown_at") or 0))
            for name in _COLUMNS[1:]:
                if name == "channel":
                    continue
                if not str(values.get(name) or "").strip() and str(extra.get(name) or "").strip():
                    values[name] = extra.get(name)
            if extra.get("confidence") == "high":
                values["confidence"] = "high"
            if int(extra.get("fixed") or 0) == 1:
                keeper["fixed"] = 1
        values["channel"] = channel[:200]
        assignments = ",".join(f"{name}=?" for name in values)
        self._conn.execute(
            f"UPDATE tickets SET {assignments}, shown_at=?, fixed=? WHERE id=?",
            list(values.values()) + [shown_at, int(keeper.get("fixed") or 0), keeper["id"]],
        )
        for extra in group[1:]:
            self._conn.execute("DELETE FROM tickets WHERE id=?", (extra["id"],))
            removed += 1
        return removed

    @staticmethod
    def _completeness(row: Dict[str, Any]) -> int:
        """كم حقل مفيد في الصف؟ (للاحتفاظ بالأكمل عند الدمج)"""
        fields = ("date", "time", "league", "home", "away", "pick", "odds", "country")
        score = sum(1 for name in fields if str(row.get(name) or "").strip())
        if str(row.get("confidence") or "") == "high":
            score += 2
        if int(row.get("fixed") or 0) == 1:
            score += 3
        return score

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
