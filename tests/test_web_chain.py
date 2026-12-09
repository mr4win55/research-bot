"""اختبار سلسلة الثلاث خطوات: أرشيف ← استعلام ويب مستخرج ← ترتيب الرد."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest

from app.ai.cloudflare import CloudflareAIClient
from app.ai.gemini import GeminiClient
from app.archive.extract import build_web_query, extract_details, needs_external
from app.archive.reader import ArchiveReader
from app.config import Settings, load_settings
from app.handlers.bot import Bot
from app.storage.state import StateManager
from tests.conftest import create_archive

from tests.test_flow import FakeBot, FakeContext, FakeMessage, FakeUpdate


def test_details_extract_numbers_dates_and_phrases() -> None:
    hits = [
        {
            "text": "قرار رقم 4412 بتاريخ 2024-03-11 الصادر من وزارة المياه بخصوص عقد الصيانة",
            "context_neighbor": False,
        }
    ]
    details = extract_details(hits)

    assert "4412" in details["numbers"]
    assert "2024-03-11" in details["dates"]
    assert any("قرار" in phrase for phrase in details["phrases"])


def test_web_query_adds_details_without_repeating_query() -> None:
    details = {
        "numbers": ["4412"],
        "dates": ["2024-03-11"],
        "phrases": ["قرار رقم"],
        "terms": ["الصيانة"],
    }

    query, added = build_web_query("قرار المياه", details)

    assert query.startswith("قرار المياه")
    assert "4412" in added and "4412" in query
    assert "2024-03-11" in query
    assert added.count("4412") == 1


def test_web_query_respects_length_budget() -> None:
    details = {
        "numbers": ["123456789", "987654321"],
        "dates": ["2024-03-11"],
        "phrases": ["قرار رقم 4412 طويل جدا"],
        "terms": ["كلمةمميزة"],
    }

    query, _added = build_web_query("سؤال", details, max_chars=40)

    assert len(query) <= 40


def test_needs_external_only_when_few_real_hits() -> None:
    one = [{"context_neighbor": False}, {"context_neighbor": True}]
    two = [{"context_neighbor": False}, {"context_neighbor": False}]

    assert needs_external(one) is True
    assert needs_external(two) is False
    assert needs_external([]) is True


def test_flag_controls_auto_web() -> None:
    assert load_settings({}).archive_web_auto is True
    assert load_settings({"ARCHIVE_WEB_AUTO": "0"}).archive_web_auto is False
    assert load_settings({"ARCHIVE_WEB_AUTO": "1"}).archive_web_auto is True


class FakeGemini:
    """بديل Gemini بلا شبكة: يسجّل الاستعلامات ويعيد نصاً ثابتاً."""

    configured = True

    def __init__(self) -> None:
        self.queries: List[str] = []

    async def search_external(self, query: str) -> Dict[str, Any]:
        self.queries.append(query)
        return {
            "ok": True,
            "error": "",
            "text": "نتيجة ويب تجريبية",
            "sources": [{"title": "مصدر", "url": "https://example.com"}],
        }

    async def analyze_archive_and_web(
        self, query: str, bundle: str, ext: Optional[Dict[str, Any]] = None
    ) -> tuple[Optional[str], str]:
        return "تحليل يجمع الأرشيف والويب", ""


def _bot(settings: Settings, gemini: Any) -> Bot:
    create_archive(
        settings.archive_db_path,
        ["فاتورة كهرباء بمبلغ 250 ريال بتاريخ 2024-01-05"],
    )
    state = StateManager(settings)
    return Bot(settings, state, ArchiveReader(settings), gemini, CloudflareAIClient(settings, state))


def test_thin_archive_result_triggers_web_with_archive_details(settings: Settings) -> None:
    gemini = FakeGemini()
    bot = _bot(settings, gemini)
    update = FakeUpdate(FakeMessage("فاتورة كهرباء"))
    context = FakeContext()

    asyncio.run(bot.on_message(update, context))  # type: ignore[arg-type]

    assert len(gemini.queries) == 1
    assert gemini.queries[0].startswith("فاتورة كهرباء")
    assert "250" in gemini.queries[0] or "2024-01-05" in gemini.queries[0]
    text = context.bot.messages[-1]["text"]
    assert "البحث الخارجي" in text
    assert "استعلام الويب المستخرج من الأرشيف" in text
    assert "تحليل يجمع" in text


def test_auto_web_can_be_disabled(settings: Settings) -> None:
    gemini = FakeGemini()
    bot = _bot(settings.replace(archive_web_auto=False), gemini)
    update = FakeUpdate(FakeMessage("فاتورة كهرباء"))
    context = FakeContext()

    asyncio.run(bot.on_message(update, context))  # type: ignore[arg-type]

    assert gemini.queries == []
    assert "استعلام الويب" not in context.bot.messages[-1]["text"]


def test_strong_archive_result_stays_local(settings: Settings) -> None:
    gemini = FakeGemini()
    create_archive(
        settings.archive_db_path,
        [
            "اجتماع مع فريق المياه لمناقشة الشبكة",
            "اجتماع متابعة مشروع المياه الجديد",
        ],
    )
    state = StateManager(settings)
    bot = Bot(settings, state, ArchiveReader(settings), gemini, CloudflareAIClient(settings, state))
    update = FakeUpdate(FakeMessage("المياه"))
    context = FakeContext()

    asyncio.run(bot.on_message(update, context))  # type: ignore[arg-type]

    assert gemini.queries == []
    assert "البحث الخارجي" not in context.bot.messages[-1]["text"]
