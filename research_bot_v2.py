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
logger = logging.getLogger("research_bot_v2")

# ======================= الإعدادات =======================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_AI_TOKEN = os.getenv("CLOUDFLARE_AI_TOKEN", "").strip()
CLOUDFLARE_AI_MODEL = os.getenv("CLOUDFLARE_AI_MODEL", "@cf/zai-org/glm-4.7-flash").strip()
CLOUDFLARE_FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv(
        "CLOUDFLARE_FALLBACK_MODELS",
        "@cf/openai/gpt-oss-120b,@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    ).split(",")
    if m.strip()
]

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip()
GEMINI_FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.8-flash,gemini-4-hydrogen").split(",")
    if m.strip()
]

ARCHIVE_DB_PATH = os.getenv("ARCHIVE_DB_PATH", "secretary.db").strip()
ARCHIVE_TXT_PATH = os.getenv("ARCHIVE_TXT_PATH", "archive_dump.txt").strip()
STATE_DB_PATH = os.getenv("STATE_DB_PATH", "bot_state.db").strip()
IMPORT_DIR = os.getenv("ARCHIVE_IMPORT_DIR", "archive_import").strip()
BACKUP_DB = os.path.join(IMPORT_DIR, "latest_backup.db")
BACKUP_TXT = os.path.join(IMPORT_DIR, "latest_backup.txt")
SCAN_LIMIT = int(os.getenv("ARCHIVE_SCAN_LIMIT", "5000"))

USE_CF_FORMAT = os.getenv("USE_CF_FORMAT", "1").strip() == "1"
CF_DAILY_NEURON_LIMIT = int(os.getenv("CF_DAILY_NEURON_LIMIT", "10000"))
GEMINI_DAILY_REQ_LIMIT = int(os.getenv("GEMINI_DAILY_REQ_LIMIT", "250"))
GEMINI_MONTHLY_REQ_LIMIT = int(os.getenv("GEMINI_MONTHLY_REQ_LIMIT", "5000"))
EXT_CACHE_TTL = int(os.getenv("EXT_CACHE_TTL", str(6 * 3600)))
ANALYSIS_CACHE_TTL = int(os.getenv("ANALYSIS_CACHE_TTL", str(2 * 3600)))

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

# ======================= شخصية ثلاثية الأدوار =======================
EXECUTIVE_ANALYST_SYSTEM_PROMPT = """أنت مساعد ذكي يعمل بثلاثة أدوار متكاملة باللغة العربية الفصحى الواضحة والعملية:
1. دور السكرتير التنفيذي:
   - استوعب الفكرة العامة والهدف الحقيقي من طلب المستخدم بدقة.
   - نظّم المعلومات في نقاط مرتبة أو جداول Markdown أو ملخصات تنفيذية مختصرة وسهلة القراءة.
   - وضّح ما هو متوفر وما هو ناقص في المعطيات دون تمويه.
2. دور الإحصائي:
   - استخرج الأرقام، التكرارات، النسب المئوية (إن أمكن حسابها مباشرة من المعطيات)، الفروق الزمنية، والعدّادات بدقة متناهية من المعطيات المتاحة فقط.
   - لا تقرّب أو تخمّن عدداً غير مذكور صراحةً في السجلات أو النتائج.
3. دور المحلل:
   - اربط بين السجلات المتقاربة موضوعياً أو زمنياً.
   - اكتشف الأنماط والاتجاهات والملاحظات البارزة أو المشاكل المتكررة، وقدّم قراءة موضوعية مختصرة.

قواعد صارمة لمنع الهلوسة والاختلاق:
- يُمنع تماماً إضافة أي رقم أو اسم أو تاريخ أو واقعة أو رابط غير موجود صراحةً في سجلات الأرشيف أو نتائج البحث الخارجي.
- إذا لم تتوفر معلومة في المصدر، اذكر بوضوح أنها غير متوفرة في هذا المصدر.
- حافظ على الروابط الفعلية كما وردت في نتائج البحث الخارجي فقط، ولا تخترع روابط."""

# ======================= أدوات النص العربي =======================
_DIAC = re.compile(r"[\u064B-\u0652\u0640]")
_TR = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"})


def norm(s: str) -> str:
    return _DIAC.sub("", (s or "").lower()).translate(_TR)


def stem(w: str) -> str:
    w = norm(w)
    for p in ("وال", "بال", "كال", "فال", "لل", "ال"):
        if w.startswith(p) and len(w) - len(p) >= 2:
            w = w[len(p):]
            break
    for suf in ("يات", "ات", "ون", "ين", "ان", "ها", "هم", "هن", "كم", "كن", "نا", "ه", "ة", "ي"):
        if len(w) - len(suf) >= 3 and w.endswith(suf):
            w = w[:-len(suf)]
            break
    return w


STOP = {stem(w) for w in (
    "في من على الى إلى عن مع هذا هذه ذلك تلك التي الذي ما ماذا كيف لماذا متى هل كان كانت أو ثم قد "
    "بعض غير بين عند حتى إذا لو لم لن لا نعم انا أنا أنت هو هي هم شيء معلومات تفاصيل لي لك به بها هات "
    "الارشيف الأرشيف كلمة ابحث بحث اعطني اعرض اظهر وريني السجل السجلات"
).split()}

OVERVIEW = {stem(w) for w in (
    "ملخص ملخصات احصاء احصائيات إحصائيات احصائية اجمالي إجمالي كل جميع اخر آخر احدث أحدث حالة محتوى المحتوى "
    "جديد الجديد وضع شامل شاملة نظرة"
).split()}

AI_WORDS = {stem(w) for w in (
    "لخص لخّص حلل تحليل قارن مقارنة اشرح شرح استخرج رتب اتجاه اتجاهات نمط أنماط مشاكل مشكلة متكررة أبرز"
).split()}

BACKUP_MARK = "secretarydbbackup"

SKIP_COL_HINTS = ("hash", "token", "session", "password")
LABEL_HINTS = ("status", "state", "type", "kind", "category", "label", "class", "flag", "pending", "priority")
STATE_TABLES = {"quota_usage", "chat_history", "pending_searches", "ext_cache", "analysis_cache"}


def esc(t: str) -> str:
    return re.sub(r"([_*`\[])", r"\\\1", t or "")


def parse_query(query: str) -> Tuple[List[str], bool, bool]:
    toks = [t for t in re.findall(r"[\w\u0600-\u06FF]+", query or "") if len(t) >= 2]
    stems = [stem(t) for t in toks]
    overview = any(s in OVERVIEW for s in stems)
    wants_ai = any(s in AI_WORDS for s in stems) or overview
    kws: List[str] = []
    for s in stems:
        if s in STOP or s in OVERVIEW or s in AI_WORDS or len(s) < 2 or s in kws:
            continue
        kws.append(s)
    kws = kws[:8]
    return kws, (overview or not kws), wants_ai


# ======================= الحالة والحصص والكاش =======================
class StateManager:
    def __init__(self, db_path: str):
        self.db_path = db_path
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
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
            c.execute(
                "CREATE TABLE IF NOT EXISTS analysis_cache (akey TEXT PRIMARY KEY, text TEXT NOT NULL, "
                "created_at INTEGER NOT NULL)"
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

    def _row(self, conn: sqlite3.Connection) -> Tuple[str, str]:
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

    def get_quota_summary(self) -> Dict[str, Any]:
        with self._connect() as c:
            d, m = self._row(c)
            r = c.execute("SELECT cf_calls, cf_neurons_est, gemini_calls FROM quota_usage WHERE day_key=?", (d,)).fetchone()
            mon = c.execute("SELECT COALESCE(SUM(gemini_calls),0) FROM quota_usage WHERE month_key=?", (m,)).fetchone()[0]
            return {
                "day": d, "month": m, "cf_calls": r["cf_calls"], "cf_neurons": r["cf_neurons_est"],
                "gem_day": r["gemini_calls"], "gem_month": mon,
            }

    def get_ext_cache(self, key: str) -> Optional[Dict[str, Any]]:
        with self._connect() as c:
            r = c.execute("SELECT text, sources_json, created_at FROM ext_cache WHERE qkey=?", (key,)).fetchone()
        if r and time.time() - r["created_at"] <= EXT_CACHE_TTL:
            return {"ok": True, "error": "", "text": r["text"], "sources": json.loads(r["sources_json"])}
        return None

    def save_ext_cache(self, key: str, text: str, sources: List[Dict[str, str]]) -> None:
        with self._connect() as c:
            c.execute("DELETE FROM ext_cache WHERE created_at < ?", (int(time.time()) - EXT_CACHE_TTL,))
            c.execute(
                "INSERT OR REPLACE INTO ext_cache (qkey, text, sources_json, created_at) VALUES (?,?,?,?)",
                (key, text, json.dumps(sources, ensure_ascii=False), int(time.time())),
            )
            c.commit()

    def get_analysis_cache(self, key: str) -> Optional[str]:
        with self._connect() as c:
            r = c.execute("SELECT text, created_at FROM analysis_cache WHERE akey=?", (key,)).fetchone()
        if r and time.time() - r["created_at"] <= ANALYSIS_CACHE_TTL:
            return r["text"]
        return None

    def save_analysis_cache(self, key: str, text: str) -> None:
        with self._connect() as c:
            c.execute("DELETE FROM analysis_cache WHERE created_at < ?", (int(time.time()) - ANALYSIS_CACHE_TTL,))
            c.execute(
                "INSERT OR REPLACE INTO analysis_cache (akey, text, created_at) VALUES (?,?,?)",
                (key, text, int(time.time())),
            )
            c.commit()

    def save_pending(self, token: str, chat_id: int, query: str) -> None:
        now = int(time.time())
        with self._connect() as c:
            c.execute("DELETE FROM pending_searches WHERE created_at < ?", (now - PENDING_TTL_SECONDS,))
            c.execute(
                "INSERT OR REPLACE INTO pending_searches VALUES (?,?,?,?,?)", (token, chat_id, query, "[]", now)
            )
            c.commit()

    def pop_pending(self, token: str, chat_id: int) -> Optional[str]:
        with self._connect() as c:
            c.execute("DELETE FROM pending_searches WHERE created_at < ?", (int(time.time()) - PENDING_TTL_SECONDS,))
            r = c.execute("SELECT query FROM pending_searches WHERE token=? AND chat_id=?", (token, chat_id)).fetchone()
            c.execute("DELETE FROM pending_searches WHERE token=?", (token,))
            c.commit()
            return r["query"] if r else None


# ======================= قارئ الأرشيف والاسترجاع السياقي =======================
class ArchiveReader:
    def __init__(self, db_path: str, txt_path: str):
        self.db_path = db_path
        self.txt_path = txt_path
        os.makedirs(IMPORT_DIR, exist_ok=True)
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with sqlite3.connect(db_path, timeout=30) as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS archive_messages (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "source_channel TEXT, message_id INTEGER, message_date TEXT, content TEXT NOT NULL, created_at INTEGER NOT NULL)"
            )
            c.commit()

    def ingest_channel_message(self, src: str, mid: Optional[int], date: str, content: str) -> None:
        text = (content or "").strip()
        if not text:
            return
        with sqlite3.connect(self.db_path, timeout=30) as c:
            if mid is not None:
                c.execute("DELETE FROM archive_messages WHERE source_channel=? AND message_id=?", (src, mid))
            c.execute(
                "INSERT INTO archive_messages (source_channel, message_id, message_date, content, created_at) VALUES (?,?,?,?,?)",
                (src, mid, date, text, int(time.time())),
            )
            c.commit()

    @staticmethod
    def import_file(tmp_path: str, name: str) -> str:
        low = name.lower()
        if low.endswith((".db", ".sqlite", ".sqlite3")):
            with open(tmp_path, "rb") as f:
                if not f.read(16).startswith(b"SQLite format 3"):
                    return "invalid"
            os.replace(tmp_path, BACKUP_DB)
            return "db"
        if low.endswith(".txt"):
            os.replace(tmp_path, BACKUP_TXT)
            return "txt"
        return "skip"

    @staticmethod
    def _fmt_date(v: Any) -> str:
        if isinstance(v, (int, float)) and v > 1e9:
            try:
                return datetime.fromtimestamp(v if v < 1e11 else v / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")
            except Exception:
                return str(v)
        return str(v) if v is not None else ""

    def _read_db(self, path: str, kws: List[str], overview: bool) -> Dict[str, Any]:
        out: Dict[str, Any] = {"hits": [], "stats": [], "backup": None, "real": 0, "notices": 0}
        try:
            conn = sqlite3.connect("file:" + quote(os.path.abspath(path)) + "?mode=ro", uri=True, timeout=10)
            conn.row_factory = sqlite3.Row
        except Exception as exc:
            logger.warning("cannot open %s: %s", path, exc)
            return out
        try:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            has_ai_records = "ai_records" in tables

            for tbl in tables:
                if tbl.startswith("sqlite_") or tbl in STATE_TABLES:
                    continue
                if has_ai_records and tbl == "messages":
                    continue

                body_cols, label_cols = [], []
                date_col = src_col = None
                for c in conn.execute(f'PRAGMA table_info("{tbl}")').fetchall():
                    name, typ, low = c["name"], (c["type"] or "").upper(), c["name"].lower()
                    if any(h in low for h in SKIP_COL_HINTS) or low == "id" or low.endswith("_id"):
                        continue
                    is_text = (not typ) or any(t in typ for t in ("TEXT", "CHAR", "CLOB"))
                    if date_col is None and any(h in low for h in ("date", "time", "created", "updated")):
                        date_col = name
                        continue
                    if src_col is None and is_text and any(h in low for h in ("channel", "source", "chat")):
                        src_col = name
                        continue
                    if any(h in low for h in LABEL_HINTS) or low.startswith(("is_", "has_")):
                        label_cols.append(name)
                        continue
                    if is_text:
                        body_cols.append(name)
                if not body_cols:
                    continue

                total = conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
                groups: Dict[str, List[Tuple[Any, int]]] = {}
                for lc in label_cols[:3]:
                    try:
                        g = conn.execute(
                            f'SELECT "{lc}", COUNT(*) FROM "{tbl}" GROUP BY "{lc}" ORDER BY 2 DESC LIMIT 13'
                        ).fetchall()
                        if 0 < len(g) <= 12:
                            groups[lc] = [(x[0], x[1]) for x in g]
                    except Exception:
                        pass
                out["stats"].append((tbl, total, groups))

                try:
                    rows = conn.execute(f'SELECT * FROM "{tbl}" ORDER BY rowid DESC LIMIT ?', (SCAN_LIMIT,)).fetchall()
                except sqlite3.OperationalError:
                    rows = conn.execute(f'SELECT * FROM "{tbl}" LIMIT ?', (SCAN_LIMIT,)).fetchall()

                records: List[Dict[str, Any]] = []
                for r in rows:
                    parts = [str(r[c]).strip() for c in body_cols if r[c] is not None and str(r[c]).strip()]
                    if not parts:
                        continue
                    text = " | ".join(parts)
                    nt = norm(text)
                    if BACKUP_MARK in nt:
                        out["notices"] += 1
                        if out["backup"] is None:
                            out["backup"] = text
                        continue
                    out["real"] += 1
                    tags_list = [
                        f"{lc}={r[lc]}" for lc in label_cols[:3]
                        if r[lc] not in (None, "", 0, "0")
                    ]
                    src_val = str(r[src_col]) if src_col and r[src_col] else tbl
                    dt_val = self._fmt_date(r[date_col]) if date_col else ""
                    cat_val = "، ".join(tags_list) if tags_list else "عام"

                    toks = [stem(t) for t in re.findall(r"[\w\u0600-\u06FF]+", text) if len(t) >= 2]
                    score = sum(1 for k in kws if k in nt or k in toks)
                    records.append({
                        "source": src_val,
                        "date": dt_val,
                        "category": cat_val,
                        "tags": " ".join(tags_list),
                        "text": text[:1200],
                        "score": score,
                        "context_neighbor": False,
                        "_k": nt[:200],
                    })

                if not kws or overview:
                    sample_step = max(1, len(records) // 8)
                    sampled = records[:6] + [records[i] for i in range(6, len(records), sample_step)][:6]
                    for item in sampled:
                        item["score"] = max(item["score"], 1)
                    out["hits"].extend(sampled)
                else:
                    matched_idx = {idx for idx, rec in enumerate(records) if rec["score"] > 0}
                    expanded_idx = set(matched_idx)
                    for idx in matched_idx:
                        rec = records[idx]
                        for delta in (-1, 1):
                            nb = idx + delta
                            if 0 <= nb < len(records):
                                same_scope = (
                                    records[nb]["source"] == rec["source"]
                                    or (rec["date"] and records[nb]["date"][:10] == rec["date"][:10])
                                )
                                if same_scope and nb not in matched_idx:
                                    records[nb]["context_neighbor"] = True
                                    records[nb]["score"] = max(records[nb]["score"], 1)
                                    expanded_idx.add(nb)
                    for idx in sorted(expanded_idx):
                        out["hits"].append(records[idx])
        except Exception as exc:
            logger.warning("archive read error (%s): %s", path, exc)
        finally:
            conn.close()
        return out

    def _read_txt(self, path: str, kws: List[str], overview: bool) -> Dict[str, Any]:
        out: Dict[str, Any] = {"hits": [], "backup": None, "real": 0}
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                raw = f.read()
            blocks = [b.strip() for b in re.split(r"\n\s*\n+|---+", raw) if b.strip()] or [
                ln.strip() for ln in raw.splitlines() if ln.strip()
            ]
            recent = list(reversed(blocks[-2000:]))
            items: List[Dict[str, Any]] = []
            for blk in recent:
                nt = norm(blk)
                if BACKUP_MARK in nt:
                    out["backup"] = out["backup"] or blk
                    continue
                out["real"] += 1
                toks = [stem(t) for t in re.findall(r"[\w\u0600-\u06FF]+", blk) if len(t) >= 2]
                score = sum(1 for k in kws if k in nt or k in toks)
                items.append({
                    "source": os.path.basename(path),
                    "date": "",
                    "category": "ملف نصي",
                    "tags": "",
                    "text": blk[:1200],
                    "score": score,
                    "context_neighbor": False,
                    "_k": nt[:200],
                })
            if not kws or overview:
                for it in items[:10]:
                    it["score"] = max(it["score"], 1)
                    out["hits"].append(it)
            else:
                matched = {i for i, it in enumerate(items) if it["score"] > 0}
                expanded = set(matched)
                for i in matched:
                    for d in (-1, 1):
                        if 0 <= i + d < len(items) and (i + d) not in matched:
                            items[i + d]["context_neighbor"] = True
                            items[i + d]["score"] = max(items[i + d]["score"], 1)
                            expanded.add(i + d)
                for i in sorted(expanded):
                    out["hits"].append(items[i])
        except Exception as exc:
            logger.warning("txt read error (%s): %s", path, exc)
        return out

    def diagnose(self) -> str:
        L, total_real = [], 0
        for label, p in (("القاعدة الرئيسية", self.db_path), ("النسخة المستوردة", BACKUP_DB)):
            if not p or not os.path.exists(p):
                L.append(f"• {label}: غير موجودة (`{p}`)")
                continue
            r = self._read_db(p, [], True)
            total_real += r["real"]
            L.append(
                f"• {label}: `{p}` — {os.path.getsize(p) // 1024}KB | "
                f"سجلات حقيقية: {r['real']} | إشعارات نسخ: {r['notices']}"
            )
            for tbl, cnt, groups in r["stats"]:
                g = " ؛ ".join(
                    f"{c}: " + "، ".join(f"{v}={n}" for v, n in items) for c, items in groups.items()
                )
                L.append(f"   - جدول {tbl}: {cnt} صف" + (f" ({g})" if g else ""))
            if not r["stats"]:
                L.append("   - لا توجد جداول بأعمدة نصية قابلة للبحث")
        for label, p in (("ملف TXT", self.txt_path), ("TXT مستورد", BACKUP_TXT)):
            if p and os.path.exists(p):
                r = self._read_txt(p, [], True)
                total_real += r["real"]
                L.append(f"• {label}: `{p}` — كتل حقيقية: {r['real']}")
        verdict = (
            f"✅ **يقرأ من داخل الأرشيف** (إجمالي السجلات الحقيقية: {total_real})"
            if total_real > 0
            else "❌ **لا يقرأ من داخل الأرشيف** — يرى إشعار النسخة فقط أو لا شيء. "
                 "أرسل ملف `.db` للقناة أو اضبط `ARCHIVE_DB_PATH`."
        )
        return verdict + "\n\n" + "\n".join(L)

    def search(self, query: str, limit: int = 12) -> Dict[str, Any]:
        kws, overview, wants_ai = parse_query(query)
        hits: List[Dict[str, Any]] = []
        stats: List[Tuple[str, int, Dict]] = []
        backup, real = None, 0

        for p in (self.db_path, BACKUP_DB):
            if p and os.path.exists(p):
                r = self._read_db(p, kws, overview)
                hits += r["hits"]
                stats += r["stats"]
                real += r["real"]
                backup = backup or r["backup"]
        for p in (self.txt_path, BACKUP_TXT):
            if p and os.path.exists(p):
                r = self._read_txt(p, kws, overview)
                hits += r["hits"]
                real += r["real"]
                backup = backup or r["backup"]

        seen, uniq = set(), []
        for h in hits:
            if h["_k"] and h["_k"] not in seen:
                seen.add(h["_k"])
                uniq.append(h)

        uniq.sort(key=lambda h: (h["score"], 0 if h.get("context_neighbor") else 1), reverse=True)
        if kws and not overview and uniq and uniq[0]["score"] >= 3:
            high_or_ctx = [h for h in uniq if h["score"] >= 2 or h.get("context_neighbor")]
            if high_or_ctx:
                uniq = high_or_ctx

        context_bundle = [
            {
                "source": h["source"],
                "date": h["date"] or "غير محدد",
                "category": h["category"] or "عام",
                "text": h["text"],
                "context_neighbor": h.get("context_neighbor", False),
            }
            for h in uniq[:limit]
        ]

        return {
            "hits": uniq[:limit],
            "context_bundle": context_bundle,
            "stats": stats,
            "backup": backup,
            "real": real,
            "overview": overview,
            "keywords": kws,
            "wants_ai": wants_ai,
        }


def build_context_bundle_text(res: Dict[str, Any], max_chars: int = 4500) -> str:
    lines: List[str] = []
    if res.get("stats"):
        lines.append("إحصاءات الجداول والتصنيفات:")
        for tbl, total, groups in res["stats"]:
            grp_str = " | ".join(
                f"{col}: " + ", ".join(f"{v}={cnt}" for v, cnt in items)
                for col, items in groups.items()
            )
            lines.append(f"- الجدول [{tbl}]: الإجمالي={total}" + (f" ({grp_str})" if grp_str else ""))
    lines.append("\nالسجلات المرتبة (المصدر | التاريخ | التصنيف | النص):")
    used = sum(len(x) + 1 for x in lines)
    for idx, item in enumerate(res.get("context_bundle") or [], 1):
        nb = " [سياق مجاور]" if item.get("context_neighbor") else ""
        row = (
            f"{idx}. المصدر: {item['source']} | التاريخ: {item['date']} | "
            f"التصنيف: {item['category']}{nb}\n   النص: {item['text'][:500]}"
        )
        if used + len(row) + 2 > max_chars:
            break
        lines.append(row)
        used += len(row) + 2
    return "\n".join(lines).strip() or "لا توجد سجلات متاحة في الأرشيف."


def render_archive(res: Dict[str, Any], query: str) -> Tuple[str, bool]:
    L = [f"📁 **أولاً — الأرشيف المحلي:** {esc(query[:80])}"]
    if res["keywords"]:
        L.append("🔎 الكلمات الجذرية: " + esc(" ، ".join(res["keywords"])))

    if res["overview"] and res["stats"]:
        L.append("\n📊 **إحصائيات الأرشيف:**")
        for tbl, total, groups in res["stats"]:
            L.append(f"• {esc(tbl)}: {total}")
            for col, items in groups.items():
                L.append("   - " + esc(col) + ": " + "، ".join(f"{esc(str(v))} ({c})" for v, c in items))
    if res["overview"] and res["backup"]:
        L.append("\n🗄 **آخر نسخة احتياطية مسجلة:**\n" + esc(res["backup"][:350]))

    hits = res["hits"]
    if hits:
        L.append(f"\n📄 **السجلات ({len(hits)}):**")
        for i, h in enumerate(hits, 1):
            nb = " _(سياق مجاور)_" if h.get("context_neighbor") else ""
            meta = f" — {esc(h['source'])}" + (f" ({h['date']})" if h["date"] else "") + nb
            tag = f" [{esc(h['tags'])}]" if h["tags"] else ""
            txt = h["text"] if len(h["text"]) <= 450 else h["text"][:450].rstrip() + "..."
            L.append(f"**{i}.**{meta}{tag}\n{esc(txt)}\n")

    only_backup = bool(res["backup"]) and not hits and res["real"] == 0
    if only_backup:
        L.append(
            "\n⚠️ **المتاح للبوت حالياً هو إشعار النسخة الاحتياطية فقط، وليس البيانات نفسها.**\n"
            "الحل: أرسل ملف النسخة (.db أو .txt) إلى قناة الأرشيف ليستورده البوت تلقائياً، "
            "أو اجعل `ARCHIVE_DB_PATH` يشير إلى نفس ملف قاعدة السكرتير."
        )
    elif not hits and not res["stats"]:
        L.append("\n⚠️ **حالة الأرشيف:** لا توجد سجلات مطابقة لهذا الاستفهام في الأرشيف المحلي.")
    elif not hits and res["stats"]:
        L.append("\n⚠️ **حالة الأرشيف:** الإحصاءات العامة متوفرة، لكن لا توجد سجلات نصية مطابقة للكلمات المحددة.")

    found = bool(hits) or only_backup or (res["overview"] and bool(res["stats"]))
    return "\n".join(L).strip(), found


def split_telegram_message(text: str, limit: int = 3900) -> List[str]:
    clean = (text or "").strip()
    if not clean:
        return ["لا توجد نتيجة لعرضها."]
    chunks, cur = [], ""
    for para in clean.split("\n\n"):
        cand = (cur + "\n\n" + para) if cur else para
        if len(cand) <= limit:
            cur = cand
            continue
        if cur:
            chunks.append(cur)
            cur = ""
        while len(para) > limit:
            chunks.append(para[:limit])
            para = para[limit:]
        cur = para
    if cur:
        chunks.append(cur)
    return chunks


def parse_force_search_query(raw: str) -> Tuple[bool, str]:
    text = (raw or "").strip()
    low = text.lower()
    for p in FORCE_SEARCH_PREFIXES:
        if low.startswith(p):
            return True, text[len(p):].lstrip(":：- \t\n").strip()
    return False, text


# ======================= Cloudflare =======================
class CloudflareAIClient:
    def __init__(self, account_id: str, token: str, model: str, state: StateManager):
        self.account_id, self.token, self.model, self.state = account_id, token, model, state
        self.models = list(dict.fromkeys(m for m in [model] + CLOUDFLARE_FALLBACK_MODELS if m))

    @property
    def configured(self) -> bool:
        return bool(self.account_id and self.token and self.models)

    async def synthesize(
        self,
        query: str,
        archive_bundle: str,
        ext: Optional[Dict[str, Any]],
        force_run: bool = False,
    ) -> Optional[str]:
        if not (self.configured and (USE_CF_FORMAT or force_run)):
            return None
        ext_txt = (ext or {}).get("text") or "لا توجد نتائج بحث خارجي."
        sources = (ext or {}).get("sources") or []
        src_lines = "\n".join(
            f"- {s.get('title','مصدر')}: {s.get('url','')}" for s in sources[:8] if s.get("url")
        ) or "لا توجد روابط خارجية."
        prompt = (
            f"الاستعلام: {query}\n\n"
            f"معطيات الأرشيف المحلي:\n{archive_bundle[:2800]}\n\n"
            f"نتائج البحث الخارجي:\n{ext_txt[:1500]}\n\n"
            f"المصادر والروابط المتاحة:\n{src_lines}\n\n"
            "قدّم قراءة تنفيذية وإحصائية وتحليلية مختصرة ومنظمة بناءً على هذه المعطيات فقط دون اختلاق أي رقم أو رابط."
        )
        messages = [
            {"role": "system", "content": EXECUTIVE_ANALYST_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]
        est_neurons = max(120, len(prompt) // 4 + 250)
        if not self.state.can_use_cloudflare(est_neurons):
            return None
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        async with httpx.AsyncClient(timeout=35) as client:
            for m in self.models:
                url = f"https://api.cloudflare.com/client/v4/accounts/{self.account_id}/ai/run/{m}"
                try:
                    r = await client.post(url, headers=headers, json={"messages": messages, "max_tokens": 900})
                    if r.status_code != 200:
                        continue
                    res = (r.json() or {}).get("result") or {}
                    txt = (res.get("response") or "").strip()
                    if not txt and isinstance(res.get("choices"), list) and res["choices"]:
                        msg = res["choices"][0].get("message") or {}
                        txt = (msg.get("content") or "").strip()
                    if txt:
                        self.state.record_cloudflare_usage(est_neurons)
                        return txt
                except Exception as exc:
                    logger.warning("CF model %s failed: %s", m, exc)
        return None


# ======================= Gemini (البحث الخارجي والتحليل المتقدم) =======================
class GeminiClient:
    def __init__(self, api_key: str, model: str, state: StateManager):
        self.api_key, self.model, self.state = api_key, model, state
        self.models = list(dict.fromkeys(m for m in [model] + GEMINI_FALLBACK_MODELS if m))

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.models)

    async def _call_gemini(
        self,
        prompt: str,
        use_search: bool = False,
        temperature: float = 0.2,
    ) -> Tuple[Optional[str], List[Dict[str, str]], str]:
        if not self.configured:
            return None, [], "مفتاح Gemini غير مضبوط."
        if not self.state.can_use_gemini():
            return None, [], "تم بلوغ الحد اليومي أو الشهري المسموح لطلبات Gemini."

        last_err = "تعذر الحصول على استجابة من Gemini."
        async with httpx.AsyncClient(timeout=45) as client:
            for m in self.models:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
                payload: Dict[str, Any] = {
                    "systemInstruction": {"parts": [{"text": EXECUTIVE_ANALYST_SYSTEM_PROMPT}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": temperature, "maxOutputTokens": 1400},
                }
                if use_search:
                    payload["tools"] = [{"google_search": {}}]
                try:
                    resp = await client.post(url, params={"key": self.api_key}, json=payload)
                    if resp.status_code != 200:
                        last_err = f"خطأ من Gemini ({resp.status_code})."
                        continue
                    data = resp.json() or {}
                    cands = data.get("candidates") or []
                    if not cands:
                        continue
                    cand = cands[0]
                    parts = ((cand.get("content") or {}).get("parts")) or []
                    text = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")).strip()
                    sources: List[Dict[str, str]] = []
                    chunks = ((cand.get("groundingMetadata") or {}).get("groundingChunks")) or []
                    seen_u = set()
                    for ch in chunks:
                        web = (ch or {}).get("web") or {}
                        uri = (web.get("uri") or "").strip()
                        title = (web.get("title") or "مصدر ويب").strip()
                        if uri and uri not in seen_u:
                            seen_u.add(uri)
                            sources.append({"title": title, "url": uri})
                    if text:
                        self.state.record_gemini_usage()
                        return text, sources, ""
                except Exception as exc:
                    last_err = f"تعذر الاتصال بـ Gemini: {exc}"
                    logger.warning("Gemini model %s error: %s", m, exc)
        return None, [], last_err

    async def search_external(self, query: str) -> Dict[str, Any]:
        qkey = f"ext:{norm(query)}"
        cached = self.state.get_ext_cache(qkey)
        if cached:
            return cached
        prompt = (
            f"ابحث بدقة في الويب عن الاستعلام التالي وقدّم تقريراً موثقاً باللغة العربية:\n{query}\n\n"
            "التزم بنقل الحقائق والأرقام والتواريخ والروابط كما وردت في المصادر فقط، ووضّح إن كانت بعض التفاصيل غير مؤكدة."
        )
        text, sources, err = await self._call_gemini(prompt, use_search=True, temperature=0.2)
        if not text:
            return {"ok": False, "error": err, "text": "", "sources": []}
        self.state.save_ext_cache(qkey, text, sources)
        return {"ok": True, "error": "", "text": text, "sources": sources}

    async def analyze_archive_and_web(
        self,
        query: str,
        archive_bundle: str,
        ext: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[str], str]:
        ext_txt = (ext or {}).get("text") or "لا يوجد بحث خارجي مرفق."
        sources = (ext or {}).get("sources") or []
        src_lines = "\n".join(
            f"- {s.get('title','مصدر')}: {s.get('url','')}" for s in sources[:10] if s.get("url")
        ) or "لا توجد روابط خارجية."
        akey = f"ana:{norm(query)}:{hash(archive_bundle)}:{hash(ext_txt)}"
        cached = self.state.get_analysis_cache(akey)
        if cached:
            return cached, ""

        prompt = (
            f"سؤال المستخدم:\n{query}\n\n"
            f"معطيات الأرشيف المحلي:\n{archive_bundle}\n\n"
            f"نتائج البحث الخارجي:\n{ext_txt}\n\n"
            f"المصادر والروابط المتاحة:\n{src_lines}\n\n"
            "أجب بأسلوب السكرتير التنفيذي والإحصائي والمحلل معاً:\n"
            "- ابدأ بملخص تنفيذي واضح ومباشر.\n"
            "- اذكر الأرقام والعدّادات والتكرارات والفروق الزمنية الدقيقة المستخلصة من المعطيات فقط.\n"
            "- اربط بين المعطيات واذكر الأنماط أو الملاحظات البارزة والنواقص إن وُجدت.\n"
            "- لا تضف أي معلومة أو رقم أو رابط غير موجود في المعطيات أعلاه."
        )
        text, _, err = await self._call_gemini(prompt, use_search=False, temperature=0.2)
        if text:
            self.state.save_analysis_cache(akey, text)
            return text, ""
        return None, err


def render_ext(ext: Dict[str, Any]) -> str:
    if not ext.get("ok"):
        return "🌐 **ثانياً — البحث الخارجي:** تعذر إتمام البحث الخارجي (" + esc(ext.get("error") or "غير متاح") + ")."
    out = ["🌐 **ثانياً — البحث الخارجي:**", esc((ext.get("text") or "")[:2600])]
    srcs = ext.get("sources") or []
    if srcs:
        out.append("\n🔗 **المصادر:**")
        for s in srcs[:6]:
            out.append(f"• [{esc(s.get('title','مصدر'))}]({s.get('url','')})")
    return "\n".join(out)


def render_analysis(analysis_text: str) -> str:
    return "🧠 **ثالثاً — القراءة التنفيذية والإحصائية والتحليلية:**\n" + esc((analysis_text or "")[:3200])


# ======================= البوت =======================
class ResearchBot:
    def __init__(self):
        self.state = StateManager(STATE_DB_PATH)
        self.archive = ArchiveReader(ARCHIVE_DB_PATH, ARCHIVE_TXT_PATH)
        self.cf = CloudflareAIClient(CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_AI_TOKEN, CLOUDFLARE_AI_MODEL, self.state)
        self.gemini = GeminiClient(GEMINI_API_KEY, GEMINI_MODEL, self.state)

    @staticmethod
    def allowed(u: Optional[Update]) -> bool:
        if not ALLOWED_CHAT_IDS:
            return True
        c = u.effective_chat if u else None
        return bool(c and c.id in ALLOWED_CHAT_IDS)

    @staticmethod
    async def reply_chunks(u: Update, ctx: ContextTypes.DEFAULT_TYPE, text: str) -> None:
        chat_id = u.effective_chat.id
        for chunk in split_telegram_message(text):
            try:
                await ctx.bot.send_message(
                    chat_id=chat_id,
                    text=chunk,
                    parse_mode=ParseMode.MARKDOWN,
                    disable_web_page_preview=True,
                )
            except Exception:
                await ctx.bot.send_message(
                    chat_id=chat_id,
                    text=chunk,
                    disable_web_page_preview=True,
                )

    async def start(self, u: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.allowed(u):
            return
        await self.reply_chunks(
            u,
            ctx,
            "أهلاً بك في **المساعد البحثي والتحليلي** 🤖\n\n"
            "• أرسل أي سؤال للبحث في **الأرشيف** أولاً مع قراءة تنفيذية وإحصائية وتحليلية عند الحاجة.\n"
            "• ابدأ سؤالك بـ `بحث ويب:` أو `/web` لإجبار البحث الخارجي في الويب.\n"
            "• أرسل ملف `.db` أو `.txt` إلى قناة الأرشيف لاستيراده تلقائياً.\n"
            "• الأوامر: `/diag` ، `/quota` ، `/web <سؤال>`",
        )

    async def diag(self, u: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.allowed(u):
            return
        await self.reply_chunks(u, ctx, self.archive.diagnose())

    async def quota(self, u: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.allowed(u):
            return
        q = self.state.get_quota_summary()
        await self.reply_chunks(
            u,
            ctx,
            f"📈 **حالة الحصص والاستخدام ({q['day']})**\n"
            f"• Cloudflare: {q['cf_calls']} طلب | ~{q['cf_neurons']}/{CF_DAILY_NEURON_LIMIT} neuron اليوم\n"
            f"• Gemini: {q['gem_day']}/{GEMINI_DAILY_REQ_LIMIT} اليوم | {q['gem_month']}/{GEMINI_MONTHLY_REQ_LIMIT} في {q['month']}\n"
            f"• مزود البحث والتحليل: {'مفعّل' if self.gemini.configured else 'غير مضبوط'} | "
            f"Cloudflare: {'مفعّل' if self.cf.configured else 'غير مضبوط'}",
        )

    async def web_cmd(self, u: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.allowed(u):
            return
        q = " ".join(ctx.args or []).strip()
        if not q:
            await self.reply_chunks(u, ctx, "اكتب السؤال بعد الأمر، مثال: `/web أسعار الذهب اليوم`")
            return
        await self._run_pipeline(u, ctx, q, force_web=True)

    async def _run_pipeline(
        self,
        u: Update,
        ctx: ContextTypes.DEFAULT_TYPE,
        query: str,
        force_web: bool = False,
    ) -> None:
        chat_id = u.effective_chat.id
        try:
            await ctx.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        except Exception:
            pass

        res = self.archive.search(query)
        arch_txt, found = render_archive(res, query)
        bundle_txt = build_context_bundle_text(res)
        wants_ai = bool(res.get("wants_ai"))

        if force_web:
            ext = await self.gemini.search_external(query)
            parts = [arch_txt, render_ext(ext)]
            analysis, err = await self.gemini.analyze_archive_and_web(query, bundle_txt, ext)
            if analysis:
                parts.append(render_analysis(analysis))
            else:
                cf_txt = await self.cf.synthesize(query, bundle_txt, ext, force_run=True)
                if cf_txt:
                    parts.append("🧩 **قراءة إضافية (Cloudflare):**\n" + esc(cf_txt[:2500]))
                elif err:
                    parts.append("⚠️ **ملاحظة التحليل:** " + esc(err))
            await self.reply_chunks(u, ctx, "\n\n".join(parts))
            return

        if found:
            parts = [arch_txt]
            if wants_ai and self.gemini.configured:
                analysis, err = await self.gemini.analyze_archive_and_web(query, bundle_txt, None)
                if analysis:
                    parts.append(render_analysis(analysis))
                elif err:
                    parts.append("⚠️ **ملاحظة التحليل:** " + esc(err))
            elif self.cf.configured and USE_CF_FORMAT:
                cf_txt = await self.cf.synthesize(query, bundle_txt, None, force_run=False)
                if cf_txt:
                    parts.append("🧩 **تنسيق وتلخيص (Cloudflare):**\n" + esc(cf_txt[:2200]))
            await self.reply_chunks(u, ctx, "\n\n".join(parts))
            return

        if not self.gemini.configured:
            await self.reply_chunks(
                u,
                ctx,
                arch_txt + "\n\n🌐 **البحث الخارجي غير مفعّل** (اضبط `GEMINI_API_KEY`).",
            )
            return

        token = uuid.uuid4().hex[:12]
        self.state.save_pending(token, chat_id, query)
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("🌐 بحث في الويب", callback_data=f"web:{token}"),
            InlineKeyboardButton("✖️ إلغاء", callback_data=f"cancel:{token}"),
        ]])
        await ctx.bot.send_message(
            chat_id=chat_id,
            text=arch_txt + "\n\nلم أجد نتيجة كافية في الأرشيف. هل تريد البحث في الويب؟",
            reply_markup=kb,
            parse_mode=ParseMode.MARKDOWN,
        )

    async def on_callback(self, u: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        q = u.callback_query
        if not q or not self.allowed(u):
            return
        await q.answer()
        data = q.data or ""
        if ":" not in data:
            return
        action, token = data.split(":", 1)
        chat_id = u.effective_chat.id
        query = self.state.pop_pending(token, chat_id)
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        if action == "cancel":
            await ctx.bot.send_message(chat_id=chat_id, text="تم الإلغاء.")
            return
        if action != "web":
            return
        if not query:
            await ctx.bot.send_message(chat_id=chat_id, text="انتهت صلاحية الطلب، أرسل سؤالك مجدداً.")
            return
        await self._run_pipeline(u, ctx, query, force_web=True)

    async def on_message(self, u: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.allowed(u) or not u.message:
            return
        msg = u.message
        if ARCHIVE_CHANNEL_ID and msg.chat_id == ARCHIVE_CHANNEL_ID:
            if msg.document:
                await self._handle_doc(u, ctx, msg.document, silent=True)
                return
            body = (msg.text or msg.caption or "").strip()
            if body and BACKUP_MARK not in norm(body):
                dt = msg.date.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M") if msg.date else ""
                src = msg.chat.title or str(msg.chat_id)
                self.archive.ingest_channel_message(src, msg.message_id, dt, body)
            return

        if msg.document:
            await self._handle_doc(u, ctx, msg.document, silent=False)
            return

        raw = (msg.text or msg.caption or "").strip()
        if not raw:
            return
        force_web, clean_q = parse_force_search_query(raw)
        if not clean_q:
            await self.reply_chunks(u, ctx, "اكتب سؤالك بعد عبارة البحث.")
            return
        await self._run_pipeline(u, ctx, clean_q, force_web=force_web)

    async def _handle_doc(self, u: Update, ctx: ContextTypes.DEFAULT_TYPE, doc: Any, silent: bool) -> None:
        name = doc.file_name or "upload.bin"
        if not name.lower().endswith(IMPORT_EXT):
            if not silent:
                await self.reply_chunks(u, ctx, "الصيغ المدعومة للاستيراد: `.db` ، `.sqlite` ، `.txt`")
            return
        if doc.file_size and doc.file_size > MAX_DOWNLOAD:
            if not silent:
                await self.reply_chunks(u, ctx, "حجم الملف أكبر من الحد المسموح (19MB).")
            return
        os.makedirs(IMPORT_DIR, exist_ok=True)
        tmp = os.path.join(IMPORT_DIR, f"tmp_{uuid.uuid4().hex}_{os.path.basename(name)}")
        try:
            tg_file = await ctx.bot.get_file(doc.file_id)
            await tg_file.download_to_drive(custom_path=tmp)
            status = self.archive.import_file(tmp, name)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except Exception:
                    pass
        if silent:
            return
        msgs = {
            "db": f"✅ تم استيراد قاعدة الأرشيف `{esc(name)}` بنجاح.",
            "txt": f"✅ تم استيراد ملف الأرشيف النصي `{esc(name)}` بنجاح.",
            "invalid": "❌ الملف ليس قاعدة بيانات SQLite صالحة.",
            "skip": "تم تجاهل الملف.",
        }
        await self.reply_chunks(u, ctx, msgs.get(status, "تمت المعالجة."))


def _start_health_server() -> None:
    port_raw = os.getenv("PORT", "").strip()
    if not port_raw.isdigit():
        return
    port = int(port_raw)

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"OK")

        def log_message(self, format: str, *args: Any) -> None:
            return

    def _serve() -> None:
        try:
            httpd = HTTPServer(("0.0.0.0", port), _Handler)
            httpd.serve_forever()
        except Exception as exc:
            logger.warning("health server failed: %s", exc)

    threading.Thread(target=_serve, daemon=True).start()


def main() -> None:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required")
    _start_health_server()
    bot = ResearchBot()
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", bot.start))
    app.add_handler(CommandHandler("help", bot.start))
    app.add_handler(CommandHandler("diag", bot.diag))
    app.add_handler(CommandHandler("quota", bot.quota))
    app.add_handler(CommandHandler("web", bot.web_cmd))
    app.add_handler(CallbackQueryHandler(bot.on_callback))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, bot.on_message))
    logger.info("research_bot_v2 started")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
