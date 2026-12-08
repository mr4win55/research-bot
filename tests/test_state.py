"""اختبارات قاعدة الحالة: الحصص، الكاش، والطلبات المعلّقة."""

from __future__ import annotations

import pytest

from app.config import Settings
from app.storage import state as state_module
from app.storage.state import StateManager


@pytest.fixture()
def state(settings: Settings) -> StateManager:
    return StateManager(
        settings.replace(
            cf_daily_neuron_limit=1000,
            gemini_daily_req_limit=2,
            gemini_monthly_req_limit=3,
            ext_cache_ttl=60,
            analysis_cache_ttl=30,
            pending_ttl=900,
        )
    )


def test_gemini_daily_limit(state: StateManager) -> None:
    assert state.can_use_gemini() is True
    state.record_gemini_usage()
    state.record_gemini_usage()
    assert state.can_use_gemini() is False
    summary = state.get_quota_summary()
    assert summary["gem_day"] == 2


def test_gemini_monthly_limit(state: StateManager, monkeypatch: pytest.MonkeyPatch) -> None:
    assert state.can_use_gemini()
    state.record_gemini_usage()
    state.record_gemini_usage()
    state.record_gemini_usage()
    assert state.can_use_gemini() is False
    assert state.get_quota_summary()["gem_month"] == 3


def test_cloudflare_neuron_limit(state: StateManager) -> None:
    assert state.can_use_cloudflare(600) is True
    state.record_cloudflare_usage(600)
    assert state.can_use_cloudflare(600) is False
    assert state.get_quota_summary()["cf_calls"] == 1


def test_ext_cache_respects_ttl(state: StateManager, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1_000.0
    monkeypatch.setattr(state_module, "_now", lambda: now)
    state.save_ext_cache("ext:مياه", "نص", [{"title": "مصدر", "url": "https://example.com"}])
    cached = state.get_ext_cache("ext:مياه")
    assert cached and cached["text"] == "نص"

    monkeypatch.setattr(state_module, "_now", lambda: now + 61)
    assert state.get_ext_cache("ext:مياه") is None
    assert state.get_ext_cache("ext:غير-موجود") is None


def test_analysis_cache_respects_ttl(state: StateManager, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 5_000.0
    monkeypatch.setattr(state_module, "_now", lambda: now)
    state.save_analysis_cache("ana:x", "تحليل")
    assert state.get_analysis_cache("ana:x") == "تحليل"

    monkeypatch.setattr(state_module, "_now", lambda: now + 31)
    assert state.get_analysis_cache("ana:x") is None


def test_pending_roundtrip_and_ttl(state: StateManager, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 10_000.0
    monkeypatch.setattr(state_module, "_now", lambda: now)
    state.save_pending("tok", 42, "سؤال")
    assert state.pop_pending("tok", 42) == "سؤال"
    # الطلب يُستهلك مرة واحدة
    assert state.pop_pending("tok", 42) is None

    state.save_pending("tok2", 42, "سؤال آخر")
    monkeypatch.setattr(state_module, "_now", lambda: now + 901)
    assert state.pop_pending("tok2", 42) is None


def test_pending_is_chat_scoped(state: StateManager) -> None:
    state.save_pending("tok3", 42, "سؤال")
    assert state.pop_pending("tok3", 99) is None


def test_state_close_is_idempotent(state: StateManager) -> None:
    state.close()
    state.close()
