"""فهرس FTS5 للأرشيف في قاعدة مستقلة.

لماذا قاعدة مستقلة؟ حتى يبقى الأرشيف الأصلي للقراءة فقط، وحتى لا نلمس
ملفاً يخص المستخدم أو قاعدة مستوردة قد تكون مقفلة.

البنية:

* ``docs`` — سجل لكل صف أرشيفي مع النص المطبّع والجذور.
* ``docs_fts`` — جدول FTS5 افتراضي (external content) على عمود الجذور.
* مشغّلات (triggers) تُبقي ``docs_fts`` متزامناً مع ``docs``.
* ``stats`` و``sources`` — إحصاءات الجداول وبصمة كل ملف مفهرس.

عند تعذّر FTS5 (نسخة SQLite قديمة) يعيد :meth:`FtsIndex.available` قيمة
``False`` فيستخدم القارئ مسار المسح الكامل القديم.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.archive.introspect import SchemaCache
from app.archive.scan import (
    Doc,
    ScanResult,
    groups_from_json,
    groups_to_json,
    scan_database,
    scan_text_file,
)

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "1"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL,
    tbl TEXT NOT NULL DEFAULT '',
    msg_key TEXT NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    date TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    raw_norm TEXT NOT NULL DEFAULT '',
    terms TEXT NOT NULL DEFAULT '',
    UNIQUE(path, msg_key)
);
CREATE INDEX IF NOT EXISTS docs_seq ON docs(path, tbl, seq);
CREATE TABLE IF NOT EXISTS stats (
    path TEXT NOT NULL,
    tbl TEXT NOT NULL DEFAULT '',
    total INTEGER NOT NULL DEFAULT 0,
    real INTEGER NOT NULL DEFAULT 0,
    notices INTEGER NOT NULL DEFAULT 0,
    groups_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (path, tbl)
);
CREATE TABLE IF NOT EXISTS sources (
    path TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'db',
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0,
    indexed_at INTEGER NOT NULL DEFAULT 0,
    docs INTEGER NOT NULL DEFAULT 0
);
"""
_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
    terms,
    content='docs',
    content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS docs_ai AFTER INSERT ON docs BEGIN
    INSERT INTO docs_fts(rowid, terms) VALUES (new.id, new.terms);
END;
CREATE TRIGGER IF NOT EXISTS docs_ad AFTER DELETE ON docs BEGIN
    INSERT INTO docs_fts(docs_fts, rowid, terms) VALUES ('delete', old.id, old.terms);
END;
CREATE TRIGGER IF NOT EXISTS docs_au AFTER UPDATE ON docs BEGIN
    INSERT INTO docs_fts(docs_fts, rowid, terms) VALUES ('delete', old.id, old.terms);
    INSERT INTO docs_fts(rowid, terms) VALUES (new.id, new.terms);
END;
"""


@dataclass
class IndexStats:
    """ملخص بناء الفهرس لسجل التشغيل."""

    indexed_sources: int = 0
    indexed_docs: int = 0
    elapsed_ms: int = 0
    fts: bool = False


class FtsIndex:
    """فهرس FTS5 للأرشيف مع بناء أولي وتحديث عند تغيّر الملفات."""

    def __init__(self, index_path: str, schema_cache: SchemaCache) -> None:
        self.index_path = index_path
        self.schema_cache = schema_cache
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._fts_ready = False
        parent = os.path.dirname(index_path)
        if parent:
            os.makedirs(parent, exist_ok=True)

    # --------------------------------------------------------------- lifecycle
    def open(self) -> bool:
        """يفتح قاعدة الفهرس ويجهّز المخطط، ويعيد نجاح تهيئة FTS5."""
        with self._lock:
            if self._conn is not None:
                return self._fts_ready
            try:
                self._conn = sqlite3.connect(
                    self.index_path, timeout=30, check_same_thread=False
                )
                self._conn.row_factory = sqlite3.Row
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
                self._conn.executescript(_SCHEMA)
                self._conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema', ?)",
                    (SCHEMA_VERSION,),
                )
                self._conn.commit()
            except sqlite3.Error as exc:
                logger.warning("تعذر فتح فهرس الأرشيف %s: %s", self.index_path, exc)
                self._conn = None
                self._fts_ready = False
                return False
            try:
                self._conn.executescript(_FTS_SCHEMA)
                self._conn.commit()
                self._fts_ready = True
            except sqlite3.Error as exc:
                logger.warning("FTS5 غير متاح (%s) — سيُستخدم المسح الكامل", exc)
                self._fts_ready = False
            return self._fts_ready

    def close(self) -> None:
        """يغلق اتصال الفهرس."""
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.commit()
                except sqlite3.Error:
                    pass
                self._conn.close()
                self._conn = None
                self._fts_ready = False

    @property
    def available(self) -> bool:
        """هل الفهرس مهيأ وجاهز للبحث؟"""
        return self._conn is not None and self._fts_ready

    # ------------------------------------------------------------------ build
    def _stamp(self, path: str) -> Tuple[int, int]:
        try:
            stat = os.stat(path)
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return (0, 0)

    def _source_row(self, path: str) -> Optional[sqlite3.Row]:
        assert self._conn is not None
        return self._conn.execute("SELECT * FROM sources WHERE path=?", (path,)).fetchone()

    def needs_refresh(self, path: str, kind: str = "db") -> bool:
        """هل يحتاج الملف إلى (إعادة) فهرسة؟"""
        if not os.path.exists(path):
            return False
        row = self._source_row(path)
        if row is None:
            return True
        mtime_ns, size = self._stamp(path)
        return int(row["mtime_ns"]) != mtime_ns or int(row["size"]) != size or row["kind"] != kind

    def index_source(self, path: str, kind: str, scan_limit: int) -> int:
        """يفهرس ملفاً واحداً بالكامل (استبدال كل سجلاته السابقة)."""
        if self._conn is None:
            return 0
        started = time.perf_counter()
        if kind == "txt":
            result = scan_text_file(path)
        else:
            result = scan_database(path, scan_limit, self.schema_cache)
        with self._lock:
            assert self._conn is not None
            try:
                self._conn.execute("DELETE FROM docs WHERE path=?", (path,))
                self._conn.executemany(
                    "INSERT INTO docs (path, tbl, msg_key, seq, source, date, category, "
                    "tags, text, raw_norm, terms) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(path, msg_key) DO UPDATE SET seq=excluded.seq, "
                    "source=excluded.source, date=excluded.date, category=excluded.category, "
                    "tags=excluded.tags, text=excluded.text, raw_norm=excluded.raw_norm, "
                    "terms=excluded.terms",
                    [
                        (
                            d.path,
                            d.tbl,
                            d.msg_key,
                            d.seq,
                            d.source,
                            d.date,
                            d.category,
                            d.tags,
                            d.text,
                            d.raw_norm,
                            d.terms,
                        )
                        for d in result.docs
                    ],
                )
                self._conn.execute("DELETE FROM stats WHERE path=?", (path,))
                self._conn.executemany(
                    "INSERT OR REPLACE INTO stats (path, tbl, total, real, notices, groups_json) "
                    "VALUES (?,?,?,?,?,?)",
                    [
                        (s.path, s.tbl, s.total, s.real, s.notices, groups_to_json(s.groups))
                        for s in result.stats
                    ],
                )
                mtime_ns, size = self._stamp(path)
                self._conn.execute(
                    "INSERT OR REPLACE INTO sources (path, kind, mtime_ns, size, indexed_at, docs) "
                    "VALUES (?,?,?,?,?,?)",
                    (path, kind, mtime_ns, size, int(time.time()), len(result.docs)),
                )
                self._conn.commit()
            except sqlite3.Error as exc:
                logger.warning("تعذر فهرسة %s: %s", path, exc)
                self._conn.rollback()
                return 0
        elapsed = int((time.perf_counter() - started) * 1000)
        logger.info("فهرسة %s (%s): %d سجل في %dms", path, kind, len(result.docs), elapsed)
        return len(result.docs)

    def ensure_indexed(self, sources: Sequence[Tuple[str, str]], scan_limit: int) -> IndexStats:
        """يبني أو يحدّث الفهرس لكل المصادر المطلوبة."""
        stats = IndexStats(fts=self.available)
        started = time.perf_counter()
        if self._conn is None:
            return stats
        for path, kind in sources:
            if not path or not os.path.exists(path):
                continue
            try:
                if not self.needs_refresh(path, kind):
                    continue
                count = self.index_source(path, kind, scan_limit)
            except sqlite3.Error as exc:
                logger.warning("فشل فهرسة %s: %s", path, exc)
                continue
            stats.indexed_sources += 1
            stats.indexed_docs += count
        stats.elapsed_ms = int((time.perf_counter() - started) * 1000)
        if stats.indexed_sources:
            logger.info(
                "تحديث الفهرس: %d مصدر، %d سجل، %dms",
                stats.indexed_sources,
                stats.indexed_docs,
                stats.elapsed_ms,
            )
        return stats

    # ----------------------------------------------------------- incremental
    def upsert_doc(self, doc: Doc) -> None:
        """يضيف/يحدّث سجلاً واحداً (يُستخدم عند إدخال رسالة قناة)."""
        if self._conn is None or not self._fts_ready:
            return
        doc.prepare()
        with self._lock:
            assert self._conn is not None
            try:
                self._conn.execute(
                    "INSERT INTO docs (path, tbl, msg_key, seq, source, date, category, "
                    "tags, text, raw_norm, terms) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(path, msg_key) DO UPDATE SET seq=excluded.seq, "
                    "source=excluded.source, date=excluded.date, category=excluded.category, "
                    "tags=excluded.tags, text=excluded.text, raw_norm=excluded.raw_norm, "
                    "terms=excluded.terms",
                    (
                        doc.path,
                        doc.tbl,
                        doc.msg_key,
                        doc.seq,
                        doc.source,
                        doc.date,
                        doc.category,
                        doc.tags,
                        doc.text,
                        doc.raw_norm,
                        doc.terms,
                    ),
                )
                self._conn.commit()
            except sqlite3.Error as exc:
                logger.warning("تعذر تحديث الفهرس: %s", exc)

    def delete_doc(self, path: str, msg_key: str) -> None:
        """يحذف سجلاً واحداً من الفهرس."""
        if self._conn is None or not self._fts_ready:
            return
        with self._lock:
            assert self._conn is not None
            try:
                self._conn.execute("DELETE FROM docs WHERE path=? AND msg_key=?", (path, msg_key))
                self._conn.commit()
            except sqlite3.Error as exc:
                logger.warning("تعذر حذف سجل من الفهرس: %s", exc)

    def touch_source(self, path: str, docs_delta: int = 0) -> None:
        """يحدّث بصمة المصدر بعد كتابة يقوم بها البوت نفسه.

        يمنع إعادة فهرسة كاملة عند كل رسالة قناة جديدة، لأن ملف الأرشيف
        تغيّر فعلاً لكن الفهرس يعرف التغيير مسبقاً.
        """
        if self._conn is None:
            return
        mtime_ns, size = self._stamp(path)
        with self._lock:
            assert self._conn is not None
            try:
                self._conn.execute(
                    "UPDATE sources SET mtime_ns=?, size=?, docs=docs+? WHERE path=?",
                    (mtime_ns, size, docs_delta, path),
                )
                self._conn.commit()
            except sqlite3.Error:
                pass

    def bump_stats(self, path: str, tbl: str, total_delta: int = 1, real_delta: int = 1) -> None:
        """يعدّل عدّاد جدول في الإحصاءات بعد إدخال/حذف سجل واحد."""
        if self._conn is None:
            return
        with self._lock:
            assert self._conn is not None
            try:
                self._conn.execute(
                    "UPDATE stats SET total=MAX(total+?,0), real=MAX(real+?,0) "
                    "WHERE path=? AND tbl=?",
                    (total_delta, real_delta, path, tbl),
                )
                self._conn.commit()
            except sqlite3.Error:
                pass

    def invalidate_source(self, path: str) -> None:
        """يجعل المصدر بحاجة إلى إعادة فهرسة في الطلب القادم."""
        if self._conn is None:
            return
        with self._lock:
            assert self._conn is not None
            try:
                self._conn.execute("DELETE FROM sources WHERE path=?", (path,))
                self._conn.commit()
            except sqlite3.Error:
                pass
        self.schema_cache.invalidate(path)

    # ---------------------------------------------------------------- search
    def stats_for(self, paths: Iterable[str]) -> List[Tuple[str, int, Dict[str, List[Tuple[str, int]]]]]:
        """يعيد إحصاءات الجداول المخزّنة للمسارات المطلوبة."""
        if self._conn is None:
            return []
        out: List[Tuple[str, int, Dict[str, List[Tuple[str, int]]]]] = []
        with self._lock:
            assert self._conn is not None
            for path in paths:
                try:
                    rows = self._conn.execute(
                        "SELECT tbl, total, groups_json FROM stats WHERE path=? ORDER BY tbl",
                        (path,),
                    ).fetchall()
                except sqlite3.Error:
                    continue
                for row in rows:
                    out.append((row["tbl"], int(row["total"]), groups_from_json(row["groups_json"])))
        return out

    def total_real(self, paths: Iterable[str]) -> int:
        """مجموع السجلات الحقيقية المخزّنة للمسارات المطلوبة."""
        path_list = [p for p in paths if p]
        if self._conn is None or not path_list:
            return 0
        with self._lock:
            assert self._conn is not None
            try:
                row = self._conn.execute(
                    "SELECT COALESCE(SUM(real),0) FROM stats WHERE path IN ("
                    + ",".join("?" * len(path_list))
                    + ")",
                    tuple(path_list),
                ).fetchone()
                return int(row[0]) if row else 0
            except sqlite3.Error:
                return 0

    def path_stats(self, path: str) -> Tuple[List[Any], int, int]:
        """إحصاءات مسار واحد: ``(صفوف، إجمالي الحقيقي، إجمالي الإشعارات)``."""
        if self._conn is None:
            return [], 0, 0
        with self._lock:
            assert self._conn is not None
            try:
                rows = self._conn.execute(
                    "SELECT tbl, total, real, notices, groups_json FROM stats WHERE path=? ORDER BY tbl",
                    (path,),
                ).fetchall()
            except sqlite3.Error:
                return [], 0, 0
        return (
            rows,
            sum(int(row["real"]) for row in rows),
            sum(int(row["notices"]) for row in rows),
        )

    def source_total(self, path: str) -> int:
        """عدد السجلات الحقيقية لمسار واحد (للتشخيص)."""
        return self.path_stats(path)[1]

    def backup_notice(self, paths: Iterable[str]) -> Optional[str]:
        """يعيد أول إشعار نسخة احتياطية مخزّن من قاعدة الأرشيف."""
        if self._conn is None:
            return None
        with self._lock:
            assert self._conn is not None
            for path in paths:
                try:
                    row = self._conn.execute(
                        "SELECT text FROM docs WHERE path=? AND raw_norm LIKE ? LIMIT 1",
                        (path, "%secretarydbbackup%"),
                    ).fetchone()
                except sqlite3.Error:
                    continue
                if row:
                    return row["text"]
        return None

    @staticmethod
    def _match_expression(keywords: Sequence[str]) -> str:
        """يبني تعبير MATCH آمناً: كل جذر بين علامتي اقتباس ومفصولة بـ OR."""
        safe = [k.replace('"', '""') for k in keywords if k]
        return " OR ".join(f'"{k}"' for k in safe)

    def search(
        self,
        keywords: Sequence[str],
        limit: int,
        overview: bool,
        paths: Sequence[str],
    ) -> List[Tuple[Doc, float]]:
        """يبحث في الفهرس ويعيد ``(سجل، ترتيب bm25)`` مرتباً بالأفضل."""
        if not self.available:
            return []
        assert self._conn is not None
        path_list = [p for p in paths if p]
        if not path_list:
            return []
        fetch = max(limit * 10, 80)
        with self._lock:
            try:
                if keywords and not overview:
                    expression = self._match_expression(keywords)
                    if not expression:
                        return []
                    rows = self._conn.execute(
                        "SELECT d.*, bm25(docs_fts) AS rank FROM docs_fts "
                        "JOIN docs d ON d.id = docs_fts.rowid "
                        "WHERE docs_fts MATCH ? AND d.path IN (" + ",".join("?" * len(path_list)) + ") "
                        "ORDER BY rank LIMIT ?",
                        (expression, *path_list, fetch),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        "SELECT d.*, 0.0 AS rank FROM docs d "
                        "WHERE path IN (" + ",".join("?" * len(path_list)) + ") "
                        "ORDER BY id DESC LIMIT ?",
                        (*path_list, fetch),
                    ).fetchall()
            except sqlite3.Error as exc:
                logger.warning("خطأ بحث FTS: %s", exc)
                return []
        return [(self._row_to_doc(row), float(row["rank"])) for row in rows]

    def neighbours(self, path: str, tbl: str, seq: int) -> List[Doc]:
        """يعيد الصفوف المجاورة (قبل/بعد) لتوسيع السياق."""
        return self.neighbours_many([(path, tbl, seq)])

    def neighbours_many(self, keys: Sequence[Tuple[str, str, int]]) -> List[Doc]:
        """يجلب مجاورات عدة صفوف باستعلامات مجمّعة (بدل استعلام لكل صف)."""
        if self._conn is None or not self._fts_ready or not keys:
            return []
        wanted: Dict[Tuple[str, str], set] = {}
        for path, tbl, seq in keys:
            wanted.setdefault((path, tbl), set()).update((seq - 1, seq + 1))
        out: List[Doc] = []
        with self._lock:
            assert self._conn is not None
            for (path, tbl), seqs in wanted.items():
                seq_list = [s for s in seqs if s >= 0]
                if not seq_list:
                    continue
                placeholders = ",".join("?" * len(seq_list))
                try:
                    rows = self._conn.execute(
                        f"SELECT * FROM docs WHERE path=? AND tbl=? AND seq IN ({placeholders}) "
                        "ORDER BY seq",
                        (path, tbl, *seq_list),
                    ).fetchall()
                except sqlite3.Error:
                    continue
                out.extend(self._row_to_doc(row) for row in rows)
        return out

    @staticmethod
    def _row_to_doc(row: sqlite3.Row) -> Doc:
        return Doc(
            path=row["path"],
            tbl=row["tbl"],
            msg_key=row["msg_key"],
            seq=int(row["seq"]),
            source=row["source"],
            date=row["date"],
            category=row["category"],
            tags=row["tags"],
            text=row["text"],
            raw_norm=row["raw_norm"],
            terms=row["terms"],
        )

    def doc_count(self) -> int:
        """عدد السجلات في الفهرس (للاختبارات والتشخيص)."""
        if self._conn is None:
            return 0
        with self._lock:
            assert self._conn is not None
            try:
                return int(self._conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
            except sqlite3.Error:
                return 0


__all__ = ["FtsIndex", "IndexStats", "ScanResult"]
