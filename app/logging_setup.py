"""تهيئة السجلات مع حجب الأسرار.

كل سطر سجل يمرّ عبر مرشّح يحجب:
- توكن تيليجرام (شكل ``123456:ABC...``) وروابط ``api.telegram.org/bot...``.
- أي قيمة سرية حقيقية عُرفت عند التشغيل (التوكن، مفاتيح الذكاء الاصطناعي،
  جلسة Telethon، كلمة سر ``DATABASE_URL`` إن وُجدت) حتى لو ظهرت داخل رسالة.
- أنماط شائعة: ``Bearer ...`` و ``token=...`` و ``user:pass@host``.

الهدف: لا يتسرب أي مفتاح إلى سجلات Render أو إلى ملف سجل.
"""

from __future__ import annotations

import logging
import re
from typing import Iterable, List, Sequence

REDACTED = "<REDACTED>"

# توكن تيليجرام: أرقام ثم نقطتان ثم 35 محرفاً
_TOKEN_RE = re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b")
# رابط البوت الكامل
_BOT_URL_RE = re.compile(r"(api\.telegram\.org/bot)[^/\s\"']+")
# بيانات دخول داخل رابط
_URL_CRED_RE = re.compile(r"://[^/\s:@]+:[^/\s@]+@")
# Bearer token
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]+")
# مفتاح = قيمة أو مفتاح: قيمة
_KEY_VALUE_RE = re.compile(
    r"(?i)\b(token|api[_-]?key|secret|password|passwd|authorization|session)\b"
    r"(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
)


class RedactFilter(logging.Filter):
    """يحجب الأسرار من نص السجل قبل كتابته."""

    def __init__(self, secrets: Sequence[str] = ()) -> None:
        super().__init__()
        # الأطول أولاً حتى لا يبقى جزء من سر أطول بعد حجب سر أقصر
        self._secrets: List[str] = sorted(
            {s for s in secrets if s and len(s) >= 8}, key=len, reverse=True
        )

    def scrub(self, text: str) -> str:
        """يعيد النص بعد حجب كل سر معروف وكل نمط حساس."""
        if not text:
            return text
        for secret in self._secrets:
            if secret in text:
                text = text.replace(secret, REDACTED)
        text = _TOKEN_RE.sub(REDACTED, text)
        text = _BOT_URL_RE.sub(r"\1" + REDACTED, text)
        text = _URL_CRED_RE.sub("://" + REDACTED + "@", text)
        text = _BEARER_RE.sub("Bearer " + REDACTED, text)
        text = _KEY_VALUE_RE.sub(lambda m: m.group(1) + m.group(2) + REDACTED, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - سجل معطوب لا يجب أن يُسقط العملية
            return True
        cleaned = self.scrub(message)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        if record.exc_info:
            # نص الاستثناء يُحجب أيضاً (قد يحمل التوكن في رسالة خطأ HTTP)
            record.exc_text = self.scrub(logging.Formatter().formatException(record.exc_info))
        return True


def sensitive_values(settings: object) -> List[str]:
    """يجمع القيم السرية من كائن الإعدادات لحجبها في السجلات."""
    names = (
        "telegram_bot_token",
        "telegram_api_hash",
        "telegram_string_session",
        "gemini_api_key",
        "cloudflare_ai_token",
    )
    values: List[str] = []
    for name in names:
        value = getattr(settings, name, "") or ""
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    database_url = getattr(settings, "database_url", "") or ""
    if database_url:
        # نحجب كلمة السر وحدها أيضاً، لا الرابط كاملاً
        parts = database_url.split("://", 1)
        if len(parts) == 2 and "@" in parts[1]:
            cred = parts[1].split("@", 1)[0]
            if ":" in cred:
                password = cred.split(":", 1)[1]
                if password:
                    values.append(password)
    return values


def build_filter(secrets: Iterable[str] = ()) -> RedactFilter:
    """ينشئ المرشّح (يُستخدم في الاختبارات أيضاً)."""
    return RedactFilter(list(secrets))


def configure_logging(level: int = logging.INFO, secrets: Iterable[str] = ()) -> RedactFilter:
    """يهيّئ السجلات ويحجب الأسرار ويخفض ضجيج HTTP."""
    redactor = RedactFilter(list(secrets))
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
        )
        root.addHandler(handler)
    for handler in root.handlers:
        if not any(isinstance(item, RedactFilter) for item in handler.filters):
            handler.addFilter(redactor)
    # هذه المكتبات تطبع الروابط الكاملة (وفيها التوكن) عند مستوى INFO/DEBUG
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("telegram.ext.Application").setLevel(logging.INFO)
    return redactor


__all__ = ["RedactFilter", "REDACTED", "build_filter", "configure_logging", "sensitive_values"]
