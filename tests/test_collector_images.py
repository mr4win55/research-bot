"""اختبارات جمع القنوات عبر Telethon: القنوات المشترك بها وصور المنشورات."""

from __future__ import annotations

import asyncio
import sys
import types
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from app.collector.telethon_collector import _has_image, collect
from app.config import Settings

OCR_MARK = "[نص مستخرج من الصورة"


class FakeMessage:
    """رسالة تيليجرام مصغّرة: نص، صورة، وملف صورة."""

    def __init__(
        self,
        message_id: int,
        text: str = "",
        photo: bool = False,
        document_mime: str = "",
    ) -> None:
        self.id = message_id
        self.message = text
        self.photo = object() if photo else None
        self.document = SimpleNamespace(mime_type=document_mime) if document_mime else None
        self.date = None


class FakeArchive:
    """أرشيف في الذاكرة: يعيد ما حُفظ ويجمع الصفوف الجديدة."""

    def __init__(self, stored: Optional[Dict[Tuple[str, int], str]] = None) -> None:
        self.stored = stored or {}
        self.rows: List[Tuple[str, Any, str, str]] = []

    def channel_message_content(self, source: str, message_id: Optional[int]) -> Optional[str]:
        if message_id is None:
            return None
        return self.stored.get((source, int(message_id)))

    def ingest_channel_message(
        self, source: str, message_id: Optional[int], date: str, content: str
    ) -> bool:
        self.rows.append((source, message_id, date, content))
        return True


class FakeQueueState:
    """قاعدة حالة مصغّرة: تجمع الصور المؤجلة فقط."""

    def __init__(self) -> None:
        self.queued: List[Tuple[str, str, str]] = []
        self.cursors: Dict[str, int] = {}

    async def aenqueue_ocr(self, key: str, source: str, ref: str) -> bool:
        self.queued.append((key, source, ref))
        return True

    async def aget_channel_cursor(self, key: str) -> int:
        return self.cursors.get(key, 0)

    async def aset_channel_cursor(self, key: str, message_id: int) -> None:
        self.cursors[key] = int(message_id)


class FakeCloudflare:
    """OCR وهمي يسجّل عدد الصور ويعدّها."""

    configured = True
    ocr_ready = True

    def __init__(self, text: str = "TICKET TEXT", last_error: str = "") -> None:
        self.calls = 0
        self.text = text
        self.last_error = last_error
        self.state = FakeQueueState()

    async def ocr_image(
        self, data: bytes, mime: str = "image/jpeg", key: str = ""
    ) -> str:
        self.calls += 1
        return self.text


class FakeClient:
    """عميل Telethon وهمي بقنوات subscribed ورسائل لكل قناة."""

    def __init__(self, dialogs: List[Any], messages: Dict[int, List[FakeMessage]]) -> None:
        self.dialogs = dialogs
        self.messages = messages
        self.min_ids: List[int] = []
        self.entities = {getattr(item, "username", "") or "": item for item in dialogs}

    async def connect(self) -> None:  # noqa: D401 - بديل بسيط
        return None

    async def is_user_authorized(self) -> bool:
        return True

    async def get_dialogs(self, limit: int = 100) -> List[Any]:
        return [SimpleNamespace(entity=item) for item in self.dialogs]

    async def get_entity(self, channel: Any) -> Any:
        if isinstance(channel, str):
            return self.entities[channel]
        return channel

    async def get_messages(
        self, entity: Any, limit: int = 50, min_id: int = 0
    ) -> List[FakeMessage]:
        self.min_ids.append(min_id)
        rows = self.messages.get(int(entity.id), [])
        return [row for row in rows if int(row.id) > min_id]

    async def download_media(self, message: Any, file: Any) -> bytes:
        return b"\xff\xd8\xff-image"

    async def disconnect(self) -> None:
        return None


def _install_fake_telethon(monkeypatch: Any, client: FakeClient) -> None:
    module = types.ModuleType("telethon")
    module.TelegramClient = lambda *args, **kwargs: client  # type: ignore[attr-defined]
    sessions = types.ModuleType("telethon.sessions")

    class FakeSession:
        def __init__(self, value: str) -> None:
            self.value = value

    sessions.StringSession = FakeSession  # type: ignore[attr-defined]
    module.sessions = sessions  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "telethon", module)
    monkeypatch.setitem(sys.modules, "telethon.sessions", sessions)


def test_has_image_accepts_photo_and_image_document() -> None:
    """الصورة تكون photo أو ملف نوعه صورة."""
    assert _has_image(FakeMessage(1, photo=True))
    assert _has_image(FakeMessage(2, document_mime="image/png"))
    assert not _has_image(FakeMessage(3, text="نص فقط"))


def test_collect_reads_subscribed_channels_and_ocr_images(
    settings: Settings, monkeypatch: Any
) -> None:
    """القناة الخاصة (بلا اسم) تُقرأ، وصورها تُستخرج، والمحفوظ سابقاً لا يتكرر."""
    private = SimpleNamespace(id=100, title="Private", username="", broadcast=True, megagroup=False)
    public = SimpleNamespace(id=200, title="Public", username="pubchannel", broadcast=True, megagroup=False)
    messages = {
        100: [
            FakeMessage(1, "تذكرة جديدة", photo=True),
            FakeMessage(2, "قديمة", photo=True),
            FakeMessage(3, "قديمة بلا نص صورة", photo=True),
            FakeMessage(4, "", document_mime="image/png"),
        ],
        200: [FakeMessage(9, "نص فقط")],
    }
    archive = FakeArchive(
        {
            ("100", 2): "قديمة\n" + OCR_MARK + ": نص سابق]",
            ("100", 3): "قديمة بلا نص صورة",
        }
    )
    cloudflare = FakeCloudflare()
    _install_fake_telethon(monkeypatch, FakeClient([private, public], messages))
    local = settings.replace(
        telegram_api_id=1,
        telegram_api_hash="hash",
        telegram_string_session="session",
        channel_usernames=(),
        source_channel_ids=(),
    )

    saved = asyncio.run(collect(local, archive, cloudflare, usernames=["pubchannel"]))

    # رسالة 1 و3 و4 فيها صور تحتاج OCR؛ رسالة 2 مكتملة سابقاً
    assert cloudflare.calls == 3
    assert saved == 4
    contents = {row[1]: row[3] for row in archive.rows}
    assert OCR_MARK in contents[1]
    assert OCR_MARK in contents[3]
    assert OCR_MARK in contents[4]
    assert 2 not in contents


def test_collect_reads_only_new_messages_after_cursor(
    settings: Settings, monkeypatch: Any
) -> None:
    """المؤشر يمنع إعادة قراءة الرسائل القديمة: تُقرأ الجديدة فقط."""
    private = SimpleNamespace(
        id=100, title="Private", username="", broadcast=True, megagroup=False
    )
    messages = {100: [FakeMessage(1, "قديمة", photo=True), FakeMessage(2, "جديدة")]}
    archive = FakeArchive()
    cloudflare = FakeCloudflare()
    cloudflare.state.cursors["100"] = 1
    client = FakeClient([private], messages)
    _install_fake_telethon(monkeypatch, client)
    local = settings.replace(
        telegram_api_id=1,
        telegram_api_hash="hash",
        telegram_string_session="session",
        channel_usernames=(),
        source_channel_ids=(),
    )

    saved = asyncio.run(collect(local, archive, cloudflare, usernames=[]))

    assert client.min_ids == [1]
    assert saved == 1
    assert [row[1] for row in archive.rows] == [2]
    assert cloudflare.state.cursors["100"] == 2


def test_images_are_queued_when_quota_is_gone(
    settings: Settings, monkeypatch: Any
) -> None:
    """انتهاء الحصة يؤجل الصورة في الطابور بدل ضياعها."""
    private = SimpleNamespace(
        id=100, title="Private", username="", broadcast=True, megagroup=False
    )
    messages = {100: [FakeMessage(1, "", photo=True)]}
    archive = FakeArchive()
    cloudflare = FakeCloudflare(text="", last_error="daily_limit")
    _install_fake_telethon(monkeypatch, FakeClient([private], messages))
    local = settings.replace(
        telegram_api_id=1,
        telegram_api_hash="hash",
        telegram_string_session="session",
        channel_usernames=(),
        source_channel_ids=(),
    )

    asyncio.run(collect(local, archive, cloudflare, usernames=[]))

    assert cloudflare.state.queued
    key, source, ref = cloudflare.state.queued[0]
    assert key == "tg:100:1"
    assert source == "tg"
    assert '"channel": 100' in ref
    assert '"message": 1' in ref


def test_blocked_vision_still_queues_images(
    settings: Settings, monkeypatch: Any
) -> None:
    """OCR متوقف من أول صورة: بقية الصور تُؤجل بلا تنزيل ولا طلب."""
    private = SimpleNamespace(
        id=100, title="Private", username="", broadcast=True, megagroup=False
    )
    messages = {100: [FakeMessage(1, "", photo=True), FakeMessage(2, "", photo=True)]}
    archive = FakeArchive()
    cloudflare = FakeCloudflare(text="")
    cloudflare.vision_blocked = True  # type: ignore[attr-defined]
    cloudflare.ocr_ready = False  # type: ignore[attr-defined]
    _install_fake_telethon(monkeypatch, FakeClient([private], messages))
    local = settings.replace(
        telegram_api_id=1,
        telegram_api_hash="hash",
        telegram_string_session="session",
        channel_usernames=(),
        source_channel_ids=(),
    )

    asyncio.run(collect(local, archive, cloudflare, usernames=[]))

    assert cloudflare.calls == 0
    assert [row[0] for row in cloudflare.state.queued] == ["tg:100:1", "tg:100:2"]
