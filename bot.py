import os
import re
import json
import time
import sqlite3
import logging
import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.constants import ParseMode, ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ==============================================================================
# الإعدادات والمتغيرات البيئية (Environment Configuration)
# ==============================================================================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("secretary_orchestrator_bot")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_AI_TOKEN = os.getenv("CLOUDFLARE_AI_TOKEN", "").strip()
CLOUDFLARE_AI_MODEL = os.getenv(
    "CLOUDFLARE_AI_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
).strip()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

# مسارات قواعد البيانات والملفات المحلية
ARCHIVE_DB_PATH = os.getenv("ARCHIVE_DB_PATH", "secretary.db").strip()
ARCHIVE_TXT_PATH = os.getenv("ARCHIVE_TXT_PATH", "archive_dump.txt").strip()
STATE_DB_PATH = os.getenv("STATE_DB_PATH", "bot_state.db").strip()

# حدود الحصص الافتراضية القابلة للتعديل عبر البيئة
CF_DAILY_NEURON_LIMIT = int(os.getenv("CF_DAILY_NEURON_LIMIT", "10000"))
GEMINI_DAILY_REQ_LIMIT = int(os.getenv("GEMINI_DAILY_REQ_LIMIT", "250"))
GEMINI_MONTHLY_REQ_LIMIT = int(os.getenv("GEMINI_MONTHLY_REQ_LIMIT", "5000"))

# التحكم في الوصول (إذا حُدد ALLOWED_CHAT_ID يُقيد البوت عليه، وإلا يُسمح للجميع)
ALLOWED_CHAT_ID_RAW = os.getenv("ALLOWED_CHAT_ID", "").strip()
ALLOWED_CHAT_IDS = {
    int(x.strip()) for x in ALLOWED_CHAT_ID_RAW.split(",") if x.strip().lstrip("-").isdigit()
}

ARCHIVE_CHANNEL_ID_RAW = os.getenv("ARCHIVE_CHANNEL_ID", "").strip()
ARCHIVE_CHANNEL_ID = (
    int(ARCHIVE_CHANNEL_ID_RAW) if ARCHIVE_CHANNEL_ID_RAW.lstrip("-").isdigit() else None
)

# كلمات بدء البحث الإجباري
FORCE_SEARCH_PREFIXES = (
    "بحث:",
    "ابحث:",
    "بحث ",
    "ابحث ",
    "بحث\n",
    "ابحث\n",
    "/web",
    "/search",
)

PENDING_TTL_SECONDS = 900  # 15 دقيقة لصلاحية زر الموافقة على البحث الخارجي


# ==============================================================================
# قاعدة بيانات الحالة وعداد الحصة وسجل المحادثة والأرشيف
# ==============================================================================
class StateManager:
    """يدير عداد الحصص، سجل المحادثة القصير، والطلبات المعلقة للأزرار التفاعلية."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS quota_usage (
                    day_key TEXT NOT NULL,
                    month_key TEXT NOT NULL,
                    cf_calls INTEGER NOT NULL DEFAULT 0,
                    cf_neurons_est INTEGER NOT NULL DEFAULT 0,
                    gemini_calls INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (day_key)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_searches (
                    token TEXT PRIMARY KEY,
                    chat_id INTEGER NOT NULL,
                    query TEXT NOT NULL,
                    archive_records_json TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    @staticmethod
    def _keys() -> Tuple[str, str]:
        now = datetime.now(timezone.utc)
        return now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")

    def _ensure_day_row(self, conn: sqlite3.Connection) -> Tuple[str, str]:
        day_key, month_key = self._keys()
        conn.execute(
            """
            INSERT OR IGNORE INTO quota_usage (day_key, month_key)
            VALUES (?, ?)
            """,
            (day_key, month_key),
        )
        return day_key, month_key

    def can_use_cloudflare(self, est_neurons: int = 200) -> bool:
        with self._connect() as conn:
            day_key, _ = self._ensure_day_row(conn)
            row = conn.execute(
                "SELECT cf_neurons_est FROM quota_usage WHERE day_key = ?",
                (day_key,),
            ).fetchone()
            used = int(row["cf_neurons_est"]) if row else 0
            return (used + est_neurons) <= CF_DAILY_NEURON_LIMIT

    def record_cloudflare_usage(self, est_neurons: int = 200) -> None:
        with self._connect() as conn:
            day_key, _ = self._ensure_day_row(conn)
            conn.execute(
                """
                UPDATE quota_usage
                SET cf_calls = cf_calls + 1,
                    cf_neurons_est = cf_neurons_est + ?
                WHERE day_key = ?
                """,
                (max(1, int(est_neurons)), day_key),
            )
            conn.commit()

    def can_use_gemini(self) -> bool:
        with self._connect() as conn:
            day_key, month_key = self._ensure_day_row(conn)
            day_row = conn.execute(
                "SELECT gemini_calls FROM quota_usage WHERE day_key = ?",
                (day_key,),
            ).fetchone()
            month_row = conn.execute(
                "SELECT COALESCE(SUM(gemini_calls), 0) AS total_m FROM quota_usage WHERE month_key = ?",
                (month_key,),
            ).fetchone()
            day_used = int(day_row["gemini_calls"]) if day_row else 0
            month_used = int(month_row["total_m"]) if month_row else 0
            return (day_used < GEMINI_DAILY_REQ_LIMIT) and (month_used < GEMINI_MONTHLY_REQ_LIMIT)

    def record_gemini_usage(self) -> None:
        with self._connect() as conn:
            day_key, _ = self._ensure_day_row(conn)
            conn.execute(
                """
                UPDATE quota_usage
                SET gemini_calls = gemini_calls + 1
                WHERE day_key = ?
                """,
                (day_key,),
            )
            conn.commit()

    def get_quota_summary(self) -> Dict[str, Any]:
        with self._connect() as conn:
            day_key, month_key = self._ensure_day_row(conn)
            day_row = conn.execute(
                "SELECT cf_calls, cf_neurons_est, gemini_calls FROM quota_usage WHERE day_key = ?",
                (day_key,),
            ).fetchone()
            month_row = conn.execute(
                """
                SELECT COALESCE(SUM(cf_calls), 0) AS cf_m_calls,
                       COALESCE(SUM(cf_neurons_est), 0) AS cf_m_neurons,
                       COALESCE(SUM(gemini_calls), 0) AS gem_m_calls
                FROM quota_usage WHERE month_key = ?
                """,
                (month_key,),
            ).fetchone()
            return {
                "day_key": day_key,
                "month_key": month_key,
                "cf_day_calls": int(day_row["cf_calls"]) if day_row else 0,
                "cf_day_neurons": int(day_row["cf_neurons_est"]) if day_row else 0,
                "cf_day_limit": CF_DAILY_NEURON_LIMIT,
                "gem_day_calls": int(day_row["gemini_calls"]) if day_row else 0,
                "gem_day_limit": GEMINI_DAILY_REQ_LIMIT,
                "gem_month_calls": int(month_row["gem_m_calls"]) if month_row else 0,
                "gem_month_limit": GEMINI_MONTHLY_REQ_LIMIT,
            }

    def add_history(self, chat_id: int, role: str, content: str) -> None:
        cleaned = (content or "").strip()
        if not cleaned:
            return
        now_ts = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO chat_history (chat_id, role, content, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (chat_id, role, cleaned[:1500], now_ts),
            )
            conn.execute(
                """
                DELETE FROM chat_history
                WHERE chat_id = ?
                  AND id NOT IN (
                      SELECT id FROM chat_history
                      WHERE chat_id = ?
                      ORDER BY id DESC
                      LIMIT 12
                  )
                """,
                (chat_id, chat_id),
            )
            conn.commit()

    def get_recent_history(self, chat_id: int, limit: int = 6) -> List[Dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT role, content FROM chat_history
                WHERE chat_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (chat_id, limit),
            ).fetchall()
        ordered = list(reversed(rows))
        return [{"role": r["role"], "content": r["content"]} for r in ordered]

    def save_pending_search(
        self, token: str, chat_id: int, query: str, archive_records: List[Dict[str, Any]]
    ) -> None:
        now_ts = int(time.time())
        cutoff = now_ts - PENDING_TTL_SECONDS
        with self._connect() as conn:
            conn.execute("DELETE FROM pending_searches WHERE created_at < ?", (cutoff,))
            conn.execute(
                """
                INSERT OR REPLACE INTO pending_searches
                    (token, chat_id, query, archive_records_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    token,
                    chat_id,
                    query,
                    json.dumps(archive_records, ensure_ascii=False),
                    now_ts,
                ),
            )
            conn.commit()

    def pop_pending_search(self, token: str, chat_id: int) -> Optional[Dict[str, Any]]:
        now_ts = int(time.time())
        cutoff = now_ts - PENDING_TTL_SECONDS
        with self._connect() as conn:
            conn.execute("DELETE FROM pending_searches WHERE created_at < ?", (cutoff,))
            row = conn.execute(
                """
                SELECT token, chat_id, query, archive_records_json, created_at
                FROM pending_searches
                WHERE token = ? AND chat_id = ?
                """,
                (token, chat_id),
            ).fetchone()
            if not row:
                return None
            conn.execute("DELETE FROM pending_searches WHERE token = ?", (token,))
            conn.commit()
            return {
                "token": row["token"],
                "chat_id": int(row["chat_id"]),
                "query": row["query"],
                "archive_records": json.loads(row["archive_records_json"]),
            }

    def discard_pending_search(self, token: str, chat_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM pending_searches WHERE token = ? AND chat_id = ?",
                (token, chat_id),
            )
            conn.commit()
            return cur.rowcount > 0


# ==============================================================================
# مستخرج أرشيف السكرتير المحلي (SQLite + ملف نصي + التقاط من القناة)
# ==============================================================================
class ArchiveReader:
    """يقرأ ويبحث في أرشيف السكرتير المجمع من قنوات تيليجرام محلياً."""

    ARABIC_STOPWORDS = {
        "في", "من", "على", "الى", "إلى", "عن", "مع", "هذا", "هذه", "ذلك",
        "تلك", "التي", "الذي", "الذين", "ما", "ماذا", "كيف", "لماذا", "متى",
        "هل", "كان", "كانت", "يكون", "أو", "او", "و", "ثم", "قد", "لقد",
        "كل", "بعض", "غير", "بين", "عند", "حتى", "إذا", "اذا", "لو", "لم",
        "لن", "لا", "نعم", "انا", "أنا", "أنت", "هو", "هي", "هم", "عن",
        "شيء", "معلومات", "تفاصيل", "عن", "لي", "لك", "به", "بها",
    }

    def __init__(self, db_path: str, txt_path: str):
        self.db_path = db_path
        self.txt_path = txt_path
        self._ensure_archive_db()

    def _ensure_archive_db(self) -> None:
        if not self.db_path:
            return
        with sqlite3.connect(self.db_path, timeout=30) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS archive_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_channel TEXT,
                    message_id INTEGER,
                    message_date TEXT,
                    content TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    def ingest_channel_message(
        self, source_channel: str, message_id: Optional[int], message_date: str, content: str
    ) -> None:
        text = (content or "").strip()
        if not text:
            return
        now_ts = int(time.time())
        with sqlite3.connect(self.db_path, timeout=30) as conn:
            conn.execute(
                """
                INSERT INTO archive_messages (source_channel, message_id, message_date, content, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (source_channel, message_id, message_date, text, now_ts),
            )
            conn.commit()

    @classmethod
    def extract_keywords(cls, query: str) -> List[str]:
        cleaned = re.sub(r"[^\w؀-ۿ\s]+", " ", query.lower())
        parts = [p.strip() for p in cleaned.split() if len(p.strip()) >= 2]
        keywords = [p for p in parts if p not in cls.ARABIC_STOPWORDS]
        return keywords[:8] if keywords else parts[:5]

    def search(self, query: str, extra_keywords: Optional[List[str]] = None, limit: int = 8) -> List[Dict[str, Any]]:
        keywords = self.extract_keywords(query)
        if extra_keywords:
            for kw in extra_keywords:
                k = kw.strip().lower()
                if len(k) >= 2 and k not in keywords:
                    keywords.append(k)
        keywords = keywords[:10]

        candidates: List[Dict[str, Any]] = []

        # 1. البحث في قاعدة بيانات SQLite للأرشيف
        if self.db_path and os.path.exists(self.db_path):
            try:
                with sqlite3.connect(self.db_path, timeout=30) as conn:
                    conn.row_factory = sqlite3.Row
                    tables = [
                        r["name"]
                        for r in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        ).fetchall()
                    ]
                    for tbl in tables:
                        if tbl == "sqlite_sequence":
                            continue
                        cols = [
                            r["name"]
                            for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()
                        ]
                        text_cols = [
                            c
                            for c in cols
                            if any(
                                hint in c.lower()
                                for hint in ("text", "content", "body", "message", "title", "note", "data")
                            )
                        ]
                        if not text_cols:
                            continue

                        source_col = next(
                            (c for c in cols if "channel" in c.lower() or "source" in c.lower()),
                            None,
                        )
                        date_col = next(
                            (c for c in cols if "date" in c.lower() or "time" in c.lower() or "created" in c.lower()),
                            None,
                        )

                        if keywords:
                            like_clauses = []
                            params: List[Any] = []
                            for kw in keywords:
                                sub_or = [f"LOWER(CAST({c} AS TEXT)) LIKE ?" for c in text_cols]
                                like_clauses.append("(" + " OR ".join(sub_or) + ")")
                                params.extend([f"%{kw}%"] * len(text_cols))
                            where_sql = " WHERE " + " OR ".join(like_clauses)
                            sql = f"SELECT * FROM {tbl}{where_sql} ORDER BY rowid DESC LIMIT 60"
                            rows = conn.execute(sql, params).fetchall()
                        else:
                            rows = conn.execute(f"SELECT * FROM {tbl} ORDER BY rowid DESC LIMIT 20").fetchall()

                        for r in rows:
                            row_dict = dict(r)
                            combined_text = " | ".join(
                                str(row_dict.get(c, "")).strip()
                                for c in text_cols
                                if row_dict.get(c) is not None and str(row_dict.get(c)).strip()
                            )
                            if not combined_text:
                                continue
                            src_val = str(row_dict.get(source_col, tbl)) if source_col else tbl
                            dt_val = str(row_dict.get(date_col, "")) if date_col else ""
                            candidates.append(
                                {
                                    "source": src_val,
                                    "date": dt_val,
                                    "text": combined_text[:900],
                                }
                            )
            except Exception as exc:
                logger.warning("Archive SQLite search warning: %s", exc)

        # 2. البحث في الملف النصي الاحتياطي للأرشيف إن وجد
        if self.txt_path and os.path.exists(self.txt_path):
            try:
                with open(self.txt_path, "r", encoding="utf-8", errors="ignore") as f:
                    raw_content = f.read()
                blocks = [b.strip() for b in re.split(r"\n\s*\n+|---+", raw_content) if b.strip()]
                if not blocks and raw_content.strip():
                    blocks = [line.strip() for line in raw_content.splitlines() if line.strip()]
                for blk in reversed(blocks[-500:]):
                    low = blk.lower()
                    if not keywords or any(kw in low for kw in keywords):
                        candidates.append(
                            {
                                "source": os.path.basename(self.txt_path),
                                "date": "",
                                "text": blk[:900],
                            }
                        )
            except Exception as exc:
                logger.warning("Archive TXT search warning: %s", exc)

        # تسجيل النقاط وحذف التكرار
        scored: List[Tuple[int, Dict[str, Any]]] = []
        seen_texts = set()
        for item in candidates:
            norm_key = item["text"][:220].strip().lower()
            if not norm_key or norm_key in seen_texts:
                continue
            seen_texts.add(norm_key)
            low_t = item["text"].lower()
            score = sum(1 for kw in keywords if kw in low_t)
            scored.append((score, item))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:limit]]


# ==============================================================================
# عميل Cloudflare Workers AI وعميل Gemini API للبحث الخارجي
# ==============================================================================
class CloudflareAIClient:
    """قائد التفكير، تقييم كفاية الأرشيف، وتنسيق الإجابة النهائية."""

    def __init__(self, account_id: str, api_token: str, model: str, state: StateManager):
        self.account_id = account_id
        self.api_token = api_token
        self.model = model
        self.state = state

    @property
    def configured(self) -> bool:
        return bool(self.account_id and self.api_token and self.model)

    @staticmethod
    def _estimate_neurons(prompt_text: str, output_text: str = "") -> int:
        total_chars = len(prompt_text) + len(output_text)
        est_tokens = max(50, total_chars // 4)
        return max(120, int(est_tokens * 0.6))

    async def call_chat(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.25,
        max_tokens: int = 1200,
    ) -> Optional[str]:
        if not self.configured:
            return None

        est_in = self._estimate_neurons(system_prompt + "
" + user_prompt, "")
        if not self.state.can_use_cloudflare(est_in):
            logger.info("Cloudflare daily neuron quota reached.")
            return None

        url = (
            f"https://api.cloudflare.com/client/v4/accounts/"
            f"{self.account_id}/ai/run/{self.model}"
        )
        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        }
        payload = {
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        try:
            async with httpx.AsyncClient(timeout=35.0) as client:
                resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code != 200:
                logger.warning("Cloudflare API status %s: %s", resp.status_code, resp.text[:300])
                return None

            data = resp.json()
            if not data.get("success", True):
                logger.warning("Cloudflare API unsuccessful payload: %s", str(data)[:300])
                return None

            result = data.get("result", {})
            reply_text = ""
            if isinstance(result, dict):
                if isinstance(result.get("response"), str):
                    reply_text = result["response"].strip()
                elif isinstance(result.get("choices"), list) and result["choices"]:
                    msg = result["choices"][0].get("message", {})
                    reply_text = (msg.get("content") or "").strip()

            if not reply_text:
                return None

            used_neurons = self._estimate_neurons(system_prompt + "
" + user_prompt, reply_text)
            self.state.record_cloudflare_usage(used_neurons)
            return reply_text
        except Exception as exc:
            logger.warning("Cloudflare call error: %s", exc)
            return None

    async def plan_and_assess_archive(
        self,
        query: str,
        history: List[Dict[str, str]],
        archive_records: List[Dict[str, Any]],
        force_external: bool,
    ) -> Dict[str, Any]:
        """يحلل الاستفهام والسياق والسجلات المستخرجة من الأرشيف ويحدد الحاجة لبحث خارجي."""
        history_txt = "
".join(
            f"- {h['role']}: {h['content'][:220]}" for h in history[-4:]
        ) or "لا يوجد سياق سابق."

        if archive_records:
            arch_txt = "
".join(
                f"[{i+1}] (مصدر: {r.get('source', 'أرشيف')} | تاريخ: {r.get('date', '-')}) {r.get('text', '')[:380]}"
                for i, r in enumerate(archive_records[:6])
            )
        else:
            arch_txt = "لا توجد سجلات مطابقة في الأرشيف."

        sys_prompt = (
            "أنت مساعد ذكي مفكر ومنسق بيانات عربي. مهمتك تحليل طلب المستخدم وسياق المحادثة "
            "والسجلات المستخرجة من أرشيف قنوات تيليجرام، ثم إرجاع JSON صالح فقط بدون أي نص خارج JSON.
"
            "الصيغة المطلوبة:
"
            "{
"
            '  "refined_query": "صياغة واضحة ومباشرة للسؤال أو البحث",
'
            '  "extra_keywords": ["كلمة1", "كلمة2"],
'
            '  "archive_sufficient": true أو false,
'
            '  "missing_info_reason": "سبب النقص أو الحاجة للبحث الخارجي إن وجد",
'
            '  "suggested_format": "نقاط أو جدول أو بيانات أو ملخص"
'
            "}
"
            "قواعد:
"
            "- لا تختلق معلومات غير موجودة في السجلات.
"
            "- إذا كانت السجلات فارغة أو غير كافية للإجابة الدقيقة عن الطلب، اجعل archive_sufficient = false."
        )
        usr_prompt = (
            f"سياق المحادثة الأخير:
{history_txt}

"
            f"طلب المستخدم الحالي:
{query}

"
            f"بحث خارجي إجباري: {'نعم' if force_external else 'لا'}

"
            f"السجلات المستخرجة من الأرشيف:
{arch_txt}"
        )

        raw = await self.call_chat(sys_prompt, usr_prompt, temperature=0.15, max_tokens=500)
        fallback = {
            "refined_query": query,
            "extra_keywords": [],
            "archive_sufficient": bool(archive_records) and not force_external,
            "missing_info_reason": (
                "لم يتم العثور على سجلات كافية في الأرشيف لتغطية الاستفهام بالكامل."
                if not archive_records
                else "قد تفيد نتائج بحث خارجية لتأكيد أو توسيع المعلومات المتوفرة."
            ),
            "suggested_format": "نقاط",
        }
        if not raw:
            return fallback

        try:
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            json_str = match.group(0) if match else raw
            parsed = json.loads(json_str)
            if isinstance(parsed, dict):
                return {
                    "refined_query": str(parsed.get("refined_query") or query).strip(),
                    "extra_keywords": [
                        str(k) for k in (parsed.get("extra_keywords") or []) if str(k).strip()
                    ][:6],
                    "archive_sufficient": bool(parsed.get("archive_sufficient", False)) and not force_external,
                    "missing_info_reason": str(
                        parsed.get("missing_info_reason") or fallback["missing_info_reason"]
                    ).strip(),
                    "suggested_format": str(parsed.get("suggested_format") or "نقاط").strip(),
                }
        except Exception as exc:
            logger.warning("Failed to parse Cloudflare plan JSON: %s", exc)

        return fallback

    async def format_final_answer(
        self,
        query: str,
        archive_records: List[Dict[str, Any]],
        external_research: Optional[Dict[str, Any]] = None,
        suggested_format: str = "نقاط",
        only_archive_mode: bool = False,
    ) -> Optional[str]:
        """ينظم الإجابة النهائية (نقاط / جدول / بيانات) مع فصل واضح بين الأرشيف والبحث الخارجي."""
        if archive_records:
            arch_block = "
".join(
                f"- [{r.get('source', 'أرشيف')}] ({r.get('date', '')}): {r.get('text', '')[:500]}"
                for r in archive_records[:8]
            )
        else:
            arch_block = "لا توجد سجلات مطابقة في الأرشيف."

        ext_block = "لم يُنفّذ بحث خارجي."
        if external_research and external_research.get("text"):
            sources = external_research.get("sources") or []
            src_lines = "
".join(
                f"  * {s.get('title', 'مصدر')}: {s.get('url', '')}" for s in sources[:6]
            )
            ext_block = (
                f"نتائج البحث الخارجي (Gemini):
{external_research['text'][:2400]}
"
                f"المصادر والروابط:
{src_lines if src_lines else 'غير مرفقة'}"
            )

        sys_prompt = (
            "أنت منسق إجابات احترافي ودقيق باللغة العربية.
"
            "مهمتك ترتيب المعلومات المتاحة للإجابة عن طلب المستخدم بأسلوب واضح ومنظم "
            "(نقاط مرتبة، أو جدول Markdown عند المقارنة/البيانات المتعددة، أو بيانات منظمة) "
            "بحسب طبيعة الاستفهام والشكل المقترح.
"
            "قواعد صارمة لمنع التحريف:
"
            "1. اعتمد حصراً على السجلات والمعلومات المقدمة لك، ولا تختلق أرقاماً أو أسماء أو وقائع غير موجودة.
"
            "2. فرّق بوضوح بين (ما ورد في أرشيف السكرتير) و(ما ورد من البحث الخارجي).
"
            "3. إذا كان only_archive_mode = true، اعتمد على الأرشيف فقط واذكر بوضوح ما لم يتوفر فيه دون اختلاق.
"
            "4. حافظ على الروابط الفعلية إن وُجدت في نتائج البحث الخارجي."
        )
        usr_prompt = (
            f"الاستفهام:
{query}

"
            f"الشكل المناسب المقترح: {suggested_format}
"
            f"الاعتماد على الأرشيف فقط: {'نعم' if only_archive_mode else 'لا'}

"
            f"بيانات الأرشيف:
{arch_block}

"
            f"بيانات البحث الخارجي:
{ext_block}"
        )

        return await self.call_chat(sys_prompt, usr_prompt, temperature=0.2, max_tokens=1400)


class GeminiResearchClient:
    """ينفذ البحث الخارجي عبر Gemini API (مع Google Search Grounding عند توفره)."""

    def __init__(self, api_key: str, model: str, state: StateManager):
        self.api_key = api_key
        self.model = model
        self.state = state

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.model)

    async def search_external(self, query: str) -> Dict[str, Any]:
        if not self.configured:
            return {
                "ok": False,
                "error": "مفتاح GEMINI_API_KEY غير مضبوط في متغيرات البيئة.",
                "text": "",
                "sources": [],
            }

        if not self.state.can_use_gemini():
            return {
                "ok": False,
                "error": "تم بلوغ حد الحصة المحدد لـ Gemini في عدّاد البوت.",
                "text": "",
                "sources": [],
            }

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )
        prompt_text = (
            "ابحث بدقة وأجب عن الاستفهام التالي مع ذكر الحقائق والروابط والمصادر الواضحة "
            "وتجنب التخمين غير المدعوم:
"
            f"{query}"
        )

        # المحاولة الأولى مع تفعيل Google Search Grounding
        payload_with_grounding = {
            "contents": [{"parts": [{"text": prompt_text}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.2},
        }

        try:
            async with httpx.AsyncClient(timeout=40.0) as client:
                resp = await client.post(url, json=payload_with_grounding)
                # إذا رفضت الطبقة المجانية أداة google_search، نجرب بدونها كمسار احتياطي داخل Gemini
                if resp.status_code in (400, 403) and "google_search" in resp.text.lower():
                    payload_plain = {
                        "contents": [{"parts": [{"text": prompt_text}]}],
                        "generationConfig": {"temperature": 0.2},
                    }
                    resp = await client.post(url, json=payload_plain)

            if resp.status_code != 200:
                logger.warning("Gemini API status %s: %s", resp.status_code, resp.text[:300])
                return {
                    "ok": False,
                    "error": f"تعذر إتمام البحث الخارجي عبر Gemini (رمز الحالة: {resp.status_code}).",
                    "text": "",
                    "sources": [],
                }

            self.state.record_gemini_usage()
            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                return {
                    "ok": False,
                    "error": "لم يُرجع Gemini نتائج صالحة لهذا الاستفهام.",
                    "text": "",
                    "sources": [],
                }

            cand = candidates[0]
            parts = (cand.get("content") or {}).get("parts") or []
            text_out = "
".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")).strip()

            sources: List[Dict[str, str]] = []
            grounding_meta = cand.get("groundingMetadata") or {}
            for chunk in grounding_meta.get("groundingChunks") or []:
                web_info = (chunk or {}).get("web") or {}
                uri = (web_info.get("uri") or "").strip()
                title = (web_info.get("title") or "مصدر ويب").strip()
                if uri and all(s["url"] != uri for s in sources):
                    sources.append({"title": title, "url": uri})

            return {
                "ok": bool(text_out),
                "error": "" if text_out else "النص المُرجع من Gemini فارغ.",
                "text": text_out,
                "sources": sources,
            }
        except Exception as exc:
            logger.warning("Gemini search exception: %s", exc)
            return {
                "ok": False,
                "error": f"حدث خطأ أثناء الاتصال بـ Gemini: {exc}",
                "text": "",
                "sources": [],
            }


# ==============================================================================
# منسق الردود المجانية المحلية (Fallback) وتقسيم رسائل تيليجرام
# ==============================================================================
def format_free_local_report(query: str, archive_records: List[Dict[str, Any]], note: str = "") -> str:
    lines: List[str] = []
    if note:
        lines.append(f"⚠️ _{note}_
")
    lines.append(f"📁 **النتائج المتوفرة من أرشيف السكرتير لطلب:** `{query}`
")

    if not archive_records:
        lines.append("لم يتم العثور على سجلات مطابقة في الأرشيف المحلي.")
        return "
".join(lines)

    for idx, rec in enumerate(archive_records[:6], start=1):
        src = rec.get("source", "أرشيف")
        dt = rec.get("date", "")
        meta = f" — {src}" + (f" ({dt})" if dt else "")
        txt = (rec.get("text") or "").strip()
        if len(txt) > 420:
            txt = txt[:420].rstrip() + "..."
        lines.append(f"**{idx}.**{meta}
{txt}
")

    return "
".join(lines).strip()


def split_telegram_message(text: str, limit: int = 3900) -> List[str]:
    clean = (text or "").strip()
    if not clean:
        return ["لا توجد نتيجة لعرضها."]
    if len(clean) <= limit:
        return [clean]

    chunks: List[str] = []
    current = ""
    for para in clean.split("

"):
        candidate = (current + "

" + para) if current else para
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                chunks.append(current)
                current = ""
            if len(para) <= limit:
                current = para
            else:
                for i in range(0, len(para), limit):
                    chunks.append(para[i : i + limit])
    if current:
        chunks.append(current)
    return chunks


def parse_force_search_query(raw_text: str) -> Tuple[bool, str]:
    text = (raw_text or "").strip()
    low = text.lower()
    for prefix in FORCE_SEARCH_PREFIXES:
        p_low = prefix.lower()
        if low == p_low.strip():
            return True, ""
        if low.startswith(p_low):
            cleaned = text[len(prefix) :].lstrip(":：- 	
")
            return True, cleaned.strip()
    return False, text


# ==============================================================================
# معالجات أوامر وأحداث بوت تيليجرام
# ==============================================================================
class BotHandlers:
    def __init__(
        self,
        state: StateManager,
        archive: ArchiveReader,
        cf_client: CloudflareAIClient,
        gemini_client: GeminiResearchClient,
    ):
        self.state = state
        self.archive = archive
        self.cf = cf_client
        self.gemini = gemini_client

    @staticmethod
    def _is_authorized(update: Update) -> bool:
        if not ALLOWED_CHAT_IDS:
            return True
        chat = update.effective_chat
        return bool(chat and chat.id in ALLOWED_CHAT_IDS)

    async def send_long_reply(
        self, update: Update, text: str, reply_markup: Optional[InlineKeyboardMarkup] = None
    ) -> None:
        target_msg = update.effective_message
        if not target_msg:
            return
        parts = split_telegram_message(text)
        for idx, part in enumerate(parts):
            markup = reply_markup if idx == len(parts) - 1 else None
            try:
                await target_msg.reply_text(
                    part,
                    parse_mode=ParseMode.MARKDOWN,
                    reply_markup=markup,
                    disable_web_page_preview=True,
                )
            except Exception:
                # في حال وجود رمز Markdown غير متوازن، نرسل كنص عادي لضمان وصول الرد
                await target_msg.reply_text(
                    part,
                    reply_markup=markup,
                    disable_web_page_preview=True,
                )

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        q = self.state.get_quota_summary()
        msg = (
            "🤖 **أهلاً بك في مساعد أرشيف السكرتير الذكي**

"
            "• **الاستفهام العادي:** يقرأ السياق ويستخرج من أرشيف القنوات المجمّعة عبر **Cloudflare Workers AI** وينسق الإجابة (نقاط / جدول / بيانات). إذا وجد نقصاً يعرض المتوفر ويخيرك بين البحث الخارجي أو الاكتفاء بالأرشيف.
"
            "• **البحث الإجباري:** ابدأ رسالتك بكلمة `بحث:` أو `ابحث:` أو `/web` لتنفيذ بحث خارجي فوري عبر **Gemini** ثم تنسيقه عبر **Cloudflare**.

"
            "📊 **حالة الحصة اليومية (`{day}`):**
"
            "• Cloudflare Neurons: `{cf_n}` / `{cf_lim}`
"
            "• Gemini اليوم: `{gem_d}` / `{gem_d_lim}` (الشهر `{m}`: `{gem_m}` / `{gem_m_lim}`)

"
            "الأوامر المتاحة: `/status` ، `/web <سؤال>`"
        ).format(
            day=q["day_key"],
            cf_n=q["cf_day_neurons"],
            cf_lim=q["cf_day_limit"],
            gem_d=q["gem_day_calls"],
            gem_d_lim=q["gem_day_limit"],
            m=q["month_key"],
            gem_m=q["gem_month_calls"],
            gem_m_lim=q["gem_month_limit"],
        )
        await self.send_long_reply(update, msg)

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        q = self.state.get_quota_summary()
        msg = (
            "📈 **تقرير الحصة والاستخدام**

"
            f"• **التاريخ (UTC):** `{q['day_key']}` | **الشهر:** `{q['month_key']}`
"
            f"• **Cloudflare Workers AI:** `{q['cf_day_calls']}` طلب — تقدير `{q['cf_day_neurons']}` / `{q['cf_day_limit']}` Neuron اليوم
"
            f"• **Gemini API اليوم:** `{q['gem_day_calls']}` / `{q['gem_day_limit']}` طلب
"
            f"• **Gemini API الشهري:** `{q['gem_month_calls']}` / `{q['gem_month_limit']}` طلب
"
            f"• **حالة المفاتيح:** Cloudflare `{'مفعّل' if self.cf.configured else 'غير مضبوط'}` | "
            f"Gemini `{'مفعّل' if self.gemini.configured else 'غير مضبوط'}`"
        )
        await self.send_long_reply(update, msg)

    async def cmd_web(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        query = " ".join(context.args).strip()
        if not query:
            await self.send_long_reply(update, "يرجى كتابة الاستفهام بعد الأمر، مثال:
`/web آخر تطورات أسعار الذهب`")
            return
        await self._process_query(update, query, force_external=True)

    async def handle_channel_post(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """يلتقط منشورات قناة الأرشيف تلقائياً إذا حُدد ARCHIVE_CHANNEL_ID."""
        post = update.channel_post or update.edited_channel_post
        if not post or not post.chat:
            return
        if ARCHIVE_CHANNEL_ID is not None and post.chat.id != ARCHIVE_CHANNEL_ID:
            return
        content = (post.text or post.caption or "").strip()
        if not content:
            return
        src_name = post.chat.title or str(post.chat.id)
        dt_str = post.date.strftime("%Y-%m-%d %H:%M") if post.date else ""
        self.archive.ingest_channel_message(src_name, post.message_id, dt_str, content)

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        msg = update.effective_message
        if not msg or not msg.text:
            return
        raw_text = msg.text.strip()
        if not raw_text:
            return

        force_external, clean_query = parse_force_search_query(raw_text)
        if not clean_query:
            await self.send_long_reply(update, "اكتب سؤالك أو موضوع البحث بعد كلمة `بحث:` أو `ابحث:`.")
            return

        await self._process_query(update, clean_query, force_external=force_external)

    async def _run_external_and_format(
        self,
        chat_id: int,
        query: str,
        archive_records: List[Dict[str, Any]],
        suggested_format: str = "نقاط",
    ) -> Tuple[str, bool]:
        """ينفذ البحث الخارجي عبر Gemini ثم ينسقه عبر Cloudflare Workers AI."""
        ext_res = await self.gemini.search_external(query)
        if not ext_res.get("ok"):
            err_msg = ext_res.get("error") or "تعذر إتمام البحث الخارجي."
            fallback_txt = format_free_local_report(
                query,
                archive_records,
                note=f"{err_msg} — تم عرض المتوفر من الأرشيف.",
            )
            return fallback_txt, False

        formatted = await self.cf.format_final_answer(
            query=query,
            archive_records=archive_records,
            external_research=ext_res,
            suggested_format=suggested_format,
            only_archive_mode=False,
        )
        if formatted:
            return formatted, True

        # احتياط إذا لم يستجب Cloudflare للتنسيق النهائي: نعرض نتيجة Gemini والروابط والأرشيف بوضوح
        sources = ext_res.get("sources") or []
        src_txt = "
".join(f"• [{s.get('title', 'مصدر')}]({s.get('url', '')})" for s in sources[:6])
        local_part = format_free_local_report(query, archive_records)
        combined = (
            f"🌐 **خلاصة البحث الخارجي (Gemini):**
{ext_res['text']}

"
            + (f"🔗 **المصادر:**
{src_txt}

" if src_txt else "")
            + "---
"
            + local_part
        )
        return combined, True

    async def _process_query(
        self, update: Update, query: str, force_external: bool
    ) -> None:
        chat_id = update.effective_chat.id if update.effective_chat else 0
        if update.effective_chat:
            try:
                await update.effective_chat.send_action(ChatAction.TYPING)
            except Exception:
                pass

        history = self.state.get_recent_history(chat_id, limit=6)
        initial_records = self.archive.search(query, limit=8)

        # الخطوة 1: تحليل السياق والكفاية عبر Cloudflare Workers AI
        plan = await self.cf.plan_and_assess_archive(
            query=query,
            history=history,
            archive_records=initial_records,
            force_external=force_external,
        )
        refined_query = plan.get("refined_query") or query
        extra_kw = plan.get("extra_keywords") or []
        suggested_format = plan.get("suggested_format") or "نقاط"

        # إعادة الجلب بكلمات مفتاحية إضافية إن اقترحها التخطيط
        records = self.archive.search(refined_query, extra_keywords=extra_kw, limit=8) or initial_records

        # الخطوة 2أ: بحث خارجي إجباري
        if force_external:
            final_text, _ = await self._run_external_and_format(
                chat_id=chat_id,
                query=refined_query,
                archive_records=records,
                suggested_format=suggested_format,
            )
            self.state.add_history(chat_id, "user", f"بحث: {query}")
            self.state.add_history(chat_id, "assistant", final_text)
            await self.send_long_reply(update, final_text)
            return

        # الخطوة 2ب: استفهام بدون كلمة بحث -> فحص كفاية الأرشيف
        archive_sufficient = bool(plan.get("archive_sufficient", False))

        if archive_sufficient and records:
            formatted = await self.cf.format_final_answer(
                query=refined_query,
                archive_records=records,
                external_research=None,
                suggested_format=suggested_format,
                only_archive_mode=True,
            )
            final_text = formatted or format_free_local_report(refined_query, records)
            self.state.add_history(chat_id, "user", query)
            self.state.add_history(chat_id, "assistant", final_text)
            await self.send_long_reply(update, final_text)
            return

        # الأرشيف غير كافٍ أو ناقص -> نعرض المتوفر من الأرشيف ونقترح البحث الخارجي عبر أزرار
        archive_only_formatted = await self.cf.format_final_answer(
            query=refined_query,
            archive_records=records,
            external_research=None,
            suggested_format=suggested_format,
            only_archive_mode=True,
        )
        available_view = archive_only_formatted or format_free_local_report(refined_query, records)
        reason = plan.get("missing_info_reason") or "المعلومات المتوفرة في الأرشيف غير كافية للإجابة الكاملة."

        token = f"{chat_id}_{int(time.time())}_{abs(hash(refined_query)) % 100000}"
        self.state.save_pending_search(token, chat_id, refined_query, records)

        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✅ نعم، ابحث خارجياً", callback_data=f"ext_yes:{token}"),
                    InlineKeyboardButton("❌ لا، اكتفِ بالمتوفر", callback_data=f"ext_no:{token}"),
                ]
            ]
        )

        prompt_msg = (
            f"{available_view}

"
            f"💡 **تقدير المساعد:** {reason}
"
            "هل تريد تنفيذ بحث خارجي عبر **Gemini** ثم تنسيقه عبر **Cloudflare**؟"
        )
        self.state.add_history(chat_id, "user", query)
        self.state.add_history(chat_id, "assistant", available_view)
        await self.send_long_reply(update, prompt_msg, reply_markup=keyboard)

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        cq = update.callback_query
        if not cq or not cq.data:
            return
        await cq.answer()

        chat_id = cq.message.chat.id if (cq.message and cq.message.chat) else 0
        data = cq.data.strip()

        if data.startswith("ext_no:"):
            token = data.split(":", 1)[1]
            self.state.discard_pending_search(token, chat_id)
            try:
                await cq.edit_message_reply_markup(reply_markup=None)
            except Exception:
                pass
            await cq.message.reply_text("تم الاكتفاء بما هو متوفر في الأرشيف دون بحث خارجي.")
            return

        if data.startswith("ext_yes:"):
            token = data.split(":", 1)[1]
            pending = self.state.pop_pending_search(token, chat_id)
            try:
                await cq.edit_message_reply_markup(reply_markup=None)
            except Exception:
                pass

            if not pending:
                await cq.message.reply_text(
                    "انتهت صلاحية هذا الطلب أو تم تنفيذه مسبقاً. أرسل سؤالك مجدداً أو ابدأه بكلمة `بحث:`."
                )
                return

            try:
                await cq.message.chat.send_action(ChatAction.TYPING)
            except Exception:
                pass

            final_text, _ = await self._run_external_and_format(
                chat_id=chat_id,
                query=pending["query"],
                archive_records=pending["archive_records"],
                suggested_format="نقاط",
            )
            self.state.add_history(chat_id, "assistant", final_text)
            for part in split_telegram_message(final_text):
                try:
                    await cq.message.reply_text(
                        part, parse_mode=ParseMode.MARKDOWN, disable_web_page_preview=True
                    )
                except Exception:
                    await cq.message.reply_text(part, disable_web_page_preview=True)


# ==============================================================================
# تشغيل البوت (Long Polling أو Webhook حسب توفر WEBHOOK_URL)
# ==============================================================================
def build_application() -> Application:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN غير مضبوط في متغيرات البيئة.")

    state = StateManager(STATE_DB_PATH)
    archive = ArchiveReader(ARCHIVE_DB_PATH, ARCHIVE_TXT_PATH)
    cf_client = CloudflareAIClient(
        account_id=CLOUDFLARE_ACCOUNT_ID,
        api_token=CLOUDFLARE_AI_TOKEN,
        model=CLOUDFLARE_AI_MODEL,
        state=state,
    )
    gemini_client = GeminiResearchClient(
        api_key=GEMINI_API_KEY,
        model=GEMINI_MODEL,
        state=state,
    )
    handlers = BotHandlers(state, archive, cf_client, gemini_client)

    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", handlers.cmd_start))
    app.add_handler(CommandHandler("status", handlers.cmd_status))
    app.add_handler(CommandHandler("web", handlers.cmd_web))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST | filters.UpdateType.EDITED_CHANNEL_POST, handlers.handle_channel_post))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handlers.handle_message))
    app.add_handler(CallbackQueryHandler(handlers.handle_callback))
    return app


def main() -> None:
    app = build_application()
    webhook_url = os.getenv("WEBHOOK_URL", "").strip()
    port = int(os.getenv("PORT", "10000"))

    if webhook_url:
        logger.info("Starting bot in webhook mode on port %s", port)
        app.run_webhook(
            listen="0.0.0.0",
            port=port,
            url_path=TELEGRAM_BOT_TOKEN,
            webhook_url=f"{webhook_url.rstrip('/')}/{TELEGRAM_BOT_TOKEN}",
            drop_pending_updates=True,
        )
    else:
        logger.info("Starting bot in polling mode")
        app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
