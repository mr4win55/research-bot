"""اختبارات ذاكرة صور OCR وطابور الصور المؤجلة."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

from app.collector.ocr_queue import retry_pending
from app.config import Settings
from app.storage.state import StateManager


class FakeState:
    """قاعدة حالة مصغّرة للطابور."""

    def __init__(self, rows: List[Dict[str, Any]]) -> None:
        self.rows = rows
        self.dropped: List[str] = []
        self.bumped: List[str] = []

    async def apending_ocr(self, limit: int) -> List[Dict[str, Any]]:
        return self.rows[:limit]

    async def adrop_ocr(self, key: str) -> None:
        self.dropped.append(key)

    async def abump_ocr_attempt(self, key: str) -> int:
        self.bumped.append(key)
        return 1


class FakeCloudflare:
    """OCR وهمي يعيد نصاً ثابتاً ويسجّل المفاتيح."""

    configured = True

    def __init__(self, state: FakeState, text: str = "TICKET TEXT") -> None:
        self.state = state
        self.text = text
        self.last_error = ""
        self.keys: List[str] = []

    async def ocr_image(self, data: bytes, mime: str = "image/jpeg", key: str = "") -> str:
        self.keys.append(key)
        return self.text


class _Response:
    status_code = 200
    content = b"\xff\xd8\xff-image"


class _HTTP:
    async def get(self, url: str) -> _Response:
        return _Response()


def test_state_ocr_cache_roundtrip(settings: Settings) -> None:
    """نص الصورة يُحفظ ويُقرأ بنفس المفتاح."""
    state = StateManager(settings)
    try:
        assert state.get_ocr_text("tg:1:2") is None
        state.save_ocr_text("tg:1:2", "OSASUNA VS ELCHE")
        assert state.get_ocr_text("tg:1:2") == "OSASUNA VS ELCHE"
    finally:
        state.close()


def test_state_channel_cursor_roundtrip(settings: Settings) -> None:
    """مؤشر القناة يُحفظ ولا يتراجع للخلف."""
    state = StateManager(settings)
    try:
        assert state.get_channel_cursor("pub") == 0
        state.set_channel_cursor("pub", 10)
        assert state.get_channel_cursor("pub") == 10
        state.set_channel_cursor("pub", 7)
        assert state.get_channel_cursor("pub") == 10
    finally:
        state.close()


def test_state_queue_roundtrip(settings: Settings) -> None:
    """الطابور: إضافة، عدّ، محاولة، حذف."""
    state = StateManager(settings)
    try:
        assert state.enqueue_ocr("k", "url", "https://example.test/a.jpg") is True
        assert state.enqueue_ocr("k", "url", "https://example.test/a.jpg") is False
        assert state.ocr_queue_count() == 1
        row = state.pending_ocr()[0]
        assert row["image_key"] == "k" and row["source"] == "url"
        assert state.bump_ocr_attempt("k") == 1
        assert state.pending_ocr()[0]["attempts"] == 1
        state.drop_ocr("k")
        assert state.ocr_queue_count() == 0
    finally:
        state.close()


def test_retry_reads_queued_url_and_drops_it(monkeypatch: Any) -> None:
    """صورة مؤجلة من رابط تُقرأ وتُحذف من الطابور."""
    import app.ai.http as shared_http

    monkeypatch.setattr(shared_http, "get_client", lambda: _HTTP())
    state = FakeState(
        [{"image_key": "url:https://example.test/a.jpg", "source": "url",
          "ref": "https://example.test/a.jpg", "attempts": 0}]
    )
    cloudflare = FakeCloudflare(state)

    done = asyncio.run(retry_pending(object(), None, cloudflare))

    assert done == 1
    assert state.dropped == ["url:https://example.test/a.jpg"]
    assert cloudflare.keys == ["url:https://example.test/a.jpg"]


def test_retry_keeps_queue_when_quota_is_still_gone() -> None:
    """الحصة ما زالت منتهية: الصورة تبقى في الطابور بلا حذف."""
    state = FakeState(
        [{"image_key": "url:x", "source": "url", "ref": "https://example.test/a.jpg",
          "attempts": 0}]
    )
    cloudflare = FakeCloudflare(state, text="")
    cloudflare.last_error = "daily_limit"

    done = asyncio.run(retry_pending(object(), None, cloudflare))

    assert done == 0
    assert state.dropped == []
    assert state.bumped == []


def test_retry_drops_image_older_than_three_days() -> None:
    """صورة أقدم من 3 أيام تُحذف من الطابور بلا محاولة."""
    import time

    old = int(time.time()) - 4 * 24 * 3600
    state = FakeState(
        [{"image_key": "url:old", "source": "url", "ref": "https://example.test/a.jpg",
          "created_at": old, "attempts": 1}]
    )
    cloudflare = FakeCloudflare(state)

    done = asyncio.run(retry_pending(object(), None, cloudflare))

    assert done == 0
    assert state.dropped == ["url:old"]
    assert cloudflare.keys == []


def test_retry_works_without_cloudflare_when_local_ocr_ready() -> None:
    """المحرك المحلي وحده يكفي: لا يشترط توكن Cloudflare."""
    import app.ai.http as shared_http

    state = FakeState(
        [{"image_key": "url:https://example.test/b.jpg", "source": "url",
          "ref": "https://example.test/b.jpg", "attempts": 0}]
    )
    cloudflare = FakeCloudflare(state)
    cloudflare.configured = False
    cloudflare.local_ocr = type("Local", (), {"available": True})()
    original = shared_http.get_client
    shared_http.get_client = lambda: _HTTP()
    try:
        done = asyncio.run(retry_pending(object(), None, cloudflare))
    finally:
        shared_http.get_client = original

    assert done == 1
    assert state.dropped == ["url:https://example.test/b.jpg"]
