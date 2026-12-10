"""اختبار تدفق زر البحث الخارجي بالكامل، بلا شبكة."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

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

    async def send_chat_action(self, **kwargs: Any) -> None:  # noqa: D401 - بديل بسيط
        return None


class FakeChat:
    id = 42


class FakeCallbackQuery:
    def __init__(self, data: str) -> None:
        self.data = data
        self.answered = False
        self.markup_cleared = False

    async def answer(self) -> None:
        self.answered = True

    async def edit_message_reply_markup(self, **kwargs: Any) -> None:
        self.markup_cleared = True


class FakeUpdate:
    def __init__(self, data: str) -> None:
        self.effective_chat = FakeChat()
        self.callback_query = FakeCallbackQuery(data)


class FakeContext:
    def __init__(self) -> None:
        self.bot = FakeBot()


@pytest.fixture()
def bot(settings: Settings) -> Bot:
    state = StateManager(settings)
    archive = ArchiveReader(settings)
    return Bot(
        settings,
        state,
        archive,
        GeminiClient(settings, state),
        CloudflareAIClient(settings, state),
    )


def test_confirm_callback_runs_external_search(bot: Bot) -> None:
    asyncio.run(bot.state.asave_pending("tok1", 42, "أسعار الذهب اليوم"))
    update = FakeUpdate("ext_yes:tok1")
    context = FakeContext()

    asyncio.run(bot.on_callback(update, context))

    assert update.callback_query.answered is True
    assert update.callback_query.markup_cleared is True
    assert context.bot.messages, "يجب أن يُرسل البوت رداً بعد الضغط"
    assert bot.state.pop_pending("tok1", 42) is None


def test_cancel_callback_acks_without_search(bot: Bot) -> None:
    asyncio.run(bot.state.asave_pending("tok2", 42, "سؤال"))
    update = FakeUpdate("ext_no:tok2")
    context = FakeContext()

    asyncio.run(bot.on_callback(update, context))

    text = context.bot.messages[-1]["text"]
    assert "تم الاكتفاء بالأرشيف" in text
    assert bot.state.pop_pending("tok2", 42) is None


def test_expired_callback_notifies_user(bot: Bot) -> None:
    update = FakeUpdate("ext_yes:missing")
    context = FakeContext()

    asyncio.run(bot.on_callback(update, context))

    assert "انتهت صلاحية الطلب" in context.bot.messages[-1]["text"]


def test_legacy_callback_names_still_work(bot: Bot) -> None:
    asyncio.run(bot.state.asave_pending("tok3", 42, "سؤال"))
    update = FakeUpdate("cancel:tok3")
    context = FakeContext()

    asyncio.run(bot.on_callback(update, context))

    assert "تم الاكتفاء بالأرشيف" in context.bot.messages[-1]["text"]


def test_pipeline_without_gemini_offers_free_web_search(bot: Bot, settings: Settings) -> None:
    """البحث المجاني لا يحتاج مفتاح Gemini، فالأزرار تظهر دائماً."""

    async def run() -> List[Dict[str, Any]]:
        update = FakeUpdate("")
        update.effective_chat.id = 42  # type: ignore[attr-defined]
        context = FakeContext()
        await bot.run_pipeline(update, context, "سؤال لا وجود له في الأرشيف", force_web=False)  # type: ignore[arg-type]
        return context.bot.messages

    messages = asyncio.run(run())
    assert "هل تريد البحث في الويب" in messages[-1]["text"]


def test_pipeline_says_off_when_web_search_disabled(settings: Settings) -> None:
    """عند إغلاق WEB_SEARCH وحده يُخبر المستخدم بذلك."""
    create_archive(settings.archive_db_path, ["سجل واحد عن المياه"])
    local = settings.replace(web_search_enabled=False)
    state = StateManager(local)
    bot = Bot(
        local,
        state,
        ArchiveReader(local),
        GeminiClient(local, state),
        CloudflareAIClient(local, state),
    )

    async def run() -> List[Dict[str, Any]]:
        update = FakeUpdate("")
        update.effective_chat.id = 42  # type: ignore[attr-defined]
        context = FakeContext()
        await bot.run_pipeline(update, context, "سؤال لا وجود له في الأرشيف", force_web=False)  # type: ignore[arg-type]
        return context.bot.messages

    messages = asyncio.run(run())
    assert "البحث الخارجي غير مفعّل" in messages[-1]["text"]
