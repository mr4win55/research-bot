"""اختبارات النتائج وتسوية التوقعات وإحصاءات القنوات."""

from __future__ import annotations

import asyncio
from typing import Any, List

import pytest

from app.ai.cloudflare import CloudflareAIClient
from app.ai.gemini import GeminiClient
from app.archive.reader import ArchiveReader
from app.config import Settings
from app.handlers.bot import Bot
from app.matches.model import Ticket
from app.matches.results import LOSS, UNKNOWN, WIN, parse_result_args, parse_score, settle
from app.matches.store import MatchStore
from app.storage.state import StateManager
from tests.conftest import create_archive
from tests.test_flow import FakeChat, FakeContext, FakeMessage, FakeUpdate


def test_settle_winner_markets() -> None:
    """1 وX و2 والفرصة المزدوجة."""
    assert settle("1", "1X2", 2, 1) == WIN
    assert settle("1", "1X2", 1, 2) == LOSS
    assert settle("X", "1X2", 1, 1) == WIN
    assert settle("2", "1X2", 0, 3) == WIN
    assert settle("DC1X", "DC", 1, 1) == WIN
    assert settle("DC1X", "DC", 0, 2) == LOSS
    assert settle("X2", "DC", 0, 1) == WIN


def test_settle_totals_and_btts() -> None:
    """أكثر/أقل من وكلا الفريقين يسجلان."""
    assert settle("O2.5", "TOTAL", 2, 1) == WIN
    assert settle("O2.5", "TOTAL", 1, 1) == LOSS
    assert settle("U3.5", "TOTAL", 2, 1) == WIN
    assert settle("U3.5", "TOTAL", 3, 1) == LOSS
    assert settle("BTTS", "BTTS", 2, 2) == WIN
    assert settle("BTTS", "BTTS", 2, 0) == LOSS


def test_settle_handicap_and_correct_score() -> None:
    """الإعاقة الآسيوية والنتيجة الصحيحة."""
    assert settle("AH1 -1", "AH", 3, 1) == WIN
    assert settle("AH1 -1", "AH", 1, 1) == LOSS
    assert settle("AH1 -1", "AH", 2, 1) == UNKNOWN  # استرداد
    assert settle("AH2 1.5", "AH", 1, 2) == WIN
    assert settle("CS 2-1", "CS", 2, 1) == WIN
    assert settle("CS 2-1", "CS", 1, 1) == LOSS


def test_settle_keeps_unknown() -> None:
    """بلا نتيجة أو بتوقع غير مفهوم: لا تخمين."""
    assert settle("1", "1X2", None, 1) == UNKNOWN
    assert settle("", "", 1, 0) == UNKNOWN
    assert settle("شيء غامض", "", 1, 0) == UNKNOWN


def test_parse_score_and_args() -> None:
    """صيغ إدخال النتيجة المقبولة والقديمة."""
    assert parse_score("2-1") == (2, 1)
    assert parse_score("0:3") == (0, 3)
    assert parse_score("بلا نتيجة") is None

    pipe = parse_result_args(["2026-12-06", "|", "Real", "Madrid", "|", "Barcelona", "|", "2-1"])
    assert pipe == {
        "date": "2026-12-06",
        "home": "Real Madrid",
        "away": "Barcelona",
        "home_goals": 2,
        "away_goals": 1,
    }
    vs = parse_result_args(["2026-12-06", "ريال", "مدريد", "vs", "برشلونة", "2-1"])
    assert vs and vs["home"] == "ريال مدريد" and vs["home_goals"] == 2
    middle = parse_result_args(["Real", "Madrid", "2-0", "Barcelona"])
    assert middle and middle["away"] == "Barcelona" and middle["home_goals"] == 2
    assert parse_result_args([]) is None
    assert parse_result_args(["بلا رقم"]) is None


def _ticket(**changes: Any) -> Ticket:
    base = dict(
        date="2026-12-06",
        home="Real Madrid",
        away="Barcelona",
        market="1X2",
        pick="1",
        odds="1.90",
        channel="قناة أ",
        msg_key="1",
    )
    base.update(changes)
    return Ticket(**base)


def test_store_settles_win_and_loss(settings: Settings) -> None:
    """نتيجة واحدة تسوّي توقعين من قناتين."""
    store = MatchStore(settings)
    try:
        store.sync(
            [
                _ticket(channel="قناة أ", msg_key="1", pick="1"),
                _ticket(channel="قناة ب", msg_key="2", pick="X"),
            ]
        )
        saved = store.save_result("2026-12-06", "ريال مدريد", "برشلونة", 2, 0)
        assert saved["home"] == "Real Madrid"
        counts = store.settle_all()
        assert counts["wins"] == 1 and counts["losses"] == 1
        stats = {row["channel"]: row for row in store.channel_stats()}
        assert stats["قناة أ"]["wins"] == 1
        assert stats["قناة أ"]["settled"] == 1
        assert stats["قناة ب"]["wins"] == 0
        assert stats["قناة ب"]["settled"] == 1
    finally:
        store.close()


def test_store_keeps_unknown_without_result(settings: Settings) -> None:
    """بلا نتيجة: كل التوقعات غير معروفة."""
    store = MatchStore(settings)
    try:
        store.sync([_ticket()])
        counts = store.settle_all()
        assert counts["unknown"] == 1
        stats = store.channel_stats()[0]
        assert stats["settled"] == 0
        assert stats["wins"] == 0
    finally:
        store.close()


def test_store_matches_reversed_fixture(settings: Settings) -> None:
    """النتيجة المسجلة بترتيب معكوس تسوّي التوقع الصحيح."""
    store = MatchStore(settings)
    try:
        # النتيجة الحقيقية: Real Madrid 1 - 2 Barcelona، كتبتها قناة بالترتيب المعكوس
        store.sync([_ticket(home="Barcelona", away="Real Madrid", pick="1")])
        store.save_result("2026-12-06", "Real Madrid", "Barcelona", 1, 2)
        assert store.settle_all()["wins"] == 1
    finally:
        store.close()


def test_store_result_update_keeps_one_row(settings: Settings) -> None:
    """تحديث النتيجة يستبدل الصف ولا يكرره."""
    store = MatchStore(settings)
    try:
        store.sync([_ticket(pick="1")])
        store.save_result("2026-12-06", "Real Madrid", "Barcelona", 2, 0)
        store.save_result("2026-12-06", "Real Madrid", "Barcelona", 0, 3)
        assert len(store.results()) == 1
        assert store.settle_all()["losses"] == 1
    finally:
        store.close()


def _bot(settings: Settings) -> Bot:
    create_archive(settings.archive_db_path, ["نص أرشيف"])
    state = StateManager(settings)
    archive = ArchiveReader(settings)
    return Bot(
        settings,
        state,
        archive,
        GeminiClient(settings, state),
        CloudflareAIClient(settings, state),
    )


class FakeUser:
    def __init__(self, user_id: int = 7) -> None:
        self.id = user_id


def test_result_command_saves_and_settles(settings: Settings) -> None:
    """/result من المشرف يسجّل النتيجة ويعرض التسوية."""
    bot = _bot(settings)
    try:
        bot.match_store.sync([_ticket(channel="قناة أ", pick="1")])
        update = FakeUpdate(FakeMessage("/result"))
        update.effective_user = FakeUser()  # type: ignore[attr-defined]
        context = FakeContext()
        context.args = ["2026-12-06", "Real", "Madrid", "vs", "Barcelona", "2-1"]
        asyncio.run(bot.cmd_result(update, context))  # type: ignore[arg-type]
        text = context.bot.messages[-1]["text"]
        assert "نتيجة مسجلة" in text
        assert "2-1" in text
        assert "1 صحيحة" in text
        assert len(bot.match_store.results()) == 1
    finally:
        bot.match_store.close()


def test_result_command_rejects_non_admin(settings: Settings) -> None:
    """ADMIN_USER_ID يقفل أمر النتائج على غيره."""
    local = settings.replace(admin_user_ids=frozenset({999}))
    bot = _bot(local)
    try:
        update = FakeUpdate(FakeMessage("/result"))
        update.effective_user = FakeUser(7)  # type: ignore[attr-defined]
        context = FakeContext()
        context.args = ["2026-12-06", "Real", "Madrid", "vs", "Barcelona", "2-1"]
        asyncio.run(bot.cmd_result(update, context))  # type: ignore[arg-type]
        assert "للمشرف" in context.bot.messages[-1]["text"]
        assert bot.match_store.results() == []
    finally:
        bot.match_store.close()


def test_result_command_needs_parseable_input(settings: Settings) -> None:
    """/result بلا نتيجة واضحة يشرح الصيغة بلا حفظ."""
    bot = _bot(settings)
    try:
        update = FakeUpdate(FakeMessage("/result"))
        update.effective_user = FakeUser()  # type: ignore[attr-defined]
        context = FakeContext()
        context.args = ["كلام", "بلا", "نتيجة"]
        asyncio.run(bot.cmd_result(update, context))  # type: ignore[arg-type]
        assert "اكتب النتيجة هكذا" in context.bot.messages[-1]["text"]
        assert bot.match_store.results() == []
    finally:
        bot.match_store.close()


def test_stats_command_lists_channels(settings: Settings) -> None:
    """/stats يعرض لكل قناة: التوقعات، المحسومة، الصحيحة، والنسبة."""
    bot = _bot(settings)
    try:
        bot.match_store.sync(
            [
                _ticket(channel="قناة أ", msg_key="1", pick="1"),
                _ticket(channel="قناة أ", msg_key="2", pick="X"),
            ]
        )
        bot.match_store.save_result("2026-12-06", "Real Madrid", "Barcelona", 2, 0)
        update = FakeUpdate(FakeMessage("/stats"))
        context = FakeContext()
        asyncio.run(bot.cmd_stats(update, context))  # type: ignore[arg-type]
        text = "\n".join(item["text"] for item in context.bot.messages)
        assert "نجاح التوقعات لكل قناة" in text
        assert "قناة أ: 2 توقع | 2 محسومة | 1 صحيحة | 50.0%" in text
    finally:
        bot.match_store.close()


def test_stats_command_without_tickets(settings: Settings) -> None:
    """/stats بلا توقعات يرد برسالة قصيرة بلا خطأ."""
    bot = _bot(settings)
    try:
        update = FakeUpdate(FakeMessage("/stats"))
        context = FakeContext()
        asyncio.run(bot.cmd_stats(update, context))  # type: ignore[arg-type]
        assert "لا توجد توقعات" in context.bot.messages[-1]["text"]
    finally:
        bot.match_store.close()
