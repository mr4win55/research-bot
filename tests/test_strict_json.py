"""اختبارات JSON الصارم وإثراء Llama: تحقق، إعادة محاولة، كاش، وحدود."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

from app.ai.strictjson import extract_json, request_json, validate_fixes
from app.config import Settings
from app.matches.enrich import Enricher, _prompt
from app.matches.model import Ticket
from app.matches.store import MatchStore
from app.storage.state import StateManager


class FakeCloudflare:
    """بديل Cloudflare: يعيد ردوداً بالترتيب ويسجّل عدد الاستدعاءات."""

    def __init__(self, state: StateManager, answers: List[Optional[str]]) -> None:
        self.state = state
        self.models = ["fake-model"]
        self.answers = list(answers)
        self.calls = 0
        self.configured = True

    async def complete(self, prompt: str, max_tokens: int = 900) -> Optional[str]:
        self.calls += 1
        return self.answers.pop(0) if self.answers else None


class FakeGemini:
    """بديل Gemini للمسار الاحتياطي."""

    def __init__(self, answer: Optional[str]) -> None:
        self.answer = answer
        self.configured = True
        self.calls = 0

    async def complete(self, prompt: str, temperature: float = 0.2) -> Optional[str]:
        self.calls += 1
        return self.answer


def test_extract_json_from_fence_and_noise() -> None:
    """JSON داخل ``` أو بين نص زائد يُستخرج."""
    assert extract_json('```json\n[{"id": 1}]\n```') == [{"id": 1}]
    assert extract_json('هذا الرد:\n[{"id": 2, "away": "X"}]\nشكراً') == [
        {"id": 2, "away": "X"}
    ]
    assert extract_json('{"id": 3}') == {"id": 3}
    assert extract_json("لا يوجد JSON") is None
    assert extract_json("") is None


def test_validate_fixes_rejects_bad_items() -> None:
    """المخطط يرفض المعرّف السيئ والحقول الزائدة والقيم غير النصية."""
    data = [
        {"id": 1, "away": "Barcelona", "evil": "x", "pick": "X"},
        {"id": "2", "home": "Real Madrid"},
        {"away": "بلا معرّف"},
        {"id": 9, "away": "Not Allowed"},
        "نص",
    ]
    items = validate_fixes(data, allowed_ids=[1, 2])
    assert items == [
        {"id": 1, "away": "Barcelona", "pick": "X"},
        {"id": 2, "home": "Real Madrid"},
    ]


def test_request_json_retries_then_succeeds() -> None:
    """رد تالف أولاً ثم صالح: محاولة ثانية تنجح."""
    answers = ["ليس JSON", '[{"id": 1, "away": "Barcelona"}]']
    calls: List[str] = []

    async def call(prompt: str) -> str:
        calls.append(prompt)
        return answers.pop(0)

    items, error = asyncio.run(request_json(call, "السجلات", retries=1, allowed_ids=[1]))
    assert error == ""
    assert items == [{"id": 1, "away": "Barcelona"}]
    assert len(calls) == 2
    assert "أعد الإجابة" in calls[1]


def test_request_json_gives_up_cleanly() -> None:
    """ردود تالفة دائماً: لا استثناء، خطأ واضح."""
    async def call(prompt: str) -> str:
        return "لا JSON"

    items, error = asyncio.run(request_json(call, "x", retries=1))
    assert items == []
    assert error == "invalid_json"


def test_request_json_survives_model_exception() -> None:
    """استثناء الموديل لا يُسقط الإثراء."""
    async def call(prompt: str) -> str:
        raise RuntimeError("boom")

    items, error = asyncio.run(request_json(call, "x", retries=0))
    assert items == []
    assert error == "RuntimeError"


def _pending_row(store: MatchStore) -> Dict[str, Any]:
    """صف ناقص واحد جاهز للإكمال."""
    store.sync(
        [
            Ticket(
                date="2026-12-06",
                home="Real Madrid",
                away="",
                pick="1",
                market="1X2",
                channel="قناة",
                msg_key="1",
            )
        ]
    )
    return store.needs_work(limit=1)[0]


def test_enrich_uses_valid_json_and_marks_fixed(settings: Settings) -> None:
    """رد JSON صالح يكمل الحقل الناقص."""
    state = StateManager(settings)
    store = MatchStore(settings)
    try:
        row = _pending_row(store)
        answer = json.dumps([{"id": row["id"], "away": "Barcelona"}])
        cloudflare = FakeCloudflare(state, [answer])
        result = asyncio.run(Enricher(settings, store, cloudflare).fill(limit=1))
        assert result["fixed"] == 1
        assert store.rows(include_shown=True)[0]["away"] == "Barcelona"
        assert state.enrich_calls_today() == 1
    finally:
        store.close()
        state.close()


def test_enrich_cache_avoids_second_call(settings: Settings) -> None:
    """إجابة مخزّنة بنفس المفتاح تمنع أي استدعاء جديد."""
    state = StateManager(settings)
    store = MatchStore(settings)
    try:
        row = _pending_row(store)
        answer = json.dumps([{"id": row["id"], "away": "Barcelona"}])
        cloudflare = FakeCloudflare(state, [])
        enricher = Enricher(settings, store, cloudflare)
        prompt = _prompt([row], {})
        asyncio.run(state.asave_enrich_cache(enricher._cache_key(prompt), answer, 3600))
        result = asyncio.run(enricher.fill(limit=1))
        assert cloudflare.calls == 0
        assert result["fixed"] == 1
    finally:
        store.close()
        state.close()


def test_enrich_daily_limit_skips_without_crash(settings: Settings) -> None:
    """الحد اليومي يوقف الإثراء ويترك الصفوف ناقصة."""
    local = settings.replace(enrich_daily_limit=1)
    state = StateManager(local)
    store = MatchStore(local)
    try:
        _pending_row(store)
        state.record_enrich_call()
        cloudflare = FakeCloudflare(state, ['[{"id": 1, "away": "X"}]'])
        result = asyncio.run(Enricher(local, store, cloudflare).fill(limit=1))
        assert cloudflare.calls == 0
        assert result["skipped"] >= 1
    finally:
        store.close()
        state.close()


def test_enrich_falls_back_to_gemini(settings: Settings) -> None:
    """فشل Cloudflare ينتقل إلى Gemini بنفس المخطط."""
    state = StateManager(settings)
    store = MatchStore(settings)
    try:
        row = _pending_row(store)
        answer = json.dumps([{"id": row["id"], "away": "Barcelona"}])
        cloudflare = FakeCloudflare(state, [None])
        gemini = FakeGemini(answer)
        result = asyncio.run(Enricher(settings, store, cloudflare, gemini).fill(limit=1))
        assert gemini.calls == 1
        assert result["fixed"] == 1
    finally:
        store.close()
        state.close()


def test_enrich_without_ai_does_not_crash(settings: Settings) -> None:
    """بلا أي مزوّد: تخطي فقط، بلا استثناء."""
    state = StateManager(settings)
    store = MatchStore(settings)
    try:
        _pending_row(store)
        cloudflare = FakeCloudflare(state, [None])
        result = asyncio.run(Enricher(settings, store, cloudflare).fill(limit=1))
        assert result["fixed"] == 0
        assert result["skipped"] >= 1
    finally:
        store.close()
        state.close()
