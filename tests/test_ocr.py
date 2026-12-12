"""اختبارات تشغيل OCR: الترتيب، التبديل عند الضعف، والحد اليومي."""

from __future__ import annotations

import asyncio
from typing import Dict, List

from app.ai.cloudflare import CloudflareAIClient
from app.ai.ocr import OCRRunner
from app.config import Settings
from app.storage.state import StateManager

MODEL_A = "@cf/test/vision-a"
MODEL_B = "@cf/test/vision-b"


class FakeCaller:
    """بديل الشبكة: يعيد نصاً حسب النموذج ويسجّل الاستدعاءات."""

    def __init__(self, answers: Dict[str, str]) -> None:
        self.answers = answers
        self.calls: List[str] = []

    async def __call__(self, model: str, data: bytes, mime: str) -> str:
        self.calls.append(model)
        return self.answers.get(model, "")


def _settings(settings: Settings, **changes: object) -> Settings:
    base = dict(cloudflare_vision_models=(MODEL_A, MODEL_B))
    base.update(changes)
    return settings.replace(**base)


def test_first_model_wins(settings: Settings) -> None:
    """النموذج الأول إن نجح لا نستدعي الثاني."""
    state = StateManager(settings)
    caller = FakeCaller({MODEL_A: "OSASUNA VS ELCHE"})
    runner = OCRRunner(_settings(settings), state, caller)
    try:
        result = asyncio.run(runner.run(b"img"))
        assert result.ok and result.model == MODEL_A
        assert caller.calls == [MODEL_A]
        stats = state.ocr_stats()
        assert stats[MODEL_A]["attempts"] == 1
        assert stats[MODEL_A]["failures"] == 0
    finally:
        state.close()


def test_falls_back_to_second_model(settings: Settings) -> None:
    """فشل الأول ينتقل إلى الثاني ويسجّل الفشل."""
    state = StateManager(settings)
    caller = FakeCaller({MODEL_B: "REAL MADRID VS BARCELONA"})
    runner = OCRRunner(_settings(settings), state, caller)
    try:
        result = asyncio.run(runner.run(b"img"))
        assert result.model == MODEL_B
        assert caller.calls == [MODEL_A, MODEL_B]
        stats = state.ocr_stats()
        assert stats[MODEL_A]["failures"] == 1
        assert stats[MODEL_B]["failures"] == 0
    finally:
        state.close()


def test_weak_model_is_demoted(settings: Settings) -> None:
    """نموذج يفشل 4 مرات يُنقل إلى آخر الترتيب."""
    local = _settings(settings)
    state = StateManager(local)
    try:
        for _ in range(4):
            state.record_ocr_attempt(MODEL_A, ok=False)
        runner = OCRRunner(local, state, FakeCaller({}))
        assert asyncio.run(runner.order()) == [MODEL_B, MODEL_A]
    finally:
        state.close()


def test_strong_model_keeps_order(settings: Settings) -> None:
    """فشل واحد من أربع لا يُنزل النموذج."""
    local = _settings(settings)
    state = StateManager(local)
    try:
        for index in range(4):
            state.record_ocr_attempt(MODEL_A, ok=index > 0)
        runner = OCRRunner(local, state, FakeCaller({}))
        assert asyncio.run(runner.order()) == [MODEL_A, MODEL_B]
    finally:
        state.close()


def test_daily_limit_stops_ocr(settings: Settings) -> None:
    """الحد اليومي يمنع أي استدعاء جديد."""
    local = _settings(settings, ocr_daily_limit=1)
    state = StateManager(local)
    caller = FakeCaller({MODEL_A: "text"})
    try:
        state.record_ocr_attempt(MODEL_A, ok=True)
        result = asyncio.run(OCRRunner(local, state, caller).run(b"img"))
        assert result.error == "daily_limit"
        assert caller.calls == []
    finally:
        state.close()


def test_all_models_failing_does_not_raise(settings: Settings) -> None:
    """فشل كل النماذج يعيد خطأ واضحاً بلا استثناء."""
    state = StateManager(settings)
    try:
        result = asyncio.run(OCRRunner(_settings(settings), state, FakeCaller({})).run(b"img"))
        assert result.error == "all_failed"
        assert result.text == ""
    finally:
        state.close()


def test_empty_image_is_rejected(settings: Settings) -> None:
    """صورة فارغة لا تستهلك أي نموذج."""
    state = StateManager(settings)
    caller = FakeCaller({MODEL_A: "text"})
    try:
        result = asyncio.run(OCRRunner(_settings(settings), state, caller).run(b""))
        assert result.error == "empty_image"
        assert caller.calls == []
    finally:
        state.close()


def test_unconfigured_client_returns_none(settings: Settings) -> None:
    """بلا مفاتيح Cloudflare لا يحدث أي اتصال."""
    state = StateManager(settings)
    try:
        client = CloudflareAIClient(settings, state)
        assert client.configured is False
        assert asyncio.run(client.ocr_image(b"img")) is None
    finally:
        state.close()


def test_vision_models_order_from_settings(settings: Settings) -> None:
    """ترتيب النماذج من الإعدادات بلا تكرار."""
    local = settings.replace(
        cloudflare_vision_model=MODEL_B,
        cloudflare_vision_models=(MODEL_A, MODEL_B),
    )
    assert local.vision_models == (MODEL_A, MODEL_B)
    assert settings.replace(cloudflare_vision_models=()).vision_models == (
        settings.cloudflare_vision_model,
    )


def test_eval_scores_perfect_ocr_text() -> None:
    """نص OCR كامل يُطابق المرجع بالكامل (بلا شبكة)."""
    from app.matches.ocr_eval import ModelScore, add_case_result, percent

    expected = {
        "date": "2026-12-06",
        "time": "13:00",
        "league": "La Liga",
        "home": "Osasuna",
        "away": "Elche",
        "pick": "U3.5",
        "odds": "1.59",
    }
    text = (
        "FOOTBALL . SPAIN . LA LIGA\n"
        "06.12.2026 (13:00)\n"
        "OSASUNA CF VS ELCHE CF\n"
        "TOTAL 3.5 UNDER 1.59"
    )
    result = ModelScore(model="fake")
    add_case_result(result, text, expected, "case-1", 120)
    assert result.total == 7
    assert result.ok == 7
    assert result.accuracy == 1.0
    assert percent(result.ok, result.total) == "100.0%"


def test_eval_marks_missing_fields_as_errors() -> None:
    """نص ناقص أو مشوّه يُحسب خطأً صريحاً، بلا تجميل."""
    from app.matches.ocr_eval import ModelScore, add_case_result

    expected = {"home": "Osasuna", "away": "Elche", "pick": "U3.5"}
    result = ModelScore(model="fake")
    add_case_result(result, "OSASUNA VS SOMETHING", expected, "case-2", 50)
    result2 = ModelScore(model="empty")
    add_case_result(result2, "", expected, "case-3", 0)
    assert result.ok < 3
    assert result2.ok == 0
    assert result2.empty == 1


def test_reference_fixtures_load() -> None:
    """المرجع والصور داخل المستودع صالحان."""
    from pathlib import Path

    from app.matches.ocr_eval import load_reference

    base = Path(__file__).parent / "fixtures" / "ocr"
    cases = load_reference(base / "reference.jsonl")
    assert len(cases) >= 29
    assert all(case.image.exists() for case in cases)
    by_name = {case.image.name: case.expected for case in cases}
    assert by_name["StreakAR_8737.jpg"]["home"] == "PSM Makassar"
    assert by_name["ticket-01.png"]["home"] == "Osasuna"
    # كل صورة مرجعية هي رهان واحد: تاريخ وفريقان وأودد على الأقل
    for expected in by_name.values():
        assert expected.get("home") and expected.get("away") and expected.get("odds")


def test_client_wires_runner_with_configured_models(settings: Settings) -> None:
    """مسار الإنتاج الحقيقي: ocr_image يستخدم ترتيب النماذج ويحفظ الإحصاء."""
    local = settings.replace(
        cloudflare_account_id="account",
        cloudflare_ai_token="token",
        cloudflare_vision_models=(MODEL_B,),
    )
    state = StateManager(local)
    calls: List[str] = []

    async def fake(model: str, data: bytes, mime: str) -> str:
        calls.append(model)
        return "REAL MADRID VS BARCELONA"

    try:
        client = CloudflareAIClient(local, state)
        client.ocr_with_model = fake  # type: ignore[assignment]
        assert asyncio.run(client.ocr_image(b"img")) == "REAL MADRID VS BARCELONA"
        assert calls == [MODEL_B]
        assert state.ocr_stats()[MODEL_B]["attempts"] == 1
        assert state.get_quota_summary()["cf_neurons"] == 60
    finally:
        state.close()


class _FakeResponse:
    """رد HTTP ثابت يحاكي رفض التوكن أو رداً متدفقاً."""

    def __init__(self, status: int, text: str = "", json_error: bool = False) -> None:
        self.status_code = status
        self.text = text
        self.payload: dict = {}
        self.json_error = json_error

    def json(self) -> dict:
        if self.json_error:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self.payload


class _FakeHTTP:
    """بديل عميل httpx: يعيد رداً ثابتاً ويحصي عدد الطلبات."""

    def __init__(self, status: int = 401, text: str = "", json_error: bool = False) -> None:
        self.status = status
        self.text = text
        self.json_error = json_error
        self.calls = 0
        self.requests: List[dict] = []

    async def post(self, *args: object, **kwargs: object) -> _FakeResponse:
        self.calls += 1
        self.requests.append(dict(kwargs.get("json") or {}))
        return _FakeResponse(self.status, self.text, self.json_error)


SSE_BODY = "\n".join(
    [
        'data: {"chunk":{"answer":"OSASUNA","caption":null}}',
        "",
        'data: {"chunk":{"answer":"OSASUNA VS ELCHE","caption":null}}',
        "",
        "data: [DONE]",
    ]
)


def test_stream_answer_uses_last_snapshot(
    settings: Settings, monkeypatch: object
) -> None:
    """النص يأتي من أحداث SSE لأن ``result`` يرجع فارغاً بلا stream."""
    import app.ai.cloudflare as cf_module

    local = _settings(
        settings, cloudflare_account_id="account", cloudflare_ai_token="token"
    )
    state = StateManager(local)
    fake = _FakeHTTP(200, SSE_BODY)
    monkeypatch.setattr(  # type: ignore[attr-defined]
        cf_module.shared_http, "get_client", lambda: fake
    )
    try:
        client = CloudflareAIClient(local, state)
        text = asyncio.run(client.ocr_with_model(MODEL_A, b"img-bytes", "image/jpeg"))
        assert text == "OSASUNA VS ELCHE"
        assert fake.calls == 1
        assert fake.requests[0]["stream"] is True
        assert fake.requests[0]["reasoning"] is False
    finally:
        state.close()


def test_stream_body_is_not_parsed_as_json(
    settings: Settings, monkeypatch: object
) -> None:
    """رد SSE يفشل عليه ``json()``؛ النص يجب أن يُقرأ من النص الخام مباشرة."""
    import app.ai.cloudflare as cf_module

    local = _settings(
        settings, cloudflare_account_id="account", cloudflare_ai_token="token"
    )
    state = StateManager(local)
    fake = _FakeHTTP(200, SSE_BODY, json_error=True)
    monkeypatch.setattr(  # type: ignore[attr-defined]
        cf_module.shared_http, "get_client", lambda: fake
    )
    try:
        client = CloudflareAIClient(local, state)
        text = asyncio.run(client.ocr_with_model(MODEL_A, b"img-bytes", "image/jpeg"))
        assert text == "OSASUNA VS ELCHE"
    finally:
        state.close()


def test_image_mime_from_magic_bytes() -> None:
    """نوع الصورة يأتي من بايتاتها لا من افتراض JPEG."""
    from app.matches.scrape import image_mime

    assert image_mime(b"\x89PNG\r\n\x1a\nrest") == "image/png"
    assert image_mime(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert image_mime(b"GIF89a...") == "image/gif"
    assert image_mime(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert image_mime(b"unknown") == "image/jpeg"


def test_quota_error_stops_ocr_for_the_day(
    settings: Settings, monkeypatch: object
) -> None:
    """429 (انتهاء الحصة) يوقف OCR بلا تكرار الطلب لكل صورة."""
    import app.ai.cloudflare as cf_module

    local = _settings(
        settings, cloudflare_account_id="account", cloudflare_ai_token="token"
    )
    state = StateManager(local)
    fake = _FakeHTTP(429, '{"errors":[{"message":"AiError: daily allocation"}]}')
    monkeypatch.setattr(  # type: ignore[attr-defined]
        cf_module.shared_http, "get_client", lambda: fake
    )
    try:
        client = CloudflareAIClient(local, state)
        assert asyncio.run(client.ocr_image(b"img-bytes")) is None
        assert client.vision_blocked is True
        assert asyncio.run(client.ocr_image(b"other-bytes")) is None
        assert fake.calls == 1
    finally:
        state.close()


def test_cached_image_is_not_sent_again(settings: Settings) -> None:
    """صورة سبق قراءتها تُعاد من الذاكرة بلا طلب شبكة ولا حصة."""
    local = _settings(
        settings, cloudflare_account_id="account", cloudflare_ai_token="token"
    )
    state = StateManager(local)
    state.save_ocr_text("tg:1:2", "OSASUNA VS ELCHE")
    calls: List[str] = []

    async def fake(model: str, data: bytes, mime: str) -> str:
        calls.append(model)
        return "NEW TEXT"

    try:
        client = CloudflareAIClient(local, state)
        client.ocr_with_model = fake  # type: ignore[assignment]
        assert asyncio.run(client.ocr_image(b"img", key="tg:1:2")) == "OSASUNA VS ELCHE"
        assert calls == []
        assert client.last_error == ""
    finally:
        state.close()


def test_daily_limit_sets_last_error(settings: Settings) -> None:
    """انتهاء الحد اليومي يُعلن سببه حتى يُؤجَّل الصورة إلى الطابور."""
    local = _settings(
        settings,
        cloudflare_account_id="account",
        cloudflare_ai_token="token",
        ocr_daily_limit=1,
    )
    state = StateManager(local)
    state.record_ocr_attempt(MODEL_A, ok=True)
    try:
        client = CloudflareAIClient(local, state)
        assert asyncio.run(client.ocr_image(b"img")) is None
        assert client.last_error == "daily_limit"
    finally:
        state.close()


def test_auth_error_stops_ocr_after_one_call(
    settings: Settings, monkeypatch: object
) -> None:
    """توكن مرفوض: محاولة شبكة واحدة فقط، ثم يتوقف OCR بدل حرق الحصة."""
    import app.ai.cloudflare as cf_module

    local = _settings(
        settings, cloudflare_account_id="account", cloudflare_ai_token="token"
    )
    state = StateManager(local)
    fake = _FakeHTTP(401)
    monkeypatch.setattr(  # type: ignore[attr-defined]
        cf_module.shared_http, "get_client", lambda: fake
    )
    try:
        client = CloudflareAIClient(local, state)
        assert asyncio.run(client.ocr_image(b"img-bytes")) is None
        assert client.vision_blocked is True
        assert fake.calls == 1
        # الصورة التالية لا تُرسل أي طلب جديد
        assert asyncio.run(client.ocr_image(b"other-bytes")) is None
        assert fake.calls == 1
    finally:
        state.close()
