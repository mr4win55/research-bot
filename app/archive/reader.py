"""قارئ الأرشيف: بحث محلي سريع عبر FTS5 مع مسار مسح احتياطي.

الاستعلام العادي كان يمسح حتى ``ARCHIVE_SCAN_LIMIT`` صفاً من كل جدول في كل
رسالة. الآن يُبنى فهرس FTS5 مرة واحدة (وفي كل مرة يتغيّر ملف الأرشيف)،
ويُستخدم مسار المسح الكامل فقط عند غياب FTS5 أو تعذّر بناء الفهرس.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.archive.index import FtsIndex, IndexStats
from app.archive.introspect import SchemaCache
from app.archive.scan import (
    Doc,
    ScanResult,
    groups_from_json,
    open_readonly,
    scan_database,
    scan_text_file,
)
from app.config import Settings
from app.text import BACKUP_MARK, norm, parse_query, stems

logger = logging.getLogger(__name__)

ARCHIVE_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS archive_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "source_channel TEXT, message_id INTEGER, message_date TEXT, content TEXT NOT NULL, "
    "created_at INTEGER NOT NULL)"
)
ARCHIVE_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS archive_messages_channel ON archive_messages "
    "(source_channel, message_id)"
)

StatsRow = Tuple[str, int, Dict[str, List[Tuple[str, int]]]]


class ArchiveReader:
    """يقرأ الأرشيف المحلي (قواعد SQLite + ملفات TXT) ويبحث فيه."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db_path = settings.archive_db_path
        self.txt_path = settings.archive_txt_path
        self.backup_db = settings.backup_db_path
        self.backup_txt = settings.backup_txt_path
        self.scan_limit = settings.scan_limit
        self.schema_cache = SchemaCache()
        self.index = FtsIndex(settings.index_db_path, self.schema_cache)
        self._lock = threading.RLock()
        self._warned_readonly = False
        self.last_mode = "none"
        # نتيجة آخر محاولة استعادة تلقائية (يعرضها /status)
        self.last_restore = ""
        os.makedirs(settings.import_dir, exist_ok=True)
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._ensure_archive_table()
        self.index.open()

    # ---------------------------------------------------------------- startup
    def _ensure_archive_table(self) -> None:
        """ينشئ جدول ``archive_messages`` إن كان الملف قابلاً للكتابة."""
        try:
            with sqlite3.connect(self.db_path, timeout=30) as conn:
                conn.execute(ARCHIVE_TABLE_SQL)
                conn.execute(ARCHIVE_INDEX_SQL)
                conn.commit()
        except sqlite3.Error as exc:
            if not self._warned_readonly:
                logger.warning("الأرشيف غير قابل للكتابة (%s) — سيُقرأ فقط: %s", self.db_path, exc)
                self._warned_readonly = True

    def warm_index(self) -> IndexStats:
        """يبني/يحدّث الفهرس مسبقاً (يُستدعى عند بدء التشغيل)."""
        if not self.index.open():
            return IndexStats(fts=False)
        return self.index.ensure_indexed(self._sources(), self.scan_limit)

    def close(self) -> None:
        """يغلق اتصال الفهرس."""
        self.index.close()

    def _sources(self) -> List[Tuple[str, str]]:
        sources: List[Tuple[str, str]] = []
        for path in (self.db_path, self.backup_db):
            if path:
                sources.append((path, "db"))
        for path in (self.txt_path, self.backup_txt):
            if path:
                sources.append((path, "txt"))
        return sources

    def channel_message_content(
        self, source: str, message_id: Optional[int]
    ) -> Optional[str]:
        """نص رسالة قناة سبق حفظها (نفس القناة والمعرّف)، أو ``None``.

        يُستخدم لتخطي OCR المتكرر لصور سبق استخراج نصها.
        """
        if message_id is None:
            return None
        try:
            with sqlite3.connect(self.db_path, timeout=30) as conn:
                row = conn.execute(
                    "SELECT content FROM archive_messages "
                    "WHERE source_channel=? AND message_id=? LIMIT 1",
                    (source, message_id),
                ).fetchone()
        except sqlite3.Error:
            return None
        return str(row[0]) if row else None

    def append_ocr_text(
        self, source: str, message_id: Optional[int], text: str
    ) -> bool:
        """يضيف نص صورة مقروءة متأخراً إلى رسالة محفوظة (بلا تكرار)."""
        from app.text import OCR_MARK

        clean = (text or "").strip()
        if message_id is None or not clean:
            return False
        try:
            with sqlite3.connect(self.db_path, timeout=30) as conn:
                row = conn.execute(
                    "SELECT message_date, content FROM archive_messages "
                    "WHERE source_channel=? AND message_id=? LIMIT 1",
                    (source, message_id),
                ).fetchone()
        except sqlite3.Error:
            return False
        if not row:
            return False
        date, content = str(row[0] or ""), str(row[1] or "")
        if OCR_MARK in content:
            return False
        updated = (content + "\n" + OCR_MARK + ": " + clean + "]").strip()
        return self.ingest_channel_message(source, message_id, date, updated)

    # ----------------------------------------------------------------- ingest
    def ingest_channel_message(
        self, source: str, message_id: Optional[int], date: str, content: str
    ) -> bool:
        """يضيف رسالة قناة إلى الأرشيف ويزامن الفهرس فوراً.

        تُرجع ``True`` عند الحفظ. تُستبدل الرسالة السابقة بنفس المعرّف
        (حالة تعديل رسالة في القناة).
        """
        text = (content or "").strip()
        if not text:
            return False
        old_rowid = -1
        try:
            with sqlite3.connect(self.db_path, timeout=30) as conn:
                if message_id is not None:
                    row = conn.execute(
                        "SELECT id FROM archive_messages WHERE source_channel=? AND message_id=?",
                        (source, message_id),
                    ).fetchone()
                    old_rowid = int(row[0]) if row else -1
                    conn.execute(
                        "DELETE FROM archive_messages WHERE source_channel=? AND message_id=?",
                        (source, message_id),
                    )
                cursor = conn.execute(
                    "INSERT INTO archive_messages "
                    "(source_channel, message_id, message_date, content, created_at) "
                    "VALUES (?,?,?,?,?)",
                    (source, message_id, date, text, int(time.time())),
                )
                conn.commit()
                rowid = int(cursor.lastrowid or 0)
        except sqlite3.Error as exc:
            if not self._warned_readonly:
                logger.warning("تعذر حفظ رسالة القناة في الأرشيف: %s", exc)
                self._warned_readonly = True
            return False

        if self.index.available and message_id is not None:
            edited = old_rowid > 0
            if edited:
                self.index.delete_doc(self.db_path, f"archive_messages:{old_rowid}")
            self.index.upsert_doc(
                Doc(
                    path=self.db_path,
                    tbl="archive_messages",
                    msg_key=f"archive_messages:{rowid}",
                    seq=rowid,
                    source=source,
                    date=date,
                    category="عام",
                    tags="",
                    text=text,
                ).prepare()
            )
            # بصمة المصدر تُحدّث لكي لا تُعاد فهرسة كل شيء عند الرسالة القادمة
            self.index.touch_source(self.db_path, docs_delta=0 if edited else 1)
            if not edited:
                self.index.bump_stats(self.db_path, "archive_messages")
        else:
            self.index.invalidate_source(self.db_path)
        return True

    # ---------------------------------------------------------------- import
    def import_file(self, tmp_path: str, name: str) -> str:
        """يستورد ملف نسخة احتياطية مرسل إلى القناة.

        يعيد: ``db`` أو ``txt`` أو ``invalid`` (ليس SQLite صالحاً) أو ``skip``.
        """
        low = (name or "").lower()
        if low.endswith((".db", ".sqlite", ".sqlite3")):
            try:
                with open(tmp_path, "rb") as handle:
                    header = handle.read(16)
            except OSError as exc:
                logger.warning("تعذر قراءة الملف المؤقت: %s", exc)
                return "invalid"
            if not header.startswith(b"SQLite format 3"):
                return "invalid"
            try:
                conn = open_readonly(tmp_path)
                try:
                    conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
                finally:
                    conn.close()
            except sqlite3.Error as exc:
                logger.warning("ملف النسخة ليس قاعدة صالحة: %s", exc)
                return "invalid"
            os.replace(tmp_path, self.backup_db)
            self.index.invalidate_source(self.backup_db)
            self.schema_cache.invalidate(self.backup_db)
            return "db"
        if low.endswith(".txt"):
            os.replace(tmp_path, self.backup_txt)
            self.index.invalidate_source(self.backup_txt)
            return "txt"
        return "skip"

    # ---------------------------------------------------------------- search
    def search(self, query: str, limit: int = 12) -> Dict[str, Any]:
        """يبحث في الأرشيف ويعيد الحقول التي تتوقعها طبقة العرض."""
        keywords, overview, wants_ai = parse_query(query)
        paths = [p for p in (self.db_path, self.backup_db) if p and os.path.exists(p)]
        if self.index.open():
            try:
                self.index.ensure_indexed(self._sources(), self.scan_limit)
                result = self._search_index(keywords, overview, wants_ai, limit, paths)
                self.last_mode = "fts"
                return result
            except Exception as exc:  # noqa: BLE001 - أي فشل بالفهرس يعود للمسح
                logger.warning("تعذر البحث بالفهرس، مسح كامل: %s", exc)
        result = self._search_scan(keywords, overview, wants_ai, limit)
        self.last_mode = "scan"
        return result

    def _result(
        self,
        hits: List[Dict[str, Any]],
        stats: List[StatsRow],
        backup: Optional[str],
        real: int,
        overview: bool,
        keywords: List[str],
        wants_ai: bool,
        mode: str,
        limit: int = 12,
    ) -> Dict[str, Any]:
        seen: set = set()
        uniq: List[Dict[str, Any]] = []
        for hit in hits:
            key = hit["_k"]
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            uniq.append(hit)

        # نفس أولوية النسخة السابقة: كلمات أكثر، ثم السياق المجاور، ثم ترتيب bm25
        uniq.sort(
            key=lambda h: (h["score"], -float(h.get("_rank", 0.0)), 0 if h.get("context_neighbor") else 1),
            reverse=True,
        )
        if keywords and not overview and uniq and uniq[0]["score"] >= 3:
            strong = [h for h in uniq if h["score"] >= 2 or h.get("context_neighbor")]
            if strong:
                uniq = strong
        selected = uniq[: max(1, limit)]
        return {
            "hits": selected,
            "context_bundle": [
                {
                    "source": h["source"],
                    "date": h["date"] or "غير محدد",
                    "category": h["category"] or "عام",
                    "text": h["text"],
                    "context_neighbor": h.get("context_neighbor", False),
                }
                for h in selected
            ],
            "stats": stats,
            "backup": backup,
            "real": real,
            "overview": overview,
            "keywords": keywords,
            "wants_ai": wants_ai,
            "mode": mode,
        }

    @staticmethod
    def _score(doc: Doc, keywords: Sequence[str]) -> int:
        if not keywords:
            return 0
        raw = doc.raw_norm or norm(doc.text)
        tokens = set(doc.terms.split()) or set(stems(doc.text))
        return sum(1 for k in keywords if k in raw or k in tokens)

    def _doc_hit(
        self, doc: Doc, score: int, neighbour: bool = False, rank: float = 0.0
    ) -> Dict[str, Any]:
        return {
            "source": doc.source or doc.tbl,
            "date": doc.date,
            "category": doc.category or "عام",
            "tags": doc.tags,
            "text": doc.text[:1200],
            "score": score,
            "context_neighbor": neighbour,
            "_k": (doc.raw_norm or norm(doc.text))[:200],
            "_rank": rank,
        }

    def _search_index(
        self,
        keywords: List[str],
        overview: bool,
        wants_ai: bool,
        limit: int,
        paths: List[str],
    ) -> Dict[str, Any]:
        rows = self.index.search(keywords, limit, overview, paths)
        hits: List[Dict[str, Any]] = []

        if not keywords or overview:
            # نظرة شاملة: عيّنة من كل مصدر/جدول كما في السلوك السابق
            grouped: Dict[Tuple[str, str], List[Doc]] = {}
            for doc, _rank in rows:
                if BACKUP_MARK in doc.raw_norm:
                    continue
                grouped.setdefault((doc.path, doc.tbl), []).append(doc)
            for docs in grouped.values():
                docs = docs[:120]
                step = max(1, len(docs) // 8)
                sampled = docs[:6] + [docs[i] for i in range(6, len(docs), step)][:6]
                for doc in sampled:
                    hits.append(self._doc_hit(doc, max(self._score(doc, keywords), 1)))
        else:
            seen_pairs: set = set()
            candidates: List[Tuple[Doc, int, float]] = []
            for doc, rank in rows:
                if BACKUP_MARK in doc.raw_norm:
                    continue
                key = (doc.path, doc.tbl, doc.seq)
                score = self._score(doc, keywords)
                if score <= 0 or key in seen_pairs:
                    continue
                seen_pairs.add(key)
                candidates.append((doc, score, rank))

            # جلب كل المجاورات باستعلامات مجمّعة ثم ربطها بأصلها
            neighbour_docs = self.index.neighbours_many(
                [(doc.path, doc.tbl, doc.seq) for doc, _score, _rank in candidates]
            )
            docs_by_key = {
                (neighbour.path, neighbour.tbl, neighbour.seq): neighbour
                for neighbour in neighbour_docs
            }

            for doc, score, rank in candidates:
                hits.append(self._doc_hit(doc, score, rank=rank))
                for position in (doc.seq - 1, doc.seq + 1):
                    neighbour = docs_by_key.get((doc.path, doc.tbl, position))
                    if neighbour is None or BACKUP_MARK in neighbour.raw_norm:
                        continue
                    key = (neighbour.path, neighbour.tbl, neighbour.seq)
                    if key in seen_pairs:
                        continue
                    same_scope = neighbour.source == doc.source or (
                        doc.date and neighbour.date[:10] == doc.date[:10]
                    )
                    if not same_scope:
                        continue
                    seen_pairs.add(key)
                    hits.append(
                        self._doc_hit(
                            neighbour,
                            max(self._score(neighbour, keywords), 1),
                            True,
                            rank,
                        )
                    )

        stats = [row for row in self.index.stats_for(paths) if row[0]]
        # إشعار النسخة يُعرض في النظرة الشاملة أو عند غياب أي نتيجة فقط،
        # وقراءته تمسح الفهرس كاملاً لذا نتجنّبها في كل استعلام عادي.
        backup = self.index.backup_notice(paths) if (overview or not hits) else None
        return self._result(
            hits,
            stats,
            backup,
            self.index.total_real(paths),
            overview,
            keywords,
            wants_ai,
            mode="fts",
            limit=limit,
        )

    def _search_scan(
        self,
        keywords: List[str],
        overview: bool,
        wants_ai: bool,
        limit: int,
    ) -> Dict[str, Any]:
        """المسار الاحتياطي: مسح كامل كما في النسخة السابقة."""
        hits: List[Dict[str, Any]] = []
        stats: List[StatsRow] = []
        backup: Optional[str] = None
        real = 0

        for path in (self.db_path, self.backup_db):
            if not path or not os.path.exists(path):
                continue
            result = scan_database(path, self.scan_limit, self.schema_cache)
            backup = backup or result.backup
            real += result.real
            stats.extend((s.tbl, s.total, s.groups) for s in result.stats)
            hits.extend(self._expand_scan(result, keywords, overview))

        for path in (self.txt_path, self.backup_txt):
            if not path or not os.path.exists(path):
                continue
            result = scan_text_file(path)
            backup = backup or result.backup
            real += result.real
            hits.extend(self._expand_scan(result, keywords, overview))

        return self._result(
            hits, stats, backup, real, overview, keywords, wants_ai, mode="scan", limit=limit
        )

    def _expand_scan(
        self, result: ScanResult, keywords: List[str], overview: bool
    ) -> List[Dict[str, Any]]:
        """يطبّق الترشيح وتوسيع السياق على نتيجة مسح، جدولاً جدولاً."""
        groups: Dict[str, List[Doc]] = {}
        for doc in result.docs:
            groups.setdefault(doc.tbl, []).append(doc)

        out: List[Dict[str, Any]] = []
        for records in groups.values():
            if not keywords or overview:
                sample_step = max(1, len(records) // 8)
                sampled = records[:6] + [records[i] for i in range(6, len(records), sample_step)][:6]
                out.extend(
                    self._doc_hit(doc, max(self._score(doc, keywords), 1)) for doc in sampled
                )
                continue

            scores = [self._score(doc, keywords) for doc in records]
            matched = {index for index, score in enumerate(scores) if score > 0}
            expanded = set(matched)
            for index in matched:
                doc = records[index]
                for delta in (-1, 1):
                    neighbour_index = index + delta
                    if not (0 <= neighbour_index < len(records)):
                        continue
                    neighbour = records[neighbour_index]
                    if neighbour_index in matched:
                        continue
                    same_scope = neighbour.source == doc.source or (
                        doc.date and neighbour.date[:10] == doc.date[:10]
                    )
                    if same_scope:
                        expanded.add(neighbour_index)

            for index in sorted(expanded):
                neighbour = index not in matched
                score = max(scores[index], 1) if neighbour else scores[index]
                out.append(self._doc_hit(records[index], score, neighbour))
        return out

    # --------------------------------------------------------------- diagnose
    def diagnose(self) -> str:
        """تقرير فحص: هل يقرأ البوت بيانات حقيقية أم إشعار النسخة فقط؟"""
        lines: List[str] = []
        total_real = 0
        use_index = self.index.open()
        if use_index:
            try:
                self.index.ensure_indexed(self._sources(), self.scan_limit)
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر تحديث الفهرس للتشخيص: %s", exc)
                use_index = False

        for label, path in (("القاعدة الرئيسية", self.db_path), ("النسخة المستوردة", self.backup_db)):
            if not path or not os.path.exists(path):
                lines.append(f"• {label}: غير موجودة (`{path}`)")
                continue
            size_kb = os.path.getsize(path) // 1024
            if use_index:
                rows, real, notices = self.index.path_stats(path)
                stats_rows = [
                    (row["tbl"], int(row["total"]), groups_from_json(row["groups_json"]))
                    for row in rows
                    if row["tbl"]
                ]
            else:
                result = scan_database(path, self.scan_limit, self.schema_cache)
                stats_rows = [(s.tbl, s.total, s.groups) for s in result.stats]
                real, notices = result.real, result.notices
            total_real += real
            lines.append(
                f"• {label}: `{path}` — {size_kb}KB | سجلات حقيقية: {real} | إشعارات نسخ: {notices}"
            )
            for tbl, count, groups in stats_rows:
                grouped = " ؛ ".join(
                    f"{col}: " + "، ".join(f"{v}={n}" for v, n in items)
                    for col, items in groups.items()
                )
                lines.append(f"   - جدول {tbl}: {count} صف" + (f" ({grouped})" if grouped else ""))
            if not stats_rows:
                lines.append("   - لا توجد جداول بأعمدة نصية قابلة للبحث")

        for label, path in (("ملف TXT", self.txt_path), ("TXT مستورد", self.backup_txt)):
            if not path or not os.path.exists(path):
                continue
            real = self.index.source_total(path) if use_index else scan_text_file(path).real
            total_real += real
            lines.append(f"• {label}: `{path}` — كتل حقيقية: {real}")

        verdict = (
            f"✅ **يقرأ من داخل الأرشيف** (إجمالي السجلات الحقيقية: {total_real})"
            if total_real > 0
            else "❌ **لا يقرأ من داخل الأرشيف** — يرى إشعار النسخة فقط أو لا شيء. "
            "أرسل ملف `.db` للقناة أو اضبط `ARCHIVE_DB_PATH`."
        )
        return verdict + "\n\n" + "\n".join(lines)


__all__ = ["ArchiveReader", "ARCHIVE_TABLE_SQL"]
