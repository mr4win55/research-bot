"""اختبارات OCR المحلي (PaddleOCR) وأولويته على نماذج الرؤية."""

from __future__ import annotations

import asyncio
from typing import List, Optional

from app.ai import paddle_ocr
from app.ai.cloudflare import CloudflareAIClient
from app.ai.paddle_ocr import PaddleOCRReader, _lines
from app.config import Settings
from app.storage.state import StateManager


class FakeResult:
    """نتيجة rapidocr مصغّرة."""

    def __init__(self, txts: List[str], scores: Optional[List[float]] = None) -> None:
        self.txts = txts
        self.scores = scores if scores is not None else [0.99] * len(txts)


def test_lines_drops_empty_and_low_score() -> None:
    """الأسطر الفارغة وضعيفة الثقة تُحذف."""
    result = FakeResult(["PSM Makassar", "  ", "2.152", "oss"], [0.9, 0.9, 0.8, 0.1])
    assert _lines(result) == ["PSM Makassar", "2.152"]


def test_reader_unavailable_without_memory(settings: Settings, monkeypatch) -> None:
    """ذاكرة غير كافية تمنع التحميل بدل إسقاط السيرفر."""
    reader = PaddleOCRReader(settings)
    monkeypatch.setattr(paddle_ocr, "memory_headroom_mb", lambda: 100)
    assert reader.available is False


def test_reader_available_with_enough_memory(settings: Settings, monkeypatch) -> None:
    """ذاكرة كافية + مكتبة مثبتة = قراءة متاحة."""
    reader = PaddleOCRReader(settings)
    monkeypatch.setattr(paddle_ocr, "memory_headroom_mb", lambda: 2000)
    assert reader.installed is True
    assert reader.available is True


def test_read_returns_joined_lines(settings: Settings, monkeypatch) -> None:
    """النص المستخرج يُعاد سطراً لكل سطر."""
    reader = PaddleOCRReader(settings)

    class Engine:
        def __call__(self, image):
            return FakeResult(["Total. Over (1.5)", "2.152"])

    monkeypatch.setattr(reader, "_build", lambda: Engine())

    class FakeCV:
        IMREAD_COLOR = 1

        @staticmethod
        def imdecode(buffer, flag):  # noqa: ANN001 - توقيع cv2
            return object()

    class FakeNP:
        uint8 = "uint8"

        @staticmethod
        def frombuffer(data, dtype):  # noqa: ANN001 - توقيع numpy
            return data

    import sys
    import types

    sys.modules["cv2"] = FakeCV  # type: ignore[assignment]
    sys.modules["numpy"] = FakeNP  # type: ignore[assignment]
    try:
        assert reader.read(b"image-bytes") == "Total. Over (1.5)\n2.152"
    finally:
        sys.modules.pop("cv2", None)
        sys.modules.pop("numpy", None)


class SpyHTTP:
    """بديل الشبكة: يسجّل أي طلب لـCloudflare."""

    def __init__(self) -> None:
        self.calls = 0

    async def post(self, *args, **kwargs):  # noqa: ANN002, ANN003
        self.calls += 1
        raise AssertionError("لا يُسمح بطلب شبكة عند نجاح OCR المحلي")


def _client(settings: Settings, text: str) -> CloudflareAIClient:
    local = settings.replace(
        cloudflare_account_id="acc",
        cloudflare_ai_token="tok",
        cloudflare_vision_models=("@cf/test/vision",),
        ocr_engine="auto",
    )
    client = CloudflareAIClient(local, StateManager(local))
    client.local_ocr.read = lambda data: text  # type: ignore[assignment]

    async def aread(data: bytes) -> str:
        return text

    client.local_ocr.aread = aread  # type: ignore[assignment]
    return client


def test_local_ocr_skips_vision_models(settings: Settings, monkeypatch) -> None:
    """نجاح المحلي يعني صفر طلبات لـCloudflare وصفر حصة."""
    client = _client(settings, "PSM Makassar | Total. Over (1.5)")
    spy = SpyHTTP()
    monkeypatch.setattr("app.ai.http.get_client", lambda: spy)
    text = asyncio.run(client.ocr_image(b"img", key="tg:1:2"))
    assert text == "PSM Makassar | Total. Over (1.5)"
    assert spy.calls == 0
    assert asyncio.run(client.state.aget_ocr_text("tg:1:2")) == text


def test_empty_local_text_falls_back_to_vision(settings: Settings, monkeypatch) -> None:
    """نص محلي فارغ ينتقل إلى نماذج الرؤية."""
    client = _client(settings, "")
    used: List[str] = []

    async def fake_ocr_with_model(model: str, image: bytes, mime: str) -> str:
        used.append(model)
        return "TEXT FROM VISION"

    monkeypatch.setattr(client, "ocr_with_model", fake_ocr_with_model)
    assert asyncio.run(client.ocr_image(b"img")) == "TEXT FROM VISION"
    assert used == ["@cf/test/vision"]


def test_paddle_only_engine_never_calls_vision(settings: Settings, monkeypatch) -> None:
    """OCR_ENGINE=paddle يمنع استهلاك حصة الرؤية عند الفراغ."""
    client = _client(settings, "")
    client.settings = client.settings.replace(ocr_engine="paddle")
    used: List[str] = []

    async def fake_ocr_with_model(model: str, image: bytes, mime: str) -> str:
        used.append(model)
        return "TEXT FROM VISION"

    monkeypatch.setattr(client, "ocr_with_model", fake_ocr_with_model)
    assert asyncio.run(client.ocr_image(b"img")) is None
    assert used == []
    assert client.last_error == "failed"
