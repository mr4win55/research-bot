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
from app.matches import aliases as alias_table
from app.matches import results as results_mod
from app.matches.model import Ticket, dedupe_key_for, match_key_for
from app.matches.parse import append_channel

logger = logging.getLogger(__name__)

# أسماء وهمية من OCR أو من نصوص عامة: صفوف بلا قيمة للتذاكر
JUNK_TEAMS = (
    "لاعب",
    "لاعبين",
    "مصرفي",
    "مصرفيين",
    "فريق 1",
    "فريق 2",
    "player",
    "unknown",
    "غير معروف",
)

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
    created_at INTEGER NOT NULL DEFAULT 0,
    match_key TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS tickets_date ON tickets(date, time);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ticket_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL,
    source_key TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT '',
    msg_key TEXT NOT NULL DEFAULT '',
    posted TEXT NOT NULL DEFAULT '',
    pick TEXT NOT NULL DEFAULT '',
    odds TEXT NOT NULL DEFAULT '',
    captured_at INTEGER NOT NULL DEFAULT 0,
    UNIQUE(ticket_id, source_key)
);
CREATE INDEX IF NOT EXISTS ticket_sources_ticket ON ticket_sources(ticket_id);
CREATE TABLE IF NOT EXISTS aliases (
    kind TEXT NOT NULL,
    alias_key TEXT NOT NULL,
    alias TEXT NOT NULL DEFAULT '',
    canonical TEXT NOT NULL,
    canonical_id TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (kind, alias_key)
);
CREATE TABLE IF NOT EXISTS results (
    match_key TEXT PRIMARY KEY,
    date TEXT NOT NULL DEFAULT '',
    home TEXT NOT NULL DEFAULT '',
    away TEXT NOT NULL DEFAULT '',
    home_goals INTEGER NOT NULL DEFAULT 0,
    away_goals INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settlements (
    source_id INTEGER PRIMARY KEY,
    ticket_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'unknown',
    rule TEXT NOT NULL DEFAULT '',
    settled_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS settlements_ticket ON settlements(ticket_id);
"""

_COLUMNS = (
    "dedupe_key", "date", "time", "country", "league", "home", "away", "market",
    "pick", "odds", "stake", "status", "channel", "msg_key", "confidence", "note",
    "raw", "match_key",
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
        self._ensure_columns()
        self._conn.commit()
        # تجاوزات الأسماء المستعارة في هذه القاعدة تُقرأ قبل أي استخراج
        alias_table.set_db_path(self.db_path)
        self.migration = self.migrate()

    def _ensure_columns(self) -> None:
        """يضيف أعمدة جديدة لقاعدة قديمة بلا فقد بيانات."""
        columns = {str(row[1]) for row in self._conn.execute("PRAGMA table_info(tickets)")}
        if "match_key" not in columns:
            self._conn.execute("ALTER TABLE tickets ADD COLUMN match_key TEXT NOT NULL DEFAULT ''")
            logger.info("ترحيل: إضافة عمود match_key إلى tickets")
        self._conn.execute("CREATE INDEX IF NOT EXISTS tickets_match ON tickets(match_key)")

    def close(self) -> None:
        """يغلق الاتصال."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    # --------------------------------------------------------------- sources
    def _add_sources(self, ticket_id: int, ticket: Ticket) -> int:
        """يضيف مصادر التذكرة (قناة/رسالة/وقت السحب) بلا تكرار."""
        if not ticket_id:
            return 0
        added = 0
        for source in ticket.sources or [ticket.source()]:
            channel = str(source.get("channel") or "").strip()
            msg_key = str(source.get("msg_key") or "").strip()
            if not channel and not msg_key:
                continue
            source_key = f"{channel}|{msg_key or 'row:' + str(ticket_id)}"
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO ticket_sources "
                "(ticket_id, source_key, channel, msg_key, posted, pick, odds, captured_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    ticket_id,
                    source_key,
                    channel,
                    msg_key,
                    str(source.get("posted") or ""),
                    str(source.get("pick") or ""),
                    str(source.get("odds") or ""),
                    int(time.time()),
                ),
            )
            added += int(cursor.rowcount or 0)
        return added

    def _move_sources(self, keep_id: int, drop_ids: Sequence[int]) -> int:
        """ينقل مصادر الصفوف المدمجة إلى الصف الباقي بدل إسقاطها."""
        moved = 0
        for drop_id in drop_ids:
            for row in self._conn.execute(
                "SELECT * FROM ticket_sources WHERE ticket_id=?", (int(drop_id),)
            ).fetchall():
                cursor = self._conn.execute(
                    "INSERT OR IGNORE INTO ticket_sources "
                    "(ticket_id, source_key, channel, msg_key, posted, pick, odds, captured_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (
                        keep_id,
                        row["source_key"],
                        row["channel"],
                        row["msg_key"],
                        row["posted"],
                        row["pick"],
                        row["odds"],
                        row["captured_at"],
                    ),
                )
                moved += int(cursor.rowcount or 0)
            self._conn.execute("DELETE FROM ticket_sources WHERE ticket_id=?", (int(drop_id),))
        return moved

    def sources(self, ticket_id: int) -> List[Dict[str, Any]]:
        """كل مصادر تذكرة واحدة مرتّبة بوقت السحب."""
        with self._lock:
            assert self._conn is not None
            return [
                dict(row)
                for row in self._conn.execute(
                    "SELECT channel, msg_key, posted, pick, odds, captured_at "
                    "FROM ticket_sources WHERE ticket_id=? ORDER BY id",
                    (int(ticket_id),),
                ).fetchall()
            ]

    def sources_count(self) -> int:
        """إجمالي المصادر المحفوظة."""
        with self._lock:
            assert self._conn is not None
            return int(self._conn.execute("SELECT COUNT(*) FROM ticket_sources").fetchone()[0])

    # ------------------------------------------------------------- migration
    def migrate(self) -> Dict[str, int]:
        """ترحيل غير هدّام: مفتاح موحّد + تعبئة المصادر من الصفوف الحالية.

        لا يُحذف أي صف. إن تعارض مفتاحان جديدان (صفان قديمان لنفس المباراة
        والتوقع) يُحدّث match_key ويبقى المفتاح القديم، وتكمل الدمج لاحقاً.
        """
        keys_updated = 0
        key_conflicts = 0
        sources_added = 0
        with self._lock:
            assert self._conn is not None
            rows = [dict(row) for row in self._conn.execute("SELECT * FROM tickets")]
            for row in rows:
                new_key = dedupe_key_for(
                    row["home"], row["away"], row["date"], row["time"], row["market"], row["pick"]
                )
                new_match = match_key_for(row["home"], row["away"], row["date"])
                if str(row["dedupe_key"]) == new_key and str(row.get("match_key") or "") == new_match:
                    continue
                try:
                    self._conn.execute(
                        "UPDATE tickets SET dedupe_key=?, match_key=? WHERE id=?",
                        (new_key, new_match, row["id"]),
                    )
                    keys_updated += 1
                except sqlite3.IntegrityError:
                    key_conflicts += 1
                    self._conn.execute(
                        "UPDATE tickets SET match_key=? WHERE id=?", (new_match, row["id"])
                    )
            for row in rows:
                existing = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM ticket_sources WHERE ticket_id=?", (row["id"],)
                    ).fetchone()[0]
                )
                if existing:
                    continue
                channels = [part.strip() for part in str(row["channel"] or "").split("،")]
                for channel in channels:
                    if not channel:
                        continue
                    msg_key = str(row["msg_key"] or "") or f"row:{row['id']}"
                    cursor = self._conn.execute(
                        "INSERT OR IGNORE INTO ticket_sources "
                        "(ticket_id, source_key, channel, msg_key, posted, pick, odds, captured_at) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (
                            row["id"],
                            f"{channel}|{msg_key}",
                            channel,
                            msg_key,
                            "",
                            str(row["pick"] or ""),
                            str(row["odds"] or ""),
                            int(row["created_at"] or 0),
                        ),
                    )
                    sources_added += int(cursor.rowcount or 0)
            self._conn.commit()
        if keys_updated or key_conflicts or sources_added:
            logger.info(
                "ترحيل التذاكر: %d مفتاح موحّد، %d تعارض، %d مصدر جديد",
                keys_updated,
                key_conflicts,
                sources_added,
            )
        return {
            "keys_updated": keys_updated,
            "key_conflicts": key_conflicts,
            "sources_added": sources_added,
        }

    # ---------------------------------------------------------------- aliases
    def set_alias(
        self, kind: str, alias: str, canonical: str, canonical_id: str = ""
    ) -> str:
        """يضيف/يعدّل اسماً مستعاراً في جدول aliases بلا تعديل كود.

        الصف يسبق بذرة aliases.json لنفس المفتاح، ويبقى بعد النشر لأنه
        داخل النسخة الاحتياطية لـ matches.db.
        """
        kind = (kind or "").strip().lower()
        if kind not in alias_table.KINDS:
            raise ValueError(f"نوع غير معروف: {kind}")
        canonical = (canonical or "").strip()
        if not canonical:
            raise ValueError("canonical مطلوب")
        key = alias_table.alias_key(alias or canonical)
        if not key:
            raise ValueError("alias فارغ")
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                "INSERT INTO aliases (kind, alias_key, alias, canonical, canonical_id, updated_at) "
                "VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(kind, alias_key) DO UPDATE SET alias=excluded.alias, "
                "canonical=excluded.canonical, canonical_id=excluded.canonical_id, "
                "updated_at=excluded.updated_at",
                (kind, key, (alias or canonical).strip(), canonical, canonical_id.strip(), int(time.time())),
            )
            self._conn.commit()
        alias_table.reload()
        return key

    # --------------------------------------------------------------- results
    def save_result(
        self,
        date: str,
        home: str,
        away: str,
        home_goals: int,
        away_goals: int,
        source: str = "manual",
    ) -> Dict[str, Any]:
        """يحفظ نتيجة نهائية (أو يحدّثها) ويعيد الصف."""
        from app.matches.teams import canonical_team

        home_en = canonical_team(home)[0] or (home or "").strip()
        away_en = canonical_team(away)[0] or (away or "").strip()
        key = match_key_for(home_en, away_en, date)
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                "INSERT INTO results (match_key, date, home, away, home_goals, "
                "away_goals, source, updated_at) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(match_key) DO UPDATE SET home_goals=excluded.home_goals, "
                "away_goals=excluded.away_goals, source=excluded.source, "
                "updated_at=excluded.updated_at",
                (
                    key,
                    date,
                    home_en,
                    away_en,
                    int(home_goals),
                    int(away_goals),
                    source,
                    int(time.time()),
                ),
            )
            self._conn.commit()
        return {
            "match_key": key,
            "date": date,
            "home": home_en,
            "away": away_en,
            "home_goals": int(home_goals),
            "away_goals": int(away_goals),
            "source": source,
        }

    def results(self) -> List[Dict[str, Any]]:
        """كل النتائج المحفوظة، الأحدث تحديثاً أولاً."""
        with self._lock:
            assert self._conn is not None
            return [
                dict(row)
                for row in self._conn.execute(
                    "SELECT match_key, date, home, away, home_goals, away_goals, "
                    "source, updated_at FROM results ORDER BY updated_at DESC"
                ).fetchall()
            ]

    def find_match_date(self, home: str, away: str) -> str:
        """أحدث تاريخ لتذكرة بهذين الفريقين (لأمر /result بلا تاريخ)."""
        from app.matches.teams import same_team

        with self._lock:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT date, home, away FROM tickets WHERE date<>'' ORDER BY date DESC"
            ).fetchall()
        for row in rows:
            straight = same_team(home, row["home"]) and same_team(away, row["away"])
            flipped = same_team(home, row["away"]) and same_team(away, row["home"])
            if straight or flipped:
                return str(row["date"])
        return ""

    def settle_all(self) -> Dict[str, int]:
        """يسوّي كل توقع مقابل النتائج المحفوظة.

        الحالة تبقى ``unknown`` عند غياب النتيجة أو عند توقع غير مفهوم.
        """
        with self._lock:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT r.match_key, r.home_goals, r.away_goals FROM results r"
            ).fetchall()
            results = {
                str(row["match_key"]): (int(row["home_goals"]), int(row["away_goals"]))
                for row in rows
            }
            predictions = self._conn.execute(
                "SELECT ts.id AS source_id, ts.ticket_id, ts.pick AS pick, "
                "t.home, t.away, t.date, t.match_key, t.market "
                "FROM ticket_sources ts JOIN tickets t ON t.id = ts.ticket_id"
            ).fetchall()
            counts = {"settled": 0, "wins": 0, "losses": 0, "unknown": 0}
            now = int(time.time())
            for row in predictions:
                goals = results.get(str(row["match_key"]))
                if goals is None:
                    alt = match_key_for(row["away"], row["home"], row["date"])
                    alt_goals = results.get(alt)
                    if alt_goals is not None:
                        goals = (alt_goals[1], alt_goals[0])
                if goals is None:
                    status = results_mod.UNKNOWN
                    rule = "لا نتيجة مسجلة"
                else:
                    status = results_mod.settle(
                        str(row["pick"] or ""), str(row["market"] or ""), goals[0], goals[1]
                    )
                    rule = f"{goals[0]}-{goals[1]}"
                self._conn.execute(
                    "INSERT INTO settlements (source_id, ticket_id, status, rule, settled_at) "
                    "VALUES (?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
                    "ticket_id=excluded.ticket_id, status=excluded.status, "
                    "rule=excluded.rule, settled_at=excluded.settled_at",
                    (int(row["source_id"]), int(row["ticket_id"]), status, rule, now),
                )
                if status == results_mod.WIN:
                    counts["wins"] += 1
                    counts["settled"] += 1
                elif status == results_mod.LOSS:
                    counts["losses"] += 1
                    counts["settled"] += 1
                else:
                    counts["unknown"] += 1
            self._conn.commit()
        return counts

    def channel_stats(self) -> List[Dict[str, Any]]:
        """نجاح كل قناة: توقعات، محسومة، صحيحة، ونسبة."""
        with self._lock:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT ts.channel AS channel, "
                "COUNT(*) AS total, "
                "SUM(CASE WHEN s.status IN ('win','loss') THEN 1 ELSE 0 END) AS settled, "
                "SUM(CASE WHEN s.status='win' THEN 1 ELSE 0 END) AS wins "
                "FROM ticket_sources ts "
                "LEFT JOIN settlements s ON s.source_id = ts.id "
                "WHERE ts.channel<>'' "
                "GROUP BY ts.channel ORDER BY total DESC, channel"
            ).fetchall()
        return [
            {
                "channel": str(row["channel"]),
                "total": int(row["total"] or 0),
                "settled": int(row["settled"] or 0),
                "wins": int(row["wins"] or 0),
            }
            for row in rows
        ]

    def alias_rows(self) -> List[Dict[str, Any]]:
        """كل التجاوزات المحفوظة في القاعدة."""
        with self._lock:
            assert self._conn is not None
            return [
                dict(row)
                for row in self._conn.execute(
                    "SELECT kind, alias, canonical, canonical_id, updated_at FROM aliases "
                    "ORDER BY kind, canonical, alias"
                ).fetchall()
            ]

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
                    cursor = self._conn.execute(
                        "INSERT INTO tickets (" + ",".join(_COLUMNS) + ",created_at) VALUES ("
                        + ",".join("?" * (len(_COLUMNS) + 1)) + ")",
                        values,
                    )
                    self._add_sources(int(cursor.lastrowid or 0), ticket)
                    new += 1
                    continue
                # المصدر يُحفظ حتى لو كان الصف موجوداً (نفس التوقع من قناة أخرى)
                self._add_sources(int(existing["id"]), ticket)
                if int(existing["fixed"]) == 1:
                    continue
                current = self._conn.execute(
                    "SELECT * FROM tickets WHERE id=?", (existing["id"],)
                ).fetchone()
                values: Dict[str, Any] = {}
                for name in _COLUMNS[1:]:
                    old = str(current[name] or "").strip() if current else ""
                    new_val = str(row[name] or "").strip()
                    if name == "channel":
                        values[name] = append_channel(old, new_val)
                    else:
                        values[name] = new_val or old
                if current is not None and current["confidence"] == "high":
                    values["confidence"] = "high"
                if current is not None:
                    values["match_key"] = match_key_for(
                        str(values.get("home") or current["home"]),
                        str(values.get("away") or current["away"]),
                        str(values.get("date") or current["date"]),
                    )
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
    def dedupe_keys(self) -> set:
        """مجموعة مفاتيح التكرار (dedupe_key) الموجودة في القاعدة."""
        with self._lock:
            assert self._conn is not None
            return {str(row[0]) for row in self._conn.execute("SELECT dedupe_key FROM tickets")}

    def shown_dedupe_keys(self) -> set:
        """مفاتيح التذاكر التي عُرضت سابقاً (shown_at != 0)."""
        with self._lock:
            assert self._conn is not None
            return {str(row[0]) for row in self._conn.execute("SELECT dedupe_key FROM tickets WHERE shown_at > 0")}

    def mark_shown_by_keys(self, keys: List[str]) -> int:
        """يعيّن shown_at للصفوف whose dedupe_key in keys. Returns count."""
        if not keys:
            return 0
        count = 0
        with self._lock:
            assert self._conn is not None
            now = int(time.time())
            for k in keys:
                cur = self._conn.execute(
                    "UPDATE tickets SET shown_at=? WHERE dedupe_key=? AND shown_at=0",
                    (now, k),
                )
                count += cur.rowcount
            self._conn.commit()
        return count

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
            clusters: List[List[Dict[str, Any]]] = []
            for row in rows:
                for cluster in clusters:
                    if self._same_match(cluster[0], row):
                        cluster.append(row)
                        break
                else:
                    clusters.append([row])

            removed = 0
            for cluster in clusters:
                for group in self._split_pick(cluster):
                    removed += self._merge_group(group)
            if removed:
                self._conn.commit()
            return removed

    def collapse_matches(self) -> int:
        """يجمع كل تذاكر المباراة في صف واحد: توقعات وأودد مجموعة.

        المباراة نفسها تُنشر في عدة قنوات وبعدة أسواق وبأوقات مختلفة،
        فنعرضها مرة واحدة باسم واحد. يعيد عدد الصفوف المحذوفة.
        """
        with self._lock:
            assert self._conn is not None
            rows = [dict(row) for row in self._conn.execute("SELECT * FROM tickets")]
            clusters: List[List[Dict[str, Any]]] = []
            for row in rows:
                for cluster in clusters:
                    if self._same_match(cluster[0], row):
                        cluster.append(row)
                        break
                else:
                    clusters.append([row])

            removed = 0
            for cluster in clusters:
                if len(cluster) < 2:
                    continue
                cluster.sort(key=self._completeness, reverse=True)
                keeper = cluster[0]
                picks: List[str] = []
                times: List[str] = []
                channels: List[str] = []
                shown_at = 0
                fixed = 0
                values = {name: keeper.get(name) for name in _COLUMNS[1:]}
                for row in cluster:
                    pick_text = str(row.get("pick") or "").strip()
                    odds_text = str(row.get("odds") or "").strip()
                    pair = " ".join(part for part in (pick_text or "—", odds_text) if part).strip()
                    if pair and pair not in picks:
                        picks.append(pair)
                    time_text = str(row.get("time") or "").strip()
                    if time_text and time_text not in times:
                        times.append(time_text)
                    channels.append(str(row.get("channel") or ""))
                    shown_at = max(shown_at, int(row.get("shown_at") or 0))
                    fixed = max(fixed, int(row.get("fixed") or 0))
                    for name in _COLUMNS[1:]:
                        if name in ("channel", "pick", "odds", "time"):
                            continue
                        if not str(values.get(name) or "").strip() and str(row.get(name) or "").strip():
                            values[name] = row.get(name)
                    if row.get("confidence") == "high":
                        values["confidence"] = "high"

                values["pick"] = " / ".join(picks)[:120]
                values["odds"] = str(keeper.get("odds") or "")[:20]
                values["time"] = times[0] if times else ""
                channel = ""
                for name in channels:
                    channel = append_channel(channel, name)
                values["channel"] = channel[:200]
                assignments = ",".join(f"{name}=?" for name in values)
                self._conn.execute(
                    f"UPDATE tickets SET {assignments}, shown_at=?, fixed=? WHERE id=?",
                    list(values.values()) + [shown_at, fixed, keeper["id"]],
                )
                # المصادر تُنقل إلى الصف الباقي قبل حذف الصفوف المكرّرة
                self._move_sources(int(keeper["id"]), [int(extra["id"]) for extra in cluster[1:]])
                for extra in cluster[1:]:
                    self._conn.execute("DELETE FROM tickets WHERE id=?", (extra["id"],))
                    removed += 1
            if removed:
                self._conn.commit()
            return removed

    @staticmethod
    def _same_match(first: Dict[str, Any], second: Dict[str, Any]) -> bool:
        """نفس المباراة؟ نفس التاريخ ونفس الفريقين بأي صيغة وبأي ترتيب."""
        from app.matches.teams import same_team

        date_a = str(first.get("date") or "").strip()
        date_b = str(second.get("date") or "").strip()
        if not date_a or date_a != date_b:
            return False
        home_a = str(first.get("home") or "")
        away_a = str(first.get("away") or "")
        home_b = str(second.get("home") or "")
        away_b = str(second.get("away") or "")
        if not (home_a and away_a and home_b and away_b):
            return False
        straight = same_team(home_a, home_b) and same_team(away_a, away_b)
        reversed_ = same_team(home_a, away_b) and same_team(away_a, home_b)
        return straight or reversed_

    def _split_pick(
        self, rows: List[Dict[str, Any]]
    ) -> List[List[Dict[str, Any]]]:
        """يجمع صفوف نفس المباراة: نفس التوقع أو نفس الأودد."""
        groups: List[List[Dict[str, Any]]] = []
        for row in sorted(rows, key=self._completeness, reverse=True):
            pick = str(row.get("pick") or row.get("market") or "").strip().lower()
            target = None
            for group in groups:
                head_pick = str(group[0].get("pick") or group[0].get("market") or "").strip().lower()
                if head_pick == pick:
                    target = group
                    break
            if target is not None:
                target.append(row)
            else:
                groups.append([row])
        return groups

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
        self._move_sources(int(keeper["id"]), [int(extra["id"]) for extra in group[1:]])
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
            "OR pick='' OR country='' OR league='') "
            "ORDER BY (country='')+(league='')+(date='')+(home='')+(away='')+(pick=''), shown_at, id LIMIT ?"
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

    def delete_junk(self) -> int:
        """يحذف الصفوف الخردة: فريق وهمي، أو بلا فريق/توقع. يعيد عدد المحذوف."""
        names = [name.lower() for name in JUNK_TEAMS]
        placeholders = ",".join("?" * len(names))
        sql = (
            "SELECT id FROM tickets WHERE lower(trim(home)) IN ("
            + placeholders
            + ") OR lower(trim(away)) IN ("
            + placeholders
            + ") OR trim(home)='' OR trim(away)='' OR trim(pick)=''"
        )
        with self._lock:
            assert self._conn is not None
            ids = [int(row[0]) for row in self._conn.execute(sql, names + names).fetchall()]
            for ticket_id in ids:
                self._conn.execute("DELETE FROM ticket_sources WHERE ticket_id=?", (ticket_id,))
                self._conn.execute("DELETE FROM settlements WHERE ticket_id=?", (ticket_id,))
                self._conn.execute("DELETE FROM tickets WHERE id=?", (ticket_id,))
            self._conn.commit()
        if ids:
            logger.info("تذاكر: حذف %d صف خردة", len(ids))
        return len(ids)

    def pending_results(self, limit: int = 5) -> List[Dict[str, Any]]:
        """مباريات مضت بلا نتيجة مسجّلة (لتذكير المشرف بـ /result)."""
        today = time.strftime("%Y-%m-%d", time.gmtime())
        with self._lock:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT t.date AS date, t.home AS home, t.away AS away "
                "FROM tickets t LEFT JOIN results r ON r.match_key = t.match_key "
                "WHERE t.date<>'' AND t.date < ? AND r.match_key IS NULL "
                "GROUP BY t.match_key ORDER BY t.date DESC LIMIT ?",
                (today, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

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
