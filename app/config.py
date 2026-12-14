"""إعدادات البوت المقروءة من متغيرات البيئة.

أسماء المتغيرات بقيت كما هي تماماً حتى لا يتغيّر إعداد الاستضافة الحالي.
لا يُطبع أي مفتاح أو توكن في أي سجل: القيم الحساسة تُقرأ هنا فقط وتُمرَّر
إلى العملاء، ولا تظهر في ``repr`` الخاص بكائن الإعدادات.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from typing import FrozenSet, Mapping, Optional, Tuple

IMPORT_EXT: Tuple[str, ...] = (".db", ".sqlite", ".sqlite3", ".txt", ".zip")
MAX_DOWNLOAD = 19 * 1024 * 1024  # حد تيليجرام لتنزيل الملفات = 20MB


def _text(env: Mapping[str, str], name: str, default: str = "") -> str:
    """يقرأ نصاً من البيئة بعد إزالة الفراغات."""
    return (env.get(name) or default).strip()


def _number(env: Mapping[str, str], name: str, default: int) -> int:
    """يقرأ عدداً صحيحاً، ويعيد الافتراضي عند أي قيمة غير صالحة."""
    raw = (env.get(name) or "").strip()
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _ratio(env: Mapping[str, str], name: str, default: float) -> float:
    """يقرأ نسبة عشرية بين 0 و1، ويعيد الافتراضي عند أي قيمة غير صالحة."""
    raw = (env.get(name) or "").strip()
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return min(1.0, max(0.0, value))


def _flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    """يقرأ مفتاح تشغيل/إيقاف بصيغة ``1`` أو ``0``."""
    raw = (env.get(name) or "").strip()
    if raw == "":
        return default
    return raw == "1"


def _items(env: Mapping[str, str], name: str, default: str) -> Tuple[str, ...]:
    """يقرأ قائمة مفصولة بفواصل ويحذف الفراغات والتكرار."""
    raw = (env.get(name) or default).strip()
    seen: list[str] = []
    for part in raw.split(","):
        item = part.strip()
        if item and item not in seen:
            seen.append(item)
    return tuple(seen)


def _chat_ids(env: Mapping[str, str], name: str) -> FrozenSet[int]:
    """يقرأ معرّفات محادثات مسموحة (أرقام فقط، مع دعم القيم السالبة)."""
    out = set()
    for part in (env.get(name) or "").split(","):
        value = part.strip()
        if value.lstrip("-").isdigit():
            out.add(int(value))
    return frozenset(out)


def _optional_id(env: Mapping[str, str], name: str) -> Optional[int]:
    """يقرأ معرّف قناة اختيارياً."""
    value = (env.get(name) or "").strip()
    return int(value) if value.lstrip("-").isdigit() else None


@dataclass(frozen=True)
class Settings:
    """كل ما يحتاجه البوت من إعدادات، بقيم افتراضية آمنة.

    المفاتيح الحساسة مخفية من ``repr`` حتى لا تتسرب في السجلات عند طباعة
    كائن الإعدادات أثناء التشخيص.
    """

    telegram_bot_token: str = field(default="", repr=False)
    gemini_api_key: str = field(default="", repr=False)
    cloudflare_ai_token: str = field(default="", repr=False)

    allowed_chat_ids: FrozenSet[int] = frozenset()
    # من يحق له تسجيل النتائج (/result). فارغ = نفس صلاحية ALLOWED_CHAT_ID
    admin_user_ids: FrozenSet[int] = frozenset()
    # أين تُرسل تنبيهات الأخطاء؟ فارغ = أول محادثة في ALLOWED_CHAT_ID
    alert_chat_id: Optional[int] = None
    # حد زمني بين تنبيهين (ثانية)، ونافذة منع تكرار نفس الخطأ
    alert_min_seconds: int = 300
    alert_dedupe_seconds: int = 3600
    archive_channel_id: Optional[int] = None
    # قنوات التوقعات (منشورات + صور) التي يقرأ منها البوت مباشرة
    source_channel_ids: FrozenSet[int] = frozenset()
    # أسماء قنوات عامة (username) لسحب منشوراتها عبر t.me/s (بدون اشراف)
    channel_usernames: Tuple[str, ...] = ()
    # Telethon (userbot) لقراءة القنوات مباشرة (بما فيها الخاصة)
    telegram_api_id: int = 0
    telegram_api_hash: str = ""
    telegram_string_session: str = ""
    # فاصل (دقائق) للسحب التلقائي (0 = معطل، يدوي فقط)
    pull_interval_minutes: int = 0
    # فاصل (ساعات) للنسخ الاحتياطي (0 = معطل)
    backup_interval_hours: int = 6
    # نسخة أخيرة عند الإيقاف/النشر قبل أن يمسح Render القرص
    backup_on_shutdown: bool = True

    archive_db_path: str = "secretary.db"
    archive_txt_path: str = "archive_dump.txt"
    state_db_path: str = "bot_state.db"
    import_dir: str = "archive_import"
    scan_limit: int = 5000

    use_cf_format: bool = True
    archive_web_auto: bool = True
    web_search_enabled: bool = True
    web_result_limit: int = 6
    # استعادة النسخة المثبتة في قناة الأرشيف عند كل تشغيل
    archive_auto_restore: bool = True
    cf_daily_neuron_limit: int = 10000
    # حد Gemini المجاني الحقيقي: 20 طلباً يومياً لكل موديل
    gemini_daily_req_limit: int = 20
    gemini_monthly_req_limit: int = 500
    ext_cache_ttl: int = 6 * 3600
    analysis_cache_ttl: int = 2 * 3600
    pending_ttl: int = 900

    gemini_model: str = "gemini-4-hydrogen"
    gemini_fallback_models: Tuple[str, ...] = ("gemini-3.8-flash", "gemini-3.5-flash-lite")
    cloudflare_account_id: str = ""
    # llama أولاً: يرد نصاً مباشراً، أما موديلات التفكير فترد أحياناً بحقل reasoning
    cloudflare_ai_model: str = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
    cloudflare_vision_model: str = "@cf/moondream/moondream3.1-9B-A2B"
    # ترتيب نماذج OCR: الأول أولاً، والتبديل عند الفشل المتكرر
    cloudflare_vision_models: Tuple[str, ...] = ()
    # حد يومي لعدد صور OCR (0 = بلا حد)
    ocr_daily_limit: int = 200
    # نسبة فشل تُنزل النموذج إلى آخر الترتيب (بعد 4 محاولات على الأقل)
    ocr_failure_threshold: float = 0.5
    # ترتيب قراءة الصور: auto = PaddleOCR محلياً ثم نماذج الرؤية عند الفراغ
    ocr_engine: str = "auto"
    ocr_paddle_lang: str = "arabic"
    ocr_paddle_threads: int = 1
    # أقل ذاكرة حرة (MB) قبل تحميل محرك OCR المحلي
    ocr_memory_min_mb: int = 450
    # طابور الصور المؤجلة: ميزانية زمنية للدورة (ثانية) وسقف لعدد الصفوف
    ocr_queue_budget_seconds: int = 240
    ocr_queue_limit: int = 200
    # إثراء JSON الصارم: حد يومي، عمر كاش، وعدد إعادات المحاولة
    enrich_daily_limit: int = 60
    enrich_cache_ttl: int = 6 * 3600
    enrich_retries: int = 1
    cloudflare_fallback_models: Tuple[str, ...] = (
        "@cf/meta/llama-4-scout-17b-16e-instruct",
        "@cf/openai/gpt-oss-20b",
        "@cf/zai-org/glm-4.7-flash",
    )

    port: int = 10000
    webhook_url: str = ""
    # إعادة المحاولة عند تعارض getUpdates (نسختان أثناء النشر)
    poll_conflict_retries: int = 12
    poll_conflict_delay: int = 15

    # ---- مسارات مشتقة تستخدمها الطبقات الأخرى ----
    @property
    def backup_db_path(self) -> str:
        """مسار قاعدة النسخة الاحتياطية المستوردة."""
        return os.path.join(self.import_dir, "latest_backup.db")

    @property
    def backup_txt_path(self) -> str:
        """مسار ملف النسخة النصية المستوردة."""
        return os.path.join(self.import_dir, "latest_backup.txt")

    @property
    def index_db_path(self) -> str:
        """مسار قاعدة فهرس FTS5 (ملف مستقل داخل مجلد قاعدة الحالة)."""
        parent = os.path.dirname(self.state_db_path) or "."
        return os.path.join(parent, "archive_index.db")

    @property
    def gemini_models(self) -> Tuple[str, ...]:
        """قائمة موديلات Gemini: الأساسي أولاً ثم البدائل بلا تكرار."""
        models = [self.gemini_model, *self.gemini_fallback_models]
        return tuple(dict.fromkeys(m for m in models if m))

    @property
    def vision_models(self) -> Tuple[str, ...]:
        """ترتيب نماذج OCR: القائمة الصريحة إن وُجدت، وإلا النموذج الأساسي."""
        models = list(self.cloudflare_vision_models) or [self.cloudflare_vision_model]
        return tuple(dict.fromkeys(m for m in models if m))

    @property
    def cloudflare_models(self) -> Tuple[str, ...]:
        """قائمة موديلات Cloudflare: الأساسي أولاً ثم البدائل بلا تكرار."""
        models = [self.cloudflare_ai_model, *self.cloudflare_fallback_models]
        return tuple(dict.fromkeys(m for m in models if m))

    def replace(self, **changes: object) -> "Settings":
        """نسخة معدّلة من الإعدادات (تُستخدم في الاختبارات)."""
        return replace(self, **changes)


def load_settings(environ: Optional[Mapping[str, str]] = None) -> Settings:
    """يبني :class:`Settings` من متغيرات البيئة أو من قاموس صريح."""
    env = os.environ if environ is None else environ
    return Settings(
        telegram_bot_token=_text(env, "TELEGRAM_BOT_TOKEN"),
        gemini_api_key=_text(env, "GEMINI_API_KEY"),
        cloudflare_ai_token=_text(env, "CLOUDFLARE_AI_TOKEN"),
        allowed_chat_ids=_chat_ids(env, "ALLOWED_CHAT_ID"),
        admin_user_ids=_chat_ids(env, "ADMIN_USER_ID"),
        alert_chat_id=_optional_id(env, "ALERT_CHAT_ID"),
        alert_min_seconds=max(0, _number(env, "ALERT_MIN_SECONDS", 300)),
        alert_dedupe_seconds=max(0, _number(env, "ALERT_DEDUPE_SECONDS", 3600)),
        archive_channel_id=_optional_id(env, "ARCHIVE_CHANNEL_ID"),
        source_channel_ids=_chat_ids(env, "SOURCE_CHANNEL_IDS"),
        channel_usernames=_items(env, "CHANNEL_USERNAMES", ""),
        telegram_api_id=int(_number(env, "TELEGRAM_API_ID", 0)),
        telegram_api_hash=(env.get("TELEGRAM_API_HASH") or "").strip(),
        telegram_string_session=(env.get("TELEGRAM_STRING_SESSION") or "").strip(),
        pull_interval_minutes=max(0, _number(env, "PULL_INTERVAL_MINUTES", 0)),
        backup_interval_hours=max(0, _number(env, "BACKUP_INTERVAL_HOURS", 6)),
        backup_on_shutdown=_flag(env, "BACKUP_ON_SHUTDOWN", True),
        archive_db_path=_text(env, "ARCHIVE_DB_PATH", "secretary.db"),
        archive_txt_path=_text(env, "ARCHIVE_TXT_PATH", "archive_dump.txt"),
        state_db_path=_text(env, "STATE_DB_PATH", "bot_state.db"),
        import_dir=_text(env, "ARCHIVE_IMPORT_DIR", "archive_import"),
        scan_limit=max(1, _number(env, "ARCHIVE_SCAN_LIMIT", 5000)),
        use_cf_format=_flag(env, "USE_CF_FORMAT", True),
        archive_web_auto=_flag(env, "ARCHIVE_WEB_AUTO", True),
        web_search_enabled=_flag(env, "WEB_SEARCH", True),
        web_result_limit=max(1, _number(env, "WEB_RESULT_LIMIT", 6)),
        archive_auto_restore=_flag(env, "ARCHIVE_AUTO_RESTORE", True),
        cf_daily_neuron_limit=_number(env, "CF_DAILY_NEURON_LIMIT", 10000),
        gemini_daily_req_limit=_number(env, "GEMINI_DAILY_REQ_LIMIT", 20),
        gemini_monthly_req_limit=_number(env, "GEMINI_MONTHLY_REQ_LIMIT", 500),
        ext_cache_ttl=_number(env, "EXT_CACHE_TTL", 6 * 3600),
        analysis_cache_ttl=_number(env, "ANALYSIS_CACHE_TTL", 2 * 3600),
        gemini_model=_text(env, "GEMINI_MODEL", "gemini-4-hydrogen"),
        gemini_fallback_models=_items(
            env, "GEMINI_FALLBACK_MODELS", "gemini-3.8-flash,gemini-3.5-flash-lite"
        ),
        cloudflare_account_id=_text(env, "CLOUDFLARE_ACCOUNT_ID"),
        cloudflare_ai_model=_text(
            env, "CLOUDFLARE_AI_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
        ),
        cloudflare_vision_model=_text(
            env, "CLOUDFLARE_VISION_MODEL", "@cf/moondream/moondream3.1-9B-A2B"
        ),
        cloudflare_vision_models=_items(env, "CLOUDFLARE_VISION_MODELS", ""),
        ocr_daily_limit=max(0, _number(env, "OCR_DAILY_LIMIT", 200)),
        ocr_failure_threshold=_ratio(env, "OCR_FAILURE_THRESHOLD", 0.5),
        ocr_engine=(_text(env, "OCR_ENGINE", "auto").lower() or "auto"),
        ocr_paddle_lang=_text(env, "OCR_PADDLE_LANG", "arabic") or "arabic",
        ocr_paddle_threads=max(1, _number(env, "OCR_PADDLE_THREADS", 1)),
        ocr_memory_min_mb=max(0, _number(env, "OCR_MEMORY_MIN_MB", 450)),
        ocr_queue_budget_seconds=max(0, _number(env, "OCR_QUEUE_BUDGET_SECONDS", 240)),
        ocr_queue_limit=max(1, _number(env, "OCR_QUEUE_LIMIT", 200)),
        enrich_daily_limit=max(0, _number(env, "ENRICH_DAILY_LIMIT", 60)),
        enrich_cache_ttl=max(0, _number(env, "ENRICH_CACHE_TTL", 6 * 3600)),
        enrich_retries=max(0, _number(env, "ENRICH_RETRIES", 1)),
        cloudflare_fallback_models=_items(
            env,
            "CLOUDFLARE_FALLBACK_MODELS",
            "@cf/meta/llama-4-scout-17b-16e-instruct,@cf/openai/gpt-oss-20b,@cf/zai-org/glm-4.7-flash",
        ),
        port=_number(env, "PORT", 10000),
        webhook_url=_text(env, "WEBHOOK_URL"),
        poll_conflict_retries=max(1, _number(env, "POLL_CONFLICT_RETRIES", 12)),
        poll_conflict_delay=max(1, _number(env, "POLL_CONFLICT_DELAY", 15)),
    )


settings = load_settings()
"""إعدادات العملية الحالية (تُقرأ عند الاستيراد)."""


def get_settings() -> Settings:
    """يعيد إعدادات العملية الحالية."""
    return settings
