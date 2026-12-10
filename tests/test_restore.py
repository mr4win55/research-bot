"""اختبارات الاستعادة التلقائية من النسخة المثبتة في قناة الأرشيف."""

from __future__ import annotations

import asyncio
from typing import Any, List, Optional

from app.archive.reader import ArchiveReader
from app.archive.restore import pin_backup, restore_from_channel
from app.config import Settings
from tests.conftest import create_archive


class FakeDocument:
    def __init__(self, file_name: str) -> None:
        self.file_name = file_name
        self.file_id = "file-1"
        self.file_size = 1024


class FakePinnedMessage:
    def __init__(self, document: Optional[FakeDocument]) -> None:
        self.document = document
        self.chat_id = -1001
        self.message_id = 55


class FakeChat:
    def __init__(self, pinned_message: Optional[FakePinnedMessage]) -> None:
        self.pinned_message = pinned_message


class FakeFile:
    def __init__(self, rows: List[str]) -> None:
        self.rows = rows

    async def download_to_drive(self, custom_path: str) -> None:
        create_archive(custom_path, self.rows)


class FakeBot:
    def __init__(self, chat: Optional[FakeChat], rows: Optional[List[str]] = None) -> None:
        self.chat = chat
        self.rows = rows or []
        self.pinned: List[dict] = []
        self.fail_pin = False

    async def get_chat(self, chat_id: int) -> FakeChat:
        assert self.chat is not None
        return self.chat

    async def get_file(self, file_id: str) -> FakeFile:
        return FakeFile(self.rows)

    async def pin_chat_message(self, **kwargs: Any) -> None:
        if self.fail_pin:
            from telegram.error import TelegramError

            raise TelegramError("no rights")
        self.pinned.append(kwargs)


def _settings(settings: Settings) -> Settings:
    return settings.replace(archive_channel_id=-1001)


def test_restores_pinned_database_and_indexes_it(settings: Settings) -> None:
    local = _settings(settings)
    bot = FakeBot(
        FakeChat(FakePinnedMessage(FakeDocument("secretary.db"))),
        ["فاتورة كهرباء بمبلغ 250 ريال", "تقرير صيانة الشبكة"],
    )
    archive = ArchiveReader(local)

    note = asyncio.run(restore_from_channel(bot, local, archive))

    assert "تمت استعادة" in note
    assert "2" in note
    result = archive.search("كهرباء")
    assert any("فاتورة" in hit["text"] for hit in result["hits"])


def test_reports_when_no_channel_is_configured(settings: Settings) -> None:
    archive = ArchiveReader(settings)
    note = asyncio.run(restore_from_channel(FakeBot(None), settings, archive))
    assert "لا توجد قناة أرشيف" in note


def test_reports_when_nothing_is_pinned(settings: Settings) -> None:
    local = _settings(settings)
    archive = ArchiveReader(local)
    note = asyncio.run(restore_from_channel(FakeBot(FakeChat(None)), local, archive))
    assert "لا توجد نسخة" in note


def test_ignores_pinned_message_without_document(settings: Settings) -> None:
    local = _settings(settings)
    archive = ArchiveReader(local)
    note = asyncio.run(
        restore_from_channel(FakeBot(FakeChat(FakePinnedMessage(None))), local, archive)
    )
    assert "لا توجد نسخة" in note


def test_restore_can_be_disabled(settings: Settings) -> None:
    local = _settings(settings).replace(archive_auto_restore=False)
    archive = ArchiveReader(local)
    note = asyncio.run(restore_from_channel(FakeBot(None), local, archive))
    assert "مغلقة" in note


def test_pin_backup_calls_telegram(settings: Settings) -> None:
    bot = FakeBot(FakeChat(None))
    message = FakePinnedMessage(FakeDocument("secretary.db"))

    assert asyncio.run(pin_backup(bot, message)) is True
    assert bot.pinned and bot.pinned[0]["message_id"] == 55


def test_pin_backup_survives_missing_rights(settings: Settings) -> None:
    bot = FakeBot(FakeChat(None))
    bot.fail_pin = True
    message = FakePinnedMessage(FakeDocument("secretary.db"))

    assert asyncio.run(pin_backup(bot, message)) is False
