"""اختبارات إعادة المحاولة عند تعارض getUpdates أثناء النشر."""

from __future__ import annotations

from telegram.error import Conflict

from app import app as app_module


class _FakeApp:
    """تطبيق وهمي يفشل بعدد محاولات محدد ثم ينجح."""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0
        self.bot_data: dict = {}

    def run_polling(self, **kwargs: object) -> None:
        self.calls += 1
        if self.calls <= self.failures:
            raise Conflict("terminated by other getUpdates request")


def test_retries_after_conflict_then_succeeds(settings, monkeypatch):
    """التعارض المؤقت لا يُسقط العملية: ننتظر ثم ننجح."""
    fake = _FakeApp(failures=2)
    sleeps: list[int] = []
    monkeypatch.setattr(app_module, "build_application", lambda _s: fake)
    monkeypatch.setattr(app_module.time, "sleep", sleeps.append)

    result = app_module.run_polling_resilient(
        settings.replace(poll_conflict_retries=5, poll_conflict_delay=1)
    )

    assert result is True
    assert fake.calls == 3
    assert sleeps == [1, 2]  # تأخير متزايد


def test_gives_up_after_limit(settings, monkeypatch):
    """إن بقيت نسخة أخرى تعمل دائماً، نتوقف بعد الحد بدل الدوران للأبد."""
    fake = _FakeApp(failures=99)
    monkeypatch.setattr(app_module, "build_application", lambda _s: fake)
    monkeypatch.setattr(app_module.time, "sleep", lambda _d: None)

    result = app_module.run_polling_resilient(
        settings.replace(poll_conflict_retries=3, poll_conflict_delay=1)
    )

    assert result is False
    assert fake.calls == 3
