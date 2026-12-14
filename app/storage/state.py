"""قاعدة الحالة: الحصص والكاش والطلبات المعلّقة.

كل الطرق متزامنة (SQLite) وتُنفَّذ من معالجات ``asyncio`` عبر
:func:`app.concurrency.run_db` أو عبر الأغلفة غير المتزامنة في نهاية الملف.
اتصال واحد طويل العمر مع قفل خيطي، حتى لا يُفتح ملف لكل استعلام.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.concurrency import run_db
from app.config import Settings

logger = logging.getLogger(__name__)


def _now() -> float:
    """ساعة النظام الحالية (قابلة للاستبدال في الاختبارات)."""
    return time.time()


class StateManager:
    """إدارة ``bot_state.db``: حصص الاستخدام، الكاش، والطلبات المعلّقة."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db_path = settings.state_db_path
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = sqlite3.connect(
            self.db_path, timeout=30, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._init_schema()

    # ------------------------------------------------------------------ schema
    def _init_schema(self) -> None:
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS quota_usage (day_key TEXT NOT NULL, month_key TEXT NOT NULL, "
                "cf_calls INTEGER NOT NULL DEFAULT 0, cf_neurons_est INTEGER NOT NULL DEFAULT 0, "
                "gemini_calls INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day_key))"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS pending_searches (token TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, "
                "query TEXT NOT NULL, archive_records_json TEXT NOT NULL, created_at INTEGER NOT NULL)"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS ext_cache (qkey TEXT PRIMARY KEY, text TEXT NOT NULL, "
                "sources_json TEXT NOT NULL, created_at INTEGER NOT NULL)"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS analysis_cache (akey TEXT PRIMARY KEY, text TEXT NOT NULL, "
                "created_at INTEGER NOT NULL)"
            )
            # إحصاءات OCR لكل نموذج في اليوم (للتبديل عند الضعف)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS ocr_stats (day_key TEXT NOT NULL, model TEXT NOT NULL, "
                "attempts INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0, "
                "neurons INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day_key, model))"
            )
            # حد الإثراء اليومي وكاش إجابات JSON
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS enrich_usage (day_key TEXT PRIMARY KEY, "
                "calls INTEGER NOT NULL DEFAULT 0)"
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS enrich_cache (ekey TEXT PRIMARY KEY, "
                "text TEXT NOT NULL, created_at INTEGER NOT NULL)"
            )
            # قنوات المصدر المكتشفة من حساب Telethon (بلا تكرار، حروف موحّدة)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS discovered_channels ("
                "username TEXT PRIMARY KEY COLLATE NOCASE, added_at INTEGER NOT NULL)"
            )
            # ذاكرة الصور: كل صورة تُقرأ مرة واحدة فقط، فلا تتكرر ولا تُحرق الحصة
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS ocr_images (image_key TEXT PRIMARY KEY, "
                "text TEXT NOT NULL, created_at INTEGER NOT NULL)"
            )
            # طابور الصور التي لم تُقرأ بعد (انتهت الحصة) لإعادة المحاولة تلقائياً
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS ocr_queue (image_key TEXT PRIMARY KEY, "
                "source TEXT NOT NULL DEFAULT '', ref TEXT NOT NULL DEFAULT '', "
                "created_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0)"
            )
            # مؤشر آخر معرّف رسالة لكل قناة: يمنع إعادة قراءة القديم كل مرة
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS channel_cursors (channel_key TEXT PRIMARY KEY, "
                "last_message_id INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL)"
            )
            self._conn.commit()

    def close(self) -> None:
        """يغلق اتصال قاعدة الحالة (يُستدعى عند الإيقاف)."""
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.commit()
                except sqlite3.Error:
                    pass
                self._conn.close()
                self._conn = None

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _keys() -> Tuple[str, str]:
        now = datetime.now(timezone.utc)
        return now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")

    def _row(self, conn: sqlite3.Connection) -> Tuple[str, str]:
        day, month = self._keys()
        conn.execute(
            "INSERT OR IGNORE INTO quota_usage (day_key, month_key) VALUES (?, ?)", (day, month)
        )
        return day, month

    # ------------------------------------------------------------------- حصص
    def can_use_cloudflare(self, est: int) -> bool:
        """هل تكفي حصة Cloudflare اليومية لطلب تقديري بعدد ``est`` neuron؟"""
        with self._lock:
            assert self._conn is not None
            day, _ = self._row(self._conn)
            row = self._conn.execute(
                "SELECT cf_neurons_est FROM quota_usage WHERE day_key=?", (day,)
            ).fetchone()
            used = row[0] if row else 0
            return used + est <= self.settings.cf_daily_neuron_limit

    def record_cloudflare_usage(self, est: int) -> None:
        """يسجّل طلب Cloudflare واحداً مع تقدير الـ neurons."""
        with self._lock:
            assert self._conn is not None
            day, _ = self._row(self._conn)
            self._conn.execute(
                "UPDATE quota_usage SET cf_calls=cf_calls+1, cf_neurons_est=cf_neurons_est+? WHERE day_key=?",
                (max(1, int(est)), day),
            )
            self._conn.commit()

    def can_use_gemini(self) -> bool:
        """هل ما زال ضمن حد Gemini اليومي والشهري؟"""
        with self._lock:
            assert self._conn is not None
            day, month = self._row(self._conn)
            day_calls = self._conn.execute(
                "SELECT gemini_calls FROM quota_usage WHERE day_key=?", (day,)
            ).fetchone()[0]
            month_calls = self._conn.execute(
                "SELECT COALESCE(SUM(gemini_calls),0) FROM quota_usage WHERE month_key=?", (month,)
            ).fetchone()[0]
            return (
                day_calls < self.settings.gemini_daily_req_limit
                and month_calls < self.settings.gemini_monthly_req_limit
            )

    def record_gemini_usage(self) -> None:
        """يسجّل طلب Gemini واحداً."""
        with self._lock:
            assert self._conn is not None
            day, _ = self._row(self._conn)
            self._conn.execute(
                "UPDATE quota_usage SET gemini_calls=gemini_calls+1 WHERE day_key=?", (day,)
            )
            self._conn.commit()

    def get_quota_summary(self) -> Dict[str, Any]:
        """ملخص الحصص الحالي لعرضه في ``/status``."""
        with self._lock:
            assert self._conn is not None
            day, month = self._row(self._conn)
            row = self._conn.execute(
                "SELECT cf_calls, cf_neurons_est, gemini_calls FROM quota_usage WHERE day_key=?",
                (day,),
            ).fetchone()
            month_calls = self._conn.execute(
                "SELECT COALESCE(SUM(gemini_calls),0) FROM quota_usage WHERE month_key=?", (month,)
            ).fetchone()[0]
            return {
                "day": day,
                "month": month,
                "cf_calls": row["cf_calls"],
                "cf_neurons": row["cf_neurons_est"],
                "gem_day": row["gemini_calls"],
                "gem_month": month_calls,
                "ocr_images": self.ocr_images_today(),
            }

    # ------------------------------------------------------------------ كاش
    def get_ext_cache(self, key: str) -> Optional[Dict[str, Any]]:
        """يعيد نتيجة بحث خارجي مخزّنة إن لم ينتهِ عمرها."""
        with self._lock:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT text, sources_json, created_at FROM ext_cache WHERE qkey=?", (key,)
            ).fetchone()
        if row and _now() - row["created_at"] <= self.settings.ext_cache_ttl:
            return {
                "ok": True,
                "error": "",
                "text": row["text"],
                "sources": json.loads(row["sources_json"]),
            }
        return None

    def save_ext_cache(self, key: str, text: str, sources: List[Dict[str, str]]) -> None:
        """يخزّن نتيجة بحث خارجي ويحذف المنتهية."""
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                "DELETE FROM ext_cache WHERE created_at < ?",
                (int(_now()) - self.settings.ext_cache_ttl,),
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO ext_cache (qkey, text, sources_json, created_at) VALUES (?,?,?,?)",
                (key, text, json.dumps(sources, ensure_ascii=False), int(_now())),
            )
            self._conn.commit()

    def get_analysis_cache(self, key: str) -> Optional[str]:
        """يعيد تحليلاً مخزّناً إن لم ينتهِ عمره."""
        with self._lock:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT text, created_at FROM analysis_cache WHERE akey=?", (key,)
            ).fetchone()
        if row and _now() - row["created_at"] <= self.settings.analysis_cache_ttl:
            return row["text"]
        return None

    def save_analysis_cache(self, key: str, text: str) -> None:
        """يخزّن تحليلاً ويحذف المنتهية."""
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                "DELETE FROM analysis_cache WHERE created_at < ?",
                (int(_now()) - self.settings.analysis_cache_ttl,),
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO analysis_cache (akey, text, created_at) VALUES (?,?,?)",
                (key, text, int(_now())),
            )
            self._conn.commit()

    # ------------------------------------------------------------------ OCR
    def record_ocr_attempt(self, model: str, ok: bool, neurons: int = 0) -> None:
        """يسجّل محاولة OCR لنموذج: نجاح/فشل وعدد neurons التقديري."""
        with self._lock:
            assert self._conn is not None
            day, _ = self._row(self._conn)
            self._conn.execute(
                "INSERT INTO ocr_stats (day_key, model, attempts, failures, neurons) "
                "VALUES (?,?,1,?,?)"
                " ON CONFLICT(day_key, model) DO UPDATE SET attempts=attempts+1, "
                "failures=failures+excluded.failures, neurons=neurons+excluded.neurons",
                (day, model, 0 if ok else 1, max(0, int(neurons))),
            )
            self._conn.commit()

    def ocr_stats(self, day_key: str = "") -> Dict[str, Dict[str, int]]:
        """إحصاءات OCR لليوم: ``{model: {attempts, failures, neurons}}``."""
        with self._lock:
            assert self._conn is not None
            day = day_key or self._keys()[0]
            rows = self._conn.execute(
                "SELECT model, attempts, failures, neurons FROM ocr_stats WHERE day_key=?",
                (day,),
            ).fetchall()
        return {
            str(row["model"]): {
                "attempts": int(row["attempts"]),
                "failures": int(row["failures"]),
                "neurons": int(row["neurons"]),
            }
            for row in rows
        }

    def ocr_attempts_today(self) -> int:
        """عدد محاولات OCR اليوم (كل النماذج)."""
        with self._lock:
            assert self._conn is not None
            day = self._keys()[0]
            row = self._conn.execute(
                "SELECT COALESCE(SUM(attempts),0) FROM ocr_stats WHERE day_key=?", (day,)
            ).fetchone()
        return int(row[0] or 0)

    def can_use_ocr(self, limit: int) -> bool:
        """هل ما زال ضمن حد صور OCR اليومي؟ (0 = بلا حد)"""
        if limit <= 0:
            return True
        return self.ocr_attempts_today() < limit

    def ocr_images_today(self) -> int:
        """عدد الصور التي نجح قراءتها اليوم (attempts - failures لكل النماذج)."""
        with self._lock:
            assert self._conn is not None
            day = self._keys()[0]
            row = self._conn.execute(
                "SELECT COALESCE(SUM(attempts - failures),0) FROM ocr_stats WHERE day_key=?",
                (day,),
            ).fetchone()
        return int(row[0] or 0)

    # ------------------------------------------------------ ذاكرة صور OCR
    def get_ocr_text(self, key: str) -> Optional[str]:
        """نص صورة سبق قراءتها (نفس المفتاح)، أو ``None``."""
        if not key:
            return None
        with self._lock:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT text FROM ocr_images WHERE image_key=?", (key,)
            ).fetchone()
        return str(row[0]) if row else None

    def save_ocr_text(self, key: str, text: str) -> None:
        """يخزّن نص صورة مقروءة حتى لا تُقرأ مرة أخرى."""
        if not key or not (text or "").strip():
            return
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                "INSERT OR REPLACE INTO ocr_images (image_key, text, created_at) VALUES (?,?,?)",
                (key, text.strip(), int(_now())),
            )
            self._conn.commit()

    # ------------------------------------------------------- طابور صور OCR
    def enqueue_ocr(self, key: str, source: str, ref: str) -> bool:
        """يضيف صورة إلى طابور القراءة المتأخرة. يعيد ``True`` إن أُضيفت."""
        if not key or not ref:
            return False
        with self._lock:
            assert self._conn is not None
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO ocr_queue (image_key, source, ref, created_at) "
                "VALUES (?,?,?,?)",
                (key, source, ref, int(_now())),
            )
            self._conn.commit()
            return bool(cursor.rowcount)

    def pending_ocr(self, limit: int = 5) -> List[Dict[str, Any]]:
        """أقدم صور الطابور أولاً."""
        with self._lock:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT image_key, source, ref, created_at, attempts FROM ocr_queue "
                "ORDER BY created_at, rowid LIMIT ?",
                (max(0, int(limit)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def drop_ocr(self, key: str) -> None:
        """يحذف صورة من الطابور بعد قراءتها أو نفاد المحاولات."""
        if not key:
            return
        with self._lock:
            assert self._conn is not None
            self._conn.execute("DELETE FROM ocr_queue WHERE image_key=?", (key,))
            self._conn.commit()

    def bump_ocr_attempt(self, key: str) -> int:
        """يزيد عدد محاولات صورة في الطابور ويعيد العدد الجديد."""
        if not key:
            return 0
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                "UPDATE ocr_queue SET attempts=attempts+1 WHERE image_key=?", (key,)
            )
            row = self._conn.execute(
                "SELECT attempts FROM ocr_queue WHERE image_key=?", (key,)
            ).fetchone()
            self._conn.commit()
        return int(row[0]) if row else 0

    # ------------------------------------------------- مؤشر آخر رسالة بقناة
    def get_channel_cursor(self, key: str) -> int:
        """آخر معرّف رسالة قُرئت في القناة، أو 0 إن لم تُقرأ بعد."""
        if not key:
            return 0
        with self._lock:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT last_message_id FROM channel_cursors WHERE channel_key=?", (key,)
            ).fetchone()
        return int(row[0] or 0) if row else 0

    def set_channel_cursor(self, key: str, message_id: int) -> None:
        """يحفظ آخر معرّف رسالة قُرئت في القناة (لا يتراجع للخلف)."""
        if not key:
            return
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                "INSERT INTO channel_cursors (channel_key, last_message_id, updated_at) "
                "VALUES (?,?,?) ON CONFLICT(channel_key) DO UPDATE SET "
                "last_message_id=excluded.last_message_id, updated_at=excluded.updated_at "
                "WHERE excluded.last_message_id > channel_cursors.last_message_id",
                (key, int(message_id), int(_now())),
            )
            self._conn.commit()

    def ocr_queue_count(self) -> int:
        """عدد الصور المنتظرة في الطابور."""
        with self._lock:
            assert self._conn is not None
            row = self._conn.execute("SELECT COUNT(*) FROM ocr_queue").fetchone()
        return int(row[0] or 0)

    # --------------------------------------------------------------- إثراء
    def enrich_calls_today(self) -> int:
        """عدد استدعاءات الإثراء اليوم."""
        with self._lock:
            assert self._conn is not None
            day, _ = self._row(self._conn)
            row = self._conn.execute(
                "SELECT calls FROM enrich_usage WHERE day_key=?", (day,)
            ).fetchone()
        return int(row[0] or 0) if row else 0

    def can_use_enrich(self, limit: int) -> bool:
        """هل ما زال ضمن حد الإثراء اليومي؟ (0 = بلا حد)"""
        if limit <= 0:
            return True
        return self.enrich_calls_today() < limit

    def record_enrich_call(self) -> None:
        """يسجّل استدعاء إثراء واحداً (حتى لو فشل)."""
        with self._lock:
            assert self._conn is not None
            day, _ = self._row(self._conn)
            self._conn.execute(
                "INSERT INTO enrich_usage (day_key, calls) VALUES (?,1) "
                "ON CONFLICT(day_key) DO UPDATE SET calls=calls+1",
                (day,),
            )
            self._conn.commit()

    def get_enrich_cache(self, key: str, ttl: int) -> Optional[str]:
        """يعيد إجابة إثراء مخزّنة إن لم ينتهِ عمرها."""
        with self._lock:
            assert self._conn is not None
            row = self._conn.execute(
                "SELECT text, created_at FROM enrich_cache WHERE ekey=?", (key,)
            ).fetchone()
        if row and _now() - row["created_at"] <= max(0, ttl):
            return row["text"]
        return None

    def save_enrich_cache(self, key: str, text: str, ttl: int) -> None:
        """يخزّن إجابة إثراء ويحذف المنتهية."""
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                "DELETE FROM enrich_cache WHERE created_at < ?",
                (int(_now()) - max(0, ttl),),
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO enrich_cache (ekey, text, created_at) VALUES (?,?,?)",
                (key, text, int(_now())),
            )
            self._conn.commit()

    # -------------------------------------------------------- طلبات معلّقة
    def save_pending(self, token: str, chat_id: int, query: str) -> None:
        """يحفظ طلب بحث خارجي بانتظار ضغط الزر (صلاحية 900 ثانية)."""
        now = int(_now())
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                "DELETE FROM pending_searches WHERE created_at < ?",
                (now - self.settings.pending_ttl,),
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO pending_searches VALUES (?,?,?,?,?)",
                (token, chat_id, query, "[]", now),
            )
            self._conn.commit()

    def pop_pending(self, token: str, chat_id: int) -> Optional[str]:
        """يستخرج سؤال الطلب المعلّق ويحذفه، أو ``None`` إن انتهت صلاحيته."""
        with self._lock:
            assert self._conn is not None
            self._conn.execute(
                "DELETE FROM pending_searches WHERE created_at < ?",
                (int(_now()) - self.settings.pending_ttl,),
            )
            row = self._conn.execute(
                "SELECT query FROM pending_searches WHERE token=? AND chat_id=?", (token, chat_id)
            ).fetchone()
            self._conn.execute("DELETE FROM pending_searches WHERE token=?", (token,))
            self._conn.commit()
            return row["query"] if row else None

    # -------------------------------------------------- قنوات المصدر المكتشفة
    def list_channels(self) -> List[str]:
        """أسماء القنوات المكتشفة بالترتيب الذي أُضيفت به."""
        with self._lock:
            assert self._conn is not None
            rows = self._conn.execute(
                "SELECT username FROM discovered_channels ORDER BY added_at, rowid"
            ).fetchall()
            return [row["username"] for row in rows]

    def add_channels(self, names: Sequence[str]) -> List[str]:
        """يضيف أسماء جديدة فقط (بلا تكرار وبلا حساسية لحالة الحروف)."""
        added: List[str] = []
        now = int(_now())
        with self._lock:
            assert self._conn is not None
            for name in names:
                username = (name or "").strip().lstrip("@").strip()
                if not username:
                    continue
                cursor = self._conn.execute(
                    "INSERT OR IGNORE INTO discovered_channels (username, added_at) VALUES (?,?)",
                    (username, now),
                )
                if cursor.rowcount:
                    added.append(username)
            self._conn.commit()
        return added

    def remove_channel(self, name: str) -> bool:
        """يحذف قناة مكتشفة. يعيد ``True`` إن كانت موجودة."""
        username = (name or "").strip().lstrip("@").strip()
        if not username:
            return False
        with self._lock:
            assert self._conn is not None
            cursor = self._conn.execute(
                "DELETE FROM discovered_channels WHERE username = ? COLLATE NOCASE", (username,)
            )
            self._conn.commit()
            return bool(cursor.rowcount)

    # ------------------------------------------------------- أغلفة غير متزامنة
    async def acan_use_cloudflare(self, est: int) -> bool:
        return await run_db(self.can_use_cloudflare, est)

    async def arecord_cloudflare_usage(self, est: int) -> None:
        await run_db(self.record_cloudflare_usage, est)

    async def acan_use_gemini(self) -> bool:
        return await run_db(self.can_use_gemini)

    async def arecord_gemini_usage(self) -> None:
        await run_db(self.record_gemini_usage)

    async def aget_quota_summary(self) -> Dict[str, Any]:
        return await run_db(self.get_quota_summary)

    async def aget_ext_cache(self, key: str) -> Optional[Dict[str, Any]]:
        return await run_db(self.get_ext_cache, key)

    async def asave_ext_cache(self, key: str, text: str, sources: List[Dict[str, str]]) -> None:
        await run_db(self.save_ext_cache, key, text, sources)

    async def aget_analysis_cache(self, key: str) -> Optional[str]:
        return await run_db(self.get_analysis_cache, key)

    async def asave_analysis_cache(self, key: str, text: str) -> None:
        await run_db(self.save_analysis_cache, key, text)

    async def arecord_ocr_attempt(self, model: str, ok: bool, neurons: int = 0) -> None:
        await run_db(self.record_ocr_attempt, model, ok, neurons)

    async def aocr_stats(self) -> Dict[str, Dict[str, int]]:
        return await run_db(self.ocr_stats)

    async def acan_use_ocr(self, limit: int) -> bool:
        return await run_db(self.can_use_ocr, limit)

    async def aget_ocr_text(self, key: str) -> Optional[str]:
        return await run_db(self.get_ocr_text, key)

    async def asave_ocr_text(self, key: str, text: str) -> None:
        await run_db(self.save_ocr_text, key, text)

    async def aenqueue_ocr(self, key: str, source: str, ref: str) -> bool:
        return await run_db(self.enqueue_ocr, key, source, ref)

    async def apending_ocr(self, limit: int = 5) -> List[Dict[str, Any]]:
        return await run_db(self.pending_ocr, limit)

    async def adrop_ocr(self, key: str) -> None:
        await run_db(self.drop_ocr, key)

    async def abump_ocr_attempt(self, key: str) -> int:
        return await run_db(self.bump_ocr_attempt, key)

    async def aget_channel_cursor(self, key: str) -> int:
        return await run_db(self.get_channel_cursor, key)

    async def aset_channel_cursor(self, key: str, message_id: int) -> None:
        await run_db(self.set_channel_cursor, key, message_id)

    async def aocr_queue_count(self) -> int:
        return await run_db(self.ocr_queue_count)

    async def acan_use_enrich(self, limit: int) -> bool:
        return await run_db(self.can_use_enrich, limit)

    async def arecord_enrich_call(self) -> None:
        await run_db(self.record_enrich_call)

    async def aget_enrich_cache(self, key: str, ttl: int) -> Optional[str]:
        return await run_db(self.get_enrich_cache, key, ttl)

    async def asave_enrich_cache(self, key: str, text: str, ttl: int) -> None:
        await run_db(self.save_enrich_cache, key, text, ttl)

    async def asave_pending(self, token: str, chat_id: int, query: str) -> None:
        await run_db(self.save_pending, token, chat_id, query)

    async def apop_pending(self, token: str, chat_id: int) -> Optional[str]:
        return await run_db(self.pop_pending, token, chat_id)
