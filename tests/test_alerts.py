"""اختبارات تنبيهات الأخطاء: الهدف، الحد، ومنع تسريب الأسرار."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

from app.alerts import (
    AlertLimiter,
    alert_target,
    build_alert,
    configure,
    limiter,
    send_alert,
)
from app.config import Settings


class FakeBot:
    """بديل تيليجرام يسجّل الرسائل، ويمكن أن يفشل عند الطلب."""

    def __init__(self, fail: bool = False) -> None:
        self.messages: List[Dict[str, Any]] = []
        self.fail = fail

    async def send_message(self, **kwargs: Any) -> None:
        if self.fail:
            raise RuntimeError("network down")
        self.messages.append(kwargs)


def _settings(settings: Settings, **changes: object) -> Settings:
    base = dict(allowed_chat_ids=frozenset({42}), alert_chat_id=None)
    base.update(changes)
    return settings.replace(**base)


def test_limiter_cools_down_between_alerts() -> None:
    """لا تنبيهين متتاليين داخل الحد الزمني."""
    gate = AlertLimiter(min_seconds=60, dedupe_seconds=600)
    assert gate.allow("A@x", now=1000) is True
    assert gate.allow("B@y", now=1030) is False  # داخل المهلة العامة
    assert gate.allow("B@y", now=1100) is True


def test_limiter_dedupes_same_error() -> None:
    """نفس الخطأ لا يتكرر داخل نافذة المنع."""
    gate = AlertLimiter(min_seconds=0, dedupe_seconds=600)
    assert gate.allow("A@x", now=1000) is True
    assert gate.allow("A@x", now=1200) is False
    assert gate.allow("A@x", now=1700) is True


def test_alert_target_prefers_explicit_chat(settings: Settings) -> None:
    """ALERT_CHAT_ID أولاً، ثم أول محادثة مسموحة."""
    assert alert_target(_settings(settings, alert_chat_id=-1009)) == -1009
    assert alert_target(_settings(settings)) == 42
    assert alert_target(settings.replace(allowed_chat_ids=frozenset())) is None


def test_alert_body_has_no_secret_or_user_text(settings: Settings) -> None:
    """جسم التنبيه: نوع الخطأ وموضعه فقط."""
    local = settings.replace(
        telegram_bot_token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ012345678",
        gemini_api_key="very-secret-key",
    )
    error = ValueError("رسالة المستخدم الكاملة هنا 123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ012345678")
    fingerprint, text = build_alert(error, where="MessageHandler")
    assert "ValueError" in text
    assert "رسالة المستخدم" not in text
    assert "ABCDEFGHIJKLMNOPQRSTUVWXYZ" not in text
    assert "very-secret-key" not in text
    assert "📄" not in text
    assert fingerprint.startswith("ValueError@")


def test_send_alert_once_then_rate_limited(settings: Settings) -> None:
    """التنبيه يُرسل مرة واحدة، والتالي يُكبت."""
    limiter().reset()
    local = _settings(settings, alert_min_seconds=600, alert_dedupe_seconds=600)
    bot = FakeBot()
    first = asyncio.run(send_alert(bot, local, RuntimeError("boom"), where="handler"))
    second = asyncio.run(send_alert(bot, local, RuntimeError("boom"), where="handler"))
    assert first is True
    assert second is False
    assert len(bot.messages) == 1
    assert bot.messages[0]["chat_id"] == 42
    assert "RuntimeError" in bot.messages[0]["text"]


def test_send_alert_disabled_without_target(settings: Settings) -> None:
    """بلا محادثة تنبيه لا يحدث أي إرسال."""
    limiter().reset()
    local = settings.replace(allowed_chat_ids=frozenset(), alert_chat_id=None)
    assert asyncio.run(send_alert(FakeBot(), local, RuntimeError("x"))) is False


def test_send_alert_survives_telegram_failure(settings: Settings) -> None:
    """فشل تيليجرام لا يرفع استثناء."""
    limiter().reset()
    local = _settings(settings, alert_min_seconds=0)
    assert asyncio.run(send_alert(FakeBot(fail=True), local, RuntimeError("x"))) is False


def test_configure_rebuilds_on_new_limits(settings: Settings) -> None:
    """تغيير الحدود يعيد ضبط البوابة بدل الاحتفاظ بالقديمة."""
    gate = configure(10, 20)
    assert (gate.min_seconds, gate.dedupe_seconds) == (10, 20)
    gate2 = configure(30, 40)
    assert (gate2.min_seconds, gate2.dedupe_seconds) == (30, 40)


def test_on_error_handler_sends_redacted_alert(settings: Settings) -> None:
    """مسار الإنتاج: معالج الأخطاء يرسل تنبيهاً بلا أسرار."""
    from types import SimpleNamespace

    from app import app as app_module

    limiter().reset()
    local = _settings(settings, alert_min_seconds=0)
    bot = FakeBot()
    context = SimpleNamespace(
        error=ValueError("نص رسالة المستخدم كامل"),
        application=SimpleNamespace(bot=bot, bot_data={"services": SimpleNamespace(settings=local)}),
    )
    asyncio.run(app_module.on_error(object(), context))  # type: ignore[arg-type]
    assert len(bot.messages) == 1
    text = bot.messages[0]["text"]
    assert "ValueError" in text
    assert "نص رسالة المستخدم" not in text
