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
from typing import Any, Dict, List, Optional, Tuple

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

    async def asave_pending(self, token: str, chat_id: int, query: str) -> None:
        await run_db(self.save_pending, token, chat_id, query)

    async def apop_pending(self, token: str, chat_id: int) -> Optional[str]:
        return await run_db(self.pop_pending, token, chat_id)
