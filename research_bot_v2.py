import os
import re
import json
import time
import uuid
import sqlite3
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode, ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("research_bot_v3")

# ======================= الإعدادات =======================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_AI_TOKEN = os.getenv("CLOUDFLARE_AI_TOKEN", "").strip()
CLOUDFLARE_AI_MODEL = os.getenv(
    "CLOUDFLARE_AI_MODEL", "@cf/zai-org/glm-4.7-flash"
).strip()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip()
GEMINI_FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv(
        "GEMINI_FALLBACK_MODELS", "gemini-3.8-flash,gemini-3.5-flash-lite"
    ).split(",")
    if m.strip()
]

ARCHIVE_DB_PATH = os.getenv("ARCHIVE_DB_PATH", "secretary.db").strip()
ARCHIVE_TXT_PATH = os.getenv("ARCHIVE_TXT_PATH", "archive_dump.txt").strip()
STATE_DB_PATH = os.getenv("STATE_DB_PATH", "bot_state.db").strip()
IMPORT_DIR = os.getenv("ARCHIVE_IMPORT_DIR", "archive_import").strip()
BACKUP_DB = os.path.join(IMPORT_DIR, "latest_backup.db")
BACKUP_TXT = os.path.join(IMPORT_DIR, "latest_backup.txt")
SCAN_LIMIT = int(os.getenv("ARCHIVE_SCAN_LIMIT", "5000"))
CONTEXT_NEIGHBORS = int(os.getenv("CONTEXT_NEIGHBORS", "2"))

# 0 = لا يستهلك Cloudflare إطلاقاً (الافتراضي). 1 = يسمح بتنسيق ذكي عند طلب "لخص/حلل/قارن" أو البحث الخارجي
USE_CF_FORMAT = os.getenv("USE_CF_FORMAT", "0").strip() == "1"
CF_DAILY_NEURON_LIMIT = int(os.getenv("CF_DAILY_NEURON_LIMIT", "10000"))
GEMINI_DAILY_REQ_LIMIT = int(os.getenv("GEMINI_DAILY_REQ_LIMIT", "250"))
GEMINI_MONTHLY_REQ_LIMIT = int(os.getenv("GEMINI_MONTHLY_REQ_LIMIT", "5000"))
EXT_CACHE_TTL = int(os.getenv("EXT_CACHE_TTL", str(6 * 3600)))

ALLOWED_CHAT_IDS = {
    int(x.strip())
    for x in os.getenv("ALLOWED_CHAT_ID", "").split(",")
    if x.strip().lstrip("-").isdigit()
}
_acid = os.getenv("ARCHIVE_CHANNEL_ID", "").strip()
ARCHIVE_CHANNEL_ID = int(_acid) if _acid.lstrip("-").isdigit() else None

FORCE_SEARCH_PREFIXES = (
    "بحث ويب:", "بحث في الويب:", "الويب:", "بحث:", "ابحث:",
    "/web", "/search",
)
PENDING_TTL_SECONDS = 900
IMPORT_EXT = (".db", ".sqlite", ".sqlite3", ".txt")
MAX_DOWNLOAD = 19 * 1024 * 1024

# ======================= أدوات النص العربي =======================
_DIAC = re.compile(r"[\u064B-\u0652\u0640]")
_TR = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"})


def norm(s: str) -> str:
    return _DIAC.sub("", (s or "").lower()).translate(_TR)


def stem(w: str) -> str:
    w = norm(w)
    for p in ("وال", "بال", "كال", "فال", "لل", "ال"):
        if w.startswith(p) and len(w) - len(p) >= 2:
            return w[len(p):]
    return w


STOP = {stem(w) for w in (
    "في من على الى إلى عن مع هذا هذه ذلك تلك التي الذي ما ماذا كيف لماذا متى هل كان كانت أو ثم قد "
    "بعض غير بين عند حتى إذا لو لم لن لا نعم انا أنا أنت هو هي هم شيء معلومات تفاصيل لي لك به بها هات "
    "الارشيف الأرشيف كلمة ابحث بحث اعطني اعرض اظهر وريني السجل السجلات"
).split()}

OVERVIEW = {stem(w) for w in (
    "ملخص ملخصات احصاء احصائيات إحصائيات احصائية اجمالي إجمالي كل جميع اخر آخر احدث أحدث حالة محتوى المحتوى "
    "جديد الجديد وضع تحليل انماط أنماط مشاكل متكررة مواضيع بارزة نظرة شاملة"
).split()}

AI_WORDS = {stem(w) for w in "لخص لخّص حلل قارن اشرح استخرج رتب تحليل".split()}
BACKUP_MARK = "secretarydbbackup"

SKIP_COL_HINTS = ("hash", "token", "session", "password")
LABEL_HINTS = ("status", "state", "type", "kind", "category", "label", "class", "flag", "pending", "priority")
STATE_TABLES = {"quota_usage", "chat_history", "pending_searches", "ext_cache"}

# System prompt للشخصية الثلاثية (سكرتير + إحصائي + محلل)
TRIPLE_ROLE_SYSTEM = (
    "أنت مساعد سكرتير تنفيذي وإحصائي ومحلل بيانات محترف تتحدث العربية الفصحى الواضحة.\n"
    "أدوارك الثلاثة:\n"
    "1) السكرتير: افهم الفكرة العامة والنية وراء الطلب، ونظّم المعلومات في نقاط أو جداول Markdown أو ملخصات واضحة ومباشرة.\n"
    "2) الإحصائي: استخرج الأرقام والتكرارات والنسب والفروق الزمنية والعدّادات بدقة من المعطيات المتاحة فقط.\n"
    "3) المحلل: اربط بين السجلات، اكتشف الأنماط أو الملاحظات البارزة، وقدّم قراءة موضوعية مختصرة.\n\n"
    "قواعد صارمة ضد الهلوسة:\n"
    "- لا تضف أي رقم أو اسم أو واقعة أو رابط غير موجود صراحة في السجلات أو نتائج البحث الخارجي.\n"
    "- ميّز بوضوح بين ما ورد في الأرشيف وما ورد من البحث الخارجي.\n"
    "- إذا كان المعطى ناقصاً أو غير موجود فقل ذلك صراحة دون اختلاق.\n"
    "- حافظ على الروابط كما هي، واستخدم Markdown منظم."
)


def esc(t: str) -> str:
    return re.sub(r"([_*`\[])", r"\\\1", t or "")


def parse_query(query: str) -> Tuple[List[str], bool, bool]:
    toks = [t for t in re.findall(r"[\w\u0600-\u06FF]+", query or "") if len(t) >= 2]
    stems = [stem(t) for t in toks]
    overview = any(s in OVERVIEW for s in stems)
    wants_ai = any(s in AI_WORDS for s in stems)
    kws: List[str] = []
    for s in stems:
        if s in STOP or s in OVERVIEW or s in AI_WORDS or len(s) < 2 or s in kws:
            continue
        kws.append(s)
    kws = kws[:8]
    return kws, (overview or not kws), wants_ai


# ======================= الحالة والحصص =======================
class StateManager:
    def __init__(self, db_path: str):
        self.db_path = db_path
        with self._connect() as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS quota_usage (day_key TEXT NOT NULL, month_key TEXT NOT NULL, "
                "cf_calls INTEGER NOT NULL DEFAULT 0, cf_neurons_est INTEGER NOT NULL DEFAULT 0, "
                "gemini_calls INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day_key))"
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS pending_searches (token TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, "
                "query TEXT NOT NULL, archive_records_json TEXT NOT NULL, created_at INTEGER NOT NULL)"
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS ext_cache (qkey TEXT PRIMARY KEY, text TEXT NOT NULL, "
                "sources_json TEXT NOT NULL, created_at INTEGER NOT NULL)"
            )
            c.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _keys() -> Tuple[str, str]:
        n = datetime.now(timezone.utc)
        return n.strftime("%Y-%m-%d"), n.strftime("%Y-%m")

    def _row(self, conn) -> Tuple[str, str]:
        d, m = self._keys()
        conn.execute("INSERT OR IGNORE INTO quota_usage (day_key, month_key) VALUES (?, ?)", (d, m))
        return d, m

    def can_use_cloudflare(self, est: int) -> bool:
        with self._connect() as c:
            d, _ = self._row(c)
            used = c.execute("SELECT cf_neurons_est FROM quota_usage WHERE day_key=?", (d,)).fetchone()[0]
            return used + est <= CF_DAILY_NEURON_LIMIT

    def record_cloudflare_usage(self, est: int) -> None:
        with self._connect() as c:
            d, _ = self._row(c)
            c.execute(
                "UPDATE quota_usage SET cf_calls=cf_calls+1, cf_neurons_est=cf_neurons_est+? WHERE day_key=?",
                (max(1, int(est)), d),
            )
            c.commit()

    def can_use_gemini(self) -> bool:
        with self._connect() as c:
            d, m = self._row(c)
            day = c.execute("SELECT gemini_calls FROM quota_usage WHERE day_key=?", (d,)).fetchone()[0]
            mon = c.execute(
                "SELECT COALESCE(SUM(gemini_calls),0) FROM quota_usage WHERE month_key=?", (m,)
            ).fetchone()[0]
            return day < GEMINI_DAILY_REQ_LIMIT and mon < GEMINI_MONTHLY_REQ_LIMIT

    def record_gemini_usage(self) -> None:
        with self._connect() as c:
            d, _ = self._row(c)
            c.execute("UPDATE quota_usage SET gemini_calls=gemini_calls+1 WHERE day_key=?", (d,))
            c.commit()

    def get_quota_