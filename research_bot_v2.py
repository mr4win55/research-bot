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
logging.getLogger("httpx").setLevel(logging.WARNING)  # يمنع ظهور التوكن في السجل
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("research_bot_v2")

# ======================= الإعدادات =======================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
CLOUDFLARE_AI_TOKEN = os.getenv("CLOUDFLARE_AI_TOKEN", "").strip()
CLOUDFLARE_AI_MODEL = os.getenv("CLOUDFLARE_AI_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast").strip()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
GEMINI_FALLBACK_MODELS = [
    m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.5-flash-lite,gemini-4-hydrogen").split(",") if m.strip()
]

ARCHIVE_DB_PATH = os.getenv("ARCHIVE_DB_PATH", "secretary.db").strip()
ARCHIVE_TXT_PATH = os.getenv("ARCHIVE_TXT_PATH", "archive_dump.txt").strip()
STATE_DB_PATH = os.getenv("STATE_DB_PATH", "bot_state.db").strip()
IMPORT_DIR = os.getenv("ARCHIVE_IMPORT_DIR", "archive_import").strip()
BACKUP_DB = os.path.join(IMPORT_DIR, "latest_backup.db")
BACKUP_TXT = os.path.join(IMPORT_DIR, "latest_backup.txt")
SCAN_LIMIT = int(os.getenv("ARCHIVE_SCAN_LIMIT", "5000"))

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
MAX_DOWNLOAD = 19 * 1024 * 1024  # حد تنزيل ملفات البوت = 20MB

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
# كلمات تدل على طلب عام (ملخص/إحصاء/آخر ما وصل) => وضع النظرة الشاملة
OVERVIEW = {stem(w) for w in (
    "ملخص ملخصات احصاء احصائيات إحصائيات احصائية اجمالي إجمالي كل جميع اخر آخر احدث أحدث حالة محتوى المحتوى "
    "جديد الجديد وضع"
).split()}
AI_WORDS = {stem(w) for w in "لخص لخّص حلل قارن اشرح استخرج رتب".split()}
BACKUP_MARK = "secretarydbbackup"

SKIP_COL_HINTS = ("hash", "token", "session", "password")
LABEL_HINTS = ("status", "state", "type", "kind", "category", "label", "class", "flag", "pending", "priority")
STATE_TABLES = {"quota_usage", "chat_history", "pending_searches", "ext_cache"}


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

    def get_quota_summary(self) -> Dict[str, Any]:
        with self._connect() as c:
            d, m = self._row(c)
            r = c.execute("SELECT cf_calls, cf_neurons_est, gemini_calls FROM quota_usage WHERE day_key=?", (d,)).fetchone()
            mon = c.execute("SELECT COALESCE(SUM(gemini_calls),0) FROM quota_usage WHERE month_key=?", (m,)).fetchone()[0]
            return {
                "day": d, "month": m, "cf_calls": r["cf_calls"], "cf_neurons": r["cf_neurons_est"],
                "gem_day": r["gemini_calls"], "gem_month": mon,
            }

    # ---- كاش البحث الخارجي (يوفر طلبات Gemini عند التكرار) ----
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

    # ---- طلبات معلّقة ----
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


# ======================= قارئ الأرشيف =======================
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

    # ---- إدخال رسائل القناة (مع منع التكرار عند التعديل) ----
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

    # ---- استيراد ملف النسخة الاحتياطية المرسل للقناة ----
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

    def _read_db(self, path: str, kws: List[str]) -> Dict[str, Any]:
        out = {"hits": [], "stats": [], "backup": None, "real": 0, "notices": 0}
        try:
            conn = sqlite3.connect("file:" + quote(os.path.abspath(path)) + "?mode=ro", uri=True, timeout=10)
            conn.row_factory = sqlite3.Row
        except Exception as exc:
            logger.warning("cannot open %s: %s", path, exc)
            return out
        try:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for tbl in tables:
                if tbl.startswith("sqlite_") or tbl in STATE_TABLES:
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
                    score = sum(1 for k in kws if k in nt)
                    if kws and score == 0:
                        continue
                    tags = [
                        f"{lc}={r[lc]}" for lc in label_cols[:3]
                        if r[lc] not in (None, "", 0, "0")
                    ]
                    out["hits"].append({
                        "source": str(r[src_col]) if src_col and r[src_col] else tbl,
                        "date": self._fmt_date(r[date_col]) if date_col else "",
                        "tags": " ".join(tags),
                        "text": text[:1200],
                        "score": score,
                        "_k": nt[:200],
                    })
        except Exception as exc:
            logger.warning("archive read error (%s): %s", path, exc)
        finally:
            conn.close()
        return out

    def _read_txt(self, path: str, kws: List[str]) -> Dict[str, Any]:
        out = {"hits": [], "backup": None, "real": 0}
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                raw = f.read()
            blocks = [b.strip() for b in re.split(r"\n\s*\n+|---+", raw) if b.strip()] or [
                ln.strip() for ln in raw.splitlines() if ln.strip()
            ]
            for blk in reversed(blocks[-2000:]):
                nt = norm(blk)
                if BACKUP_MARK in nt:
                    out["backup"] = out["backup"] or blk
                    continue
                out["real"] += 1
                score = sum(1 for k in kws if k in nt)
                if kws and score == 0:
                    continue
                out["hits"].append({
                    "source": os.path.basename(path), "date": "", "tags": "", "text": blk[:1200],
                    "score": score, "_k": nt[:200],
                })
        except Exception as exc:
            logger.warning("txt read error (%s): %s", path, exc)
        return out

    def diagnose(self) -> str:
        """تقرير فحص: هل يقرأ البوت بيانات حقيقية أم إشعار النسخة فقط؟ (بدون أي حصة)"""
        L, total_real = [], 0
        for label, p in (("القاعدة الرئيسية", self.db_path), ("النسخة المستوردة", BACKUP_DB)):
            if not p or not os.path.exists(p):
                L.append(f"• {label}: غير موجودة (`{p}`)")
                continue
            r = self._read_db(p, [])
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
                r = self._read_txt(p, [])
                total_real += r["real"]
                L.append(f"• {label}: `{p}` — كتل حقيقية: {r['real']}")
        verdict = (
            f"✅ **يقرأ من داخل الأرشيف** (إجمالي السجلات الحقيقية: {total_real})"
            if total_real > 0
            else "❌ **لا يقرأ من داخل الأرشيف** — يرى إشعار النسخة فقط أو لا شيء. "
                 "أرسل ملف `.db` للقناة أو اضبط `ARCHIVE_DB_PATH`."
        )
        return verdict + "\n\n" + "\n".join(L)

    def search(self, query: str, limit: int = 8) -> Dict[str, Any]:
        kws, overview, wants_ai = parse_query(query)
        hits: List[Dict[str, Any]] = []
        stats: List[Tuple[str, int, Dict]] = []
        backup, real = None, 0

        for p in (self.db_path, BACKUP_DB):
            if p and os.path.exists(p):
                r = self._read_db(p, kws)
                hits += r["hits"]; stats += r["stats"]; real += r["real"]; backup = backup or r["backup"]
        for p in (self.txt_path, BACKUP_TXT):
            if p and os.path.exists(p):
                r = self._read_txt(p, kws)
                hits += r["hits"]; real += r["real"]; backup = backup or r["backup"]

        seen, uniq = set(), []
        for h in hits:
            if h["_k"] and h["_k"] not in seen:
                seen.add(h["_k"])
                uniq.append(h)
        uniq.sort(key=lambda h: h["score"], reverse=True)  # مستقر: الأحدث أولاً عند التساوي
        if kws and uniq and uniq[0]["score"] >= 2:
            uniq = [h for h in uniq if h["score"] >= 2]
        return {
            "hits": uniq[:limit], "stats": stats, "backup": backup, "real": real,
            "overview": overview, "keywords": kws, "wants_ai": wants_ai,
        }


def render_archive(res: Dict[str, Any], query: str) -> Tuple[str, bool]:
    """تنسيق محلي مجاني بالكامل (بدون أي ذكاء اصطناعي). يعيد (النص، هل يوجد محتوى مفيد)."""
    L = [f"📁 **نتائج الأرشيف:** {esc(query[:80])}"]
    if res["keywords"]:
        L.append("🔎 الكلمات: " + esc(" ، ".join(res["keywords"])))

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
            meta = f" — {esc(h['source'])}" + (f" ({h['date']})" if h["date"] else "")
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
        L.append("\nلم يتم العثور على سجلات مطابقة في الأرشيف.")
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


# ======================= Cloudflare (اختياري، استدعاء واحد كحد أقصى) =======================
class CloudflareAIClient:
    def __init__(self, account_id: str, token: str, model: str, state: StateManager):
        self.account_id, self.token, self.model, self.state = account_id, token, model, state

    @property
    def configured(self) -> bool:
        return bool(self.account_id and self.token and self.model)

    async def summarize(self, query: str, hits: List[Dict[str, Any]], ext: Optional[Dict[str, Any]]) -> Optional[str]:
        if not (USE_CF_FORMAT and self.configured):
            return None
        arch = "\n".join(f"- [{h['source']}] {h['text'][:350]}" for h in hits[:8]) or "لا يوجد."
        ext_txt = (ext or {}).get("text", "")[:1800] or "لم يُنفّذ بحث خارجي."
        system = (
            "أنت منسق إجابات عربي دقيق. رتب المعطيات في نقاط أو جدول Markdown حسب الحاجة. "
            "اعتمد فقط على المعطيات، لا تختلق أرقاماً أو وقائع، ميّز بين الأرشيف والبحث الخارجي، وحافظ على الروابط."
        )
        user = f"السؤال: {query}\n\nالأرشيف:\n{arch}\n\nالبحث الخارجي:\n{ext_txt}"
        est = max(120, int((len(system) + len(user)) // 4 * 0.6) + 300)
        if not self.state.can_use_cloudflare(est):
            return None
        url = f"https://api.cloudflare.com/client/v4/accounts/{self.account_id}/ai/run/{self.model}"
        try:
            async with httpx.AsyncClient(timeout=35.0) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {self.token}"},
                    json={
                        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                        "temperature": 0.2, "max_tokens": 700,
                    },
                )
            if resp.status_code != 200:
                logger.warning("Cloudflare %s: %s", resp.status_code, resp.text[:200])
                return None
            result = resp.json().get("result", {}) or {}
            txt = (result.get("response") or "").strip() if isinstance(result.get("response"), str) else ""
            if not txt and isinstance(result.get("choices"), list) and result["choices"]:
                txt = (result["choices"][0].get("message", {}).get("content") or "").strip()
            if txt:
                self.state.record_cloudflare_usage(est)
            return txt or None
        except Exception as exc:
            logger.warning("Cloudflare error: %s", exc)
            return None


# ======================= Gemini (مع كاش وإيقاف مبكر) =======================
class GeminiResearchClient:
    def __init__(self, api_key: str, model: str, state: StateManager):
        self.api_key, self.model, self.state = api_key, model, state
        self.models = list(dict.fromkeys(m for m in [model] + GEMINI_FALLBACK_MODELS if m))

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.models)

    async def search_external(self, query: str) -> Dict[str, Any]:
        def fail(msg: str) -> Dict[str, Any]:
            return {"ok": False, "error": msg, "text": "", "sources": []}

        key = norm(query)[:300]
        cached = self.state.get_ext_cache(key)
        if cached:
            cached["cached"] = True
            return cached
        if not self.configured:
            return fail("مفتاح GEMINI_API_KEY غير مضبوط.")
        if not self.state.can_use_gemini():
            return fail("تم بلوغ حد حصة Gemini في عدّاد البوت.")

        prompt = f"ابحث بدقة وأجب عن الاستفهام التالي مع ذكر المصادر والروابط وتجنب التخمين:\n{query}"
        last = "تعذر إتمام البحث الخارجي."
        try:
            async with httpx.AsyncClient(timeout=40.0) as client:
                for model in self.models:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self.api_key}"
                    body = {
                        "contents": [{"parts": [{"text": prompt}]}],
                        "tools": [{"google_search": {}}],
                        "generationConfig": {"temperature": 0.2},
                    }
                    resp = await client.post(url, json=body)
                    if resp.status_code in (400, 403) and "google_search" in resp.text.lower():
                        body.pop("tools")
                        resp = await client.post(url, json=body)
                    if resp.status_code == 404:
                        last = "الموديل غير موجود (404). تحقق من GEMINI_MODEL."
                        continue
                    if resp.status_code != 200:
                        # 429/5xx/مفتاح خاطئ: لا فائدة من تجربة موديلات أخرى وإهدار الحصة
                        return fail(f"تعذر البحث الخارجي (رمز الحالة: {resp.status_code}).")
                    self.state.record_gemini_usage()
                    cands = resp.json().get("candidates") or []
                    if not cands:
                        last = "لم يُرجع Gemini نتائج."
                        continue
                    parts = (cands[0].get("content") or {}).get("parts") or []
                    text = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text")).strip()
                    sources: List[Dict[str, str]] = []
                    for ch in (cands[0].get("groundingMetadata") or {}).get("groundingChunks") or []:
                        w = (ch or {}).get("web") or {}
                        uri = (w.get("uri") or "").strip()
                        if uri and all(s["url"] != uri for s in sources):
                            sources.append({"title": (w.get("title") or "مصدر ويب").strip(), "url": uri})
                    if text:
                        self.state.save_ext_cache(key, text, sources)
                        return {"ok": True, "error": "", "text": text, "sources": sources}
                    last = "النص المُرجع فارغ."
        except Exception as exc:
            logger.warning("Gemini exception: %s", exc)
            return fail(f"خطأ أثناء الاتصال بـ Gemini: {exc}")
        return fail(last)


def render_external(ext: Dict[str, Any]) -> str:
    out = "🌐 **نتائج البحث الخارجي:**" + (" _(من الكاش)_" if ext.get("cached") else "") + "\n" + ext["text"]
    srcs = ext.get("sources") or []
    if srcs:
        out += "\n\n🔗 **المصادر:**\n" + "\n".join(f"• [{s['title']}]({s['url']})" for s in srcs[:6])
    return out


# ======================= المعالجات =======================
class BotHandlers:
    def __init__(self, state: StateManager, archive: ArchiveReader, cf: CloudflareAIClient, gem: GeminiResearchClient):
        self.state, self.archive, self.cf, self.gemini = state, archive, cf, gem

    @staticmethod
    def _authorized(update: Update) -> bool:
        if not ALLOWED_CHAT_IDS:
            return True
        chat = update.effective_chat
        return bool(chat and chat.id in ALLOWED_CHAT_IDS)

    @staticmethod
    async def _reply(msg, text: str, markup: Optional[InlineKeyboardMarkup] = None) -> None:
        parts = split_telegram_message(text)
        for i, part in enumerate(parts):
            m = markup if i == len(parts) - 1 else None
            try:
                await msg.reply_text(part, parse_mode=ParseMode.MARKDOWN, reply_markup=m, disable_web_page_preview=True)
            except Exception:
                await msg.reply_text(part, reply_markup=m, disable_web_page_preview=True)

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        await self._reply(
            update.effective_message,
            "🤖 **مساعد أرشيف السكرتير**\n\n"
            "• أي سؤال عادي: يُبحث داخل الأرشيف كاملاً (بدون استهلاك أي حصة).\n"
            "• `ملخص` / `آخر` / `إحصائيات`: نظرة شاملة على الأرشيف.\n"
            "• `بحث: ...` أو `/web ...`: بحث خارجي عبر Gemini (مع كاش).\n"
            "• أضف كلمة `لخص` أو `حلل` لتنسيق ذكي (إن فُعّل `USE_CF_FORMAT=1`).\n"
            "• أرسل ملف النسخة الاحتياطية (.db/.txt) هنا في المحادثة (أو حوّله من القناة) ليُستورد فوراً.\n\n"
            "الأوامر: `/status` ، `/web <سؤال>`",
        )

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        q = self.state.get_quota_summary()
        has_db = os.path.exists(BACKUP_DB)
        await self._reply(
            update.effective_message,
            "📈 **الحصة والاستخدام**\n\n"
            f"• اليوم (UTC): {q['day']}\n"
            f"• Cloudflare: {q['cf_calls']} طلب — {q['cf_neurons']}/{CF_DAILY_NEURON_LIMIT} Neuron (التنسيق الذكي: {'مفعّل' if USE_CF_FORMAT else 'مغلق'})\n"
            f"• Gemini اليوم: {q['gem_day']}/{GEMINI_DAILY_REQ_LIMIT} | الشهر: {q['gem_month']}/{GEMINI_MONTHLY_REQ_LIMIT}\n"
            f"• نسخة أرشيف مستوردة: {'نعم' if has_db else 'لا'}",
        )

    async def cmd_diag(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        extra = f"\n• ARCHIVE_CHANNEL_ID: `{ARCHIVE_CHANNEL_ID}`" if ARCHIVE_CHANNEL_ID is not None else "\n• ⚠️ ARCHIVE_CHANNEL_ID غير مضبوط"
        await self._reply(update.effective_message, self.archive.diagnose() + extra)

    async def cmd_web(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        query = " ".join(context.args).strip()
        if not query:
            await self._reply(update.effective_message, "اكتب السؤال بعد الأمر، مثال:\n/web آخر أسعار الذهب")
            return
        await self._process(update, query, force_external=True)

    async def handle_channel_post(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        post = update.channel_post or update.edited_channel_post
        if not post or not post.chat:
            return
        if ARCHIVE_CHANNEL_ID is not None and post.chat.id != ARCHIVE_CHANNEL_ID:
            return
        src = post.chat.title or str(post.chat.id)
        content = (post.text or post.caption or "").strip()
        if content:
            dt = post.date.strftime("%Y-%m-%d %H:%M") if post.date else ""
            self.archive.ingest_channel_message(src, post.message_id, dt, content)

        doc = post.document
        if doc and (doc.file_name or "").lower().endswith(IMPORT_EXT):
            msg = await self._import_document(doc)
            logger.info("channel file: %s", msg)
            if msg.startswith("✅"):
                for cid in ALLOWED_CHAT_IDS:
                    try:
                        await context.bot.send_message(cid, msg)
                    except Exception:
                        pass

    async def _import_document(self, doc) -> str:
        name = doc.file_name or ""
        if not name.lower().endswith(IMPORT_EXT):
            return f"⚠️ نوع الملف غير مدعوم: {name} (المدعوم: db, sqlite, txt)"
        if (doc.file_size or 0) > MAX_DOWNLOAD:
            return "⚠️ الملف أكبر من 20MB (حد تنزيل البوتات)."
        tmp = os.path.join(IMPORT_DIR, f"tmp_{uuid.uuid4().hex[:8]}")
        try:
            f = await doc.get_file()
            await f.download_to_drive(custom_path=tmp)
            kind = self.archive.import_file(tmp, name)
            if kind in ("db", "txt"):
                return f"✅ تم استيراد نسخة الأرشيف: {name}"
            return f"⚠️ الملف غير صالح ({kind}): {name}"
        except Exception as exc:
            logger.warning("import failed: %s", exc)
            return f"⚠️ فشل الاستيراد: {exc}"
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    async def restore_from_pinned(self, bot) -> str:
        """يستعيد آخر نسخة احتياطية من الرسالة المثبتة في قناة الأرشيف (تنجو من إعادة تشغيل Render)."""
        if ARCHIVE_CHANNEL_ID is None:
            return "⚠️ ARCHIVE_CHANNEL_ID غير مضبوط في Environment."
        try:
            chat = await bot.get_chat(ARCHIVE_CHANNEL_ID)
        except Exception as exc:
            return f"⚠️ تعذر الوصول للقناة (تأكد أن البوت مشرف فيها): {exc}"
        pm = getattr(chat, "pinned_message", None)
        doc = getattr(pm, "document", None) if pm else None
        if not doc:
            return "⚠️ لا توجد رسالة مثبتة تحتوي ملف نسخة احتياطية في القناة. ثبّت آخر ملف .db ثم أرسل /restore"
        return await self._import_document(doc)

    async def on_start(self, app: Application) -> None:
        if os.path.exists(BACKUP_DB) or os.path.exists(BACKUP_TXT):
            return
        logger.info("restore on start: %s", await self.restore_from_pinned(app.bot))

    async def handle_document(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """استيراد ملف أرشيف يُرسل (أو يُحوَّل) مباشرة إلى البوت في المحادثة الخاصة."""
        if not self._authorized(update):
            return
        msg = update.effective_message
        if not msg or not msg.document:
            return
        result = await self._import_document(msg.document)
        if BACKUP_MARK in norm(msg.caption or "") and result.startswith("✅"):
            logger.info("auto backup imported silently: %s", msg.document.file_name)
            return  # النسخ التلقائية من السكرتير: بدون رد حتى لا تزعجك المحادثة
        await self._reply(msg, result)

    async def cmd_restore(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        await self._reply(update.effective_message, await self.restore_from_pinned(context.bot))

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        msg = update.effective_message
        if not msg or not msg.text:
            return
        force, query = parse_force_search_query(msg.text)
        if not query:
            await self._reply(msg, "اكتب سؤالك أو موضوع البحث بعد كلمة `بحث:`.")
            return
        await self._process(update, query, force_external=force)

    async def _external_text(self, query: str, res: Dict[str, Any], local_text: str, found: bool) -> str:
        ext = await self.gemini.search_external(query)
        if not ext.get("ok"):
            return f"⚠️ {esc(ext.get('error') or 'تعذر البحث الخارجي.')}\n\n{local_text}"
        ai = await self.cf.summarize(query, res["hits"], ext)
        if ai:
            return ai
        return render_external(ext) + (("\n\n---\n" + local_text) if res["hits"] else "")

    async def _process(self, update: Update, query: str, force_external: bool) -> None:
        msg = update.effective_message
        chat_id = update.effective_chat.id if update.effective_chat else 0
        try:
            await update.effective_chat.send_action(ChatAction.TYPING)
        except Exception:
            pass

        res = self.archive.search(query)
        local_text, found = render_archive(res, query)

        if force_external:
            await self._reply(msg, await self._external_text(query, res, local_text, found))
            return

        if found:
            if res["wants_ai"] and res["hits"]:
                ai = await self.cf.summarize(query, res["hits"], None)
                if ai:
                    local_text = ai
            await self._reply(msg, local_text + "\n\n💡 للبحث الخارجي: `/web " + esc(query[:60]) + "`")
            return

        token = uuid.uuid4().hex[:12]
        self.state.save_pending(token, chat_id, query)
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ ابحث خارجياً", callback_data=f"ext_yes:{token}"),
            InlineKeyboardButton("❌ لا", callback_data=f"ext_no:{token}"),
        ]])
        await self._reply(msg, local_text + "\n\nهل تريد بحثاً خارجياً عبر Gemini؟", kb)

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        cq = update.callback_query
        if not cq or not cq.data:
            return
        await cq.answer()
        chat_id = cq.message.chat.id if cq.message and cq.message.chat else 0
        action, _, token = cq.data.partition(":")
        try:
            await cq.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass

        if action == "ext_no":
            self.state.pop_pending(token, chat_id)
            await cq.message.reply_text("تم الاكتفاء بالأرشيف.")
            return
        if action == "ext_yes":
            query = self.state.pop_pending(token, chat_id)
            if not query:
                await cq.message.reply_text("انتهت صلاحية الطلب. أرسل سؤالك مجدداً أو ابدأه بـ `بحث:`.")
                return
            try:
                await cq.message.chat.send_action(ChatAction.TYPING)
            except Exception:
                pass
            res = self.archive.search(query)
            local_text, found = render_archive(res, query)
            await self._reply(cq.message, await self._external_text(query, res, local_text, found))


def build_application() -> Application:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN غير مضبوط.")
    state = StateManager(STATE_DB_PATH)
    archive = ArchiveReader(ARCHIVE_DB_PATH, ARCHIVE_TXT_PATH)
    cf = CloudflareAIClient(CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_AI_TOKEN, CLOUDFLARE_AI_MODEL, state)
    gem = GeminiResearchClient(GEMINI_API_KEY, GEMINI_MODEL, state)
    h = BotHandlers(state, archive, cf, gem)

    app = Application.builder().token(TELEGRAM_BOT_TOKEN).post_init(h.on_start).build()
    app.add_handler(CommandHandler("start", h.cmd_start))
    app.add_handler(CommandHandler("status", h.cmd_status))
    app.add_handler(CommandHandler("web", h.cmd_web))
    app.add_handler(CommandHandler("diag", h.cmd_diag))
    app.add_handler(CommandHandler("restore", h.cmd_restore))
    app.add_handler(MessageHandler(
        filters.UpdateType.CHANNEL_POST | filters.UpdateType.EDITED_CHANNEL_POST, h.handle_channel_post
    ))
    app.add_handler(MessageHandler(filters.Document.ALL & filters.ChatType.PRIVATE, h.handle_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, h.handle_message))
    app.add_handler(CallbackQueryHandler(h.handle_callback))
    app.add_error_handler(on_error)
    return app


class _Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok")

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


def start_health_server(port: int) -> None:
    """منفذ صحة بسيط: يجعل Render يعتبر النشر ناجحاً فيوقف النسخة القديمة (يحل Conflict) ويقبل ping من UptimeRobot."""
    try:
        srv = HTTPServer(("0.0.0.0", port), _Health)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        logger.info("health server on port %s", port)
    except Exception as exc:
        logger.warning("health server failed: %s", exc)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.warning("handler error: %s", context.error)


def main() -> None:
    if not TELEGRAM_BOT_TOKEN:
        logger.error("TELEGRAM_BOT_TOKEN is missing.")
        raise SystemExit(1)
    logger.info("VERSION v2-diag loaded")
    app = build_application()
    webhook_url = os.getenv("WEBHOOK_URL", "").strip()
    port = int(os.getenv("PORT", "10000"))
    if webhook_url:
        app.run_webhook(
            listen="0.0.0.0", port=port, url_path=TELEGRAM_BOT_TOKEN,
            webhook_url=f"{webhook_url.rstrip('/')}/{TELEGRAM_BOT_TOKEN}", drop_pending_updates=True,
        )
    else:
        start_health_server(port)
        app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()