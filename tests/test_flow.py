"""اختبار مسار الرسائل الكامل: سؤال عادي، بادئة بحث، ومنشور قناة."""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Any, Dict, List, Optional

import pytest

from app.ai.cloudflare import CloudflareAIClient
from app.ai.gemini import GeminiClient
from app.archive.reader import ArchiveReader
from app.config import Settings
from app.handlers.bot import Bot
from app.storage.state import StateManager
from tests.conftest import create_archive


class FakeBot:
    def __init__(self) -> None:
        self.messages: List[Dict[str, Any]] = []

    async def send_message(self, **kwargs: Any) -> None:
        self.messages.append(kwargs)

    async def send_chat_action(self, **kwargs: Any) -> None:
        return None


class FakeChat:
    id = 42
    title = "قناة الأرشيف"


class FakeMessage:
    def __init__(self, text: str, document: Optional[object] = None) -> None:
        self.text = text
        self.caption = None
        self.document = document
        self.chat = FakeChat()
        self.chat_id = 42
        self.message_id = 77
        self.date = None


class FakeUpdate:
    def __init__(self, message: Optional[FakeMessage] = None, channel: bool = False) -> None:
        self.effective_chat = FakeChat()
        self.message = None if channel else message
        self.channel_post = message if channel else None
        self.edited_channel_post = None
        self.callback_query = None


class FakeContext:
    def __init__(self) -> None:
        self.bot = FakeBot()


@pytest.fixture()
def bot(settings: Settings, archive_rows: List[str]) -> Bot:
    create_archive(settings.archive_db_path, archive_rows)
    state = StateManager(settings)
    archive = ArchiveReader(settings)
    return Bot(
        settings,
        state,
        archive,
        GeminiClient(settings, state),
        CloudflareAIClient(settings, state),
    )


def test_plain_message_answers_from_archive(bot: Bot) -> None:
    update = FakeUpdate(FakeMessage("المياه"))
    context = FakeContext()

    asyncio.run(bot.on_message(update, context))  # type: ignore[arg-type]

    assert context.bot.messages
    assert "الأرشيف المحلي" in context.bot.messages[0]["text"]


class _OfflineWeb:
    """بحث وهمي بلا نتائج (بلا شبكة في الاختبارات)."""

    async def search(self, query: str) -> Dict[str, Any]:
        return {"ok": False, "provider": "", "results": [], "error": "لا نتائج"}


def test_force_search_prefix_skips_archive_only_answer(bot: Bot) -> None:
    bot.gemini.web = _OfflineWeb()  # type: ignore[assignment]
    update = FakeUpdate(FakeMessage("بحث: أسعار الذهب"))
    context = FakeContext()

    asyncio.run(bot.on_message(update, context))  # type: ignore[arg-type]

    text = context.bot.messages[0]["text"]
    assert "البحث الخارجي" in text
    assert "مفتاح Gemini غير مضبوط" in text


def test_empty_query_after_prefix_is_rejected(bot: Bot) -> None:
    update = FakeUpdate(FakeMessage("بحث:"))
    context = FakeContext()

    asyncio.run(bot.on_message(update, context))  # type: ignore[arg-type]

    assert "اكتب سؤالك" in context.bot.messages[0]["text"]


def test_channel_post_is_ingested(bot: Bot, settings: Settings) -> None:
    update = FakeUpdate(FakeMessage("تقرير صيانة الشبكة في حي النرجس"), channel=True)
    context = FakeContext()

    asyncio.run(bot.on_message(update, context))  # type: ignore[arg-type]

    conn = sqlite3.connect(settings.archive_db_path)
    try:
        row = conn.execute(
            "SELECT content FROM archive_messages WHERE message_id=77"
        ).fetchone()
    finally:
        conn.close()
    assert row and "تقرير صيانة" in row[0]

    result = bot.archive.search("تقرير صيانة")
    assert any("تقرير صيانة" in hit["text"] for hit in result["hits"])
