"""تنبيهات أخطاء إلى تيليجرام، بلا أسرار وبلا فيضان.

- الهدف: ``ALERT_CHAT_ID`` وإن لم يُضبط فأول معرّف في ``ALLOWED_CHAT_ID``.
- الجسم يحتوي نوع الخطأ وموضعه في الكود والوقت فقط. **لا** نص استثناء
  كامل، ولا رسالة مستخدم، ولا توكن، ولا رابط.
- حد عام بين أي تنبيهين (``ALERT_MIN_SECONDS``)، ونافذة أطول لمنع تكرار
  نفس الخطأ (``ALERT_DEDUPE_SECONDS``).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass
class AlertLimiter:
    """بوابة زمنية للتنبيهات (في الذاكرة، تُصفّر عند إعادة التشغيل)."""

    min_seconds: int = 300
    dedupe_seconds: int = 3600
    last_sent: float = 0.0
    seen: Dict[str, float] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def allow(self, fingerprint: str, now: Optional[float] = None) -> bool:
        """هل يُسمح بإرسال تنبيه بهذه البصمة الآن؟"""
        moment = time.time() if now is None else now
        with self._lock:
            if self.min_seconds and moment - self.last_sent < self.min_seconds:
                return False
            previous = self.seen.get(fingerprint)
            if previous is not None and self.dedupe_seconds and (
                moment - previous < self.dedupe_seconds
            ):
                return False
            self.last_sent = moment
            self.seen[fingerprint] = moment
            # تنظيف البصمات القديمة حتى لا ينمو القاموس
            if len(self.seen) > 200:
                limit = moment - max(self.dedupe_seconds, 1)
                self.seen = {key: value for key, value in self.seen.items() if value >= limit}
            return True

    def reset(self) -> None:
        """يصفّر الحالة (للاختبارات وإعداد جديد)."""
        with self._lock:
            self.last_sent = 0.0
            self.seen.clear()


_LIMITER = AlertLimiter()


def limiter() -> AlertLimiter:
    """البوابة المشتركة للعملية الحالية."""
    return _LIMITER


def configure(min_seconds: int, dedupe_seconds: int) -> AlertLimiter:
    """يضبط حدود البوابة من الإعدادات (يتجاهل نفس القيم)."""
    global _LIMITER
    if (_LIMITER.min_seconds, _LIMITER.dedupe_seconds) != (min_seconds, dedupe_seconds):
        _LIMITER = AlertLimiter(min_seconds=min_seconds, dedupe_seconds=dedupe_seconds)
    return _LIMITER


def alert_target(settings: Any) -> Optional[int]:
    """محادثة التنبيه: ``ALERT_CHAT_ID`` أو أول محادثة مسموحة."""
    target = getattr(settings, "alert_chat_id", None)
    if target is not None:
        return int(target)
    allowed = getattr(settings, "allowed_chat_ids", frozenset()) or frozenset()
    if allowed:
        return int(sorted(allowed)[0])
    return None


def error_location(exc: BaseException) -> str:
    """آخر إطار في الكود وقع فيه الخطأ (أسماء كود فقط، بلا بيانات)."""
    try:
        frames = []
        tb = exc.__traceback__
        while tb is not None:
            frame = tb.tb_frame
            frames.append(f"{frame.f_globals.get('__name__', '?')}.{frame.f_code.co_name}")
            tb = tb.tb_next
        return frames[-1] if frames else "غير معروف"
    except Exception:  # noqa: BLE001 - وصف الخطأ لا يفشل
        return "غير معروف"


def build_alert(exc: BaseException, where: str = "") -> Tuple[str, str]:
    """يبني بصمة ونص تنبيه آمنين (بلا نص الاستثناء أو رسالة المستخدم)."""
    kind = type(exc).__name__
    location = error_location(exc) or where or "غير معروف"
    fingerprint = f"{kind}@{location}"
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    text = (
        "⚠️ **خطأ غير متوقع**\n"
        f"• النوع: `{kind}`\n"
        f"• الموضع: `{location}`\n"
        f"• الوقت: {stamp}\n"
        "التفاصيل الكاملة في سجلات Render."
    )
    return fingerprint, text


async def send_note(
    bot: Any, settings: Any, text: str, fingerprint: str = "note"
) -> bool:
    """يرسل رسالة تنبيه قصيرة (بلا أسرار) مع منع التكرار. لا يرفع استثناءً."""
    try:
        target = alert_target(settings)
        if target is None or bot is None or not text:
            return False
        gate = configure(
            int(getattr(settings, "alert_min_seconds", 300)),
            int(getattr(settings, "alert_dedupe_seconds", 3600)),
        )
        if not gate.allow(fingerprint):
            logger.info("تنبيه مكبوت: %s", fingerprint)
            return False
        await bot.send_message(chat_id=target, text=text)
        return True
    except Exception as exc:  # noqa: BLE001 - التنبيه لا يُسقط البوت
        logger.warning("تعذر إرسال التنبيه: %s", type(exc).__name__)
        return False


async def send_alert(bot: Any, settings: Any, exc: BaseException, where: str = "") -> bool:
    """يرسل تنبيهاً واحداً إن سُمح. لا يرفع استثناءً أبداً."""
    try:
        target = alert_target(settings)
        if target is None or bot is None:
            return False
        gate = configure(
            int(getattr(settings, "alert_min_seconds", 300)),
            int(getattr(settings, "alert_dedupe_seconds", 3600)),
        )
        fingerprint, text = build_alert(exc, where)
        if not gate.allow(fingerprint):
            logger.info("تنبيه مكبوت: %s", fingerprint)
            return False
        await bot.send_message(chat_id=target, text=text)
        logger.info("أُرسل تنبيه خطأ إلى %s: %s", target, fingerprint)
        return True
    except Exception as exc2:  # noqa: BLE001 - التنبيه نفسه لا يُسقط البوت
        logger.warning("تعذر إرسال تنبيه الخطأ: %s", type(exc2).__name__)
        return False


__all__ = [
    "AlertLimiter",
    "alert_target",
    "build_alert",
    "configure",
    "error_location",
    "limiter",
    "send_alert",
    "send_note",
]
