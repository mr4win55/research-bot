"""اختبارات استخراج التذاكر وتخزينها وعرضها (بلا شبكة)."""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from app.config import Settings
from app.matches.model import Ticket
from app.matches.parse import parse_messages, parse_ticket
from app.matches.render import render_table
from app.matches.store import MatchStore
from app.matches.teams import canonical_team, league_label

FRENCH_IMAGE = """Cotes: 1.59
Mise: 25 500 د.م.
Gains potentiels: 40 545 د.م.
Statut: Accepté
Football . Espagne. La Liga
06 déc. 2026 (13:00)
LaLiga
Osasuna 1:0 Elche
1:0 (1:0)
Total. (3.5) Moins de 1.59
Statut: Accepté"""

ARABIC_IMAGE = """الفرص 1.79 :الرهان 3000 ج.م
مبول مقبول كرة القدم. بطولة اسبانيا. مثال
06.12.2026 (05:15 م)
ريال مدريد VS نادي كرة القدم أتلتيك بيلباو
مجموع 1. أكثر من (1) 1.79
الحالة: مقبول"""

AD_CAPTION = """عاش رجالة 🔥
Code 🚀 BHQPF
سجل بكود برومو HKM2 واستفد من بونص 5000 درهم
https://example.com/register"""


def test_parse_french_ticket() -> None:
    """تذكرة فرنسية: التاريخ والدوري والفريقان والأودد."""
    tickets = parse_ticket(AD_CAPTION, FRENCH_IMAGE, "قناة", "1", "2026-12-06 12:00")
    assert len(tickets) == 1
    ticket = tickets[0]
    assert ticket.date == "2026-12-06"
    assert ticket.time == "13:00"
    assert ticket.league == "La Liga"
    assert ticket.country == "Spain"
    assert ticket.home == "Osasuna"
    assert ticket.away == "Elche"
    assert ticket.pick == "U3.5"
    assert ticket.odds == "1.59"
    assert ticket.confidence == "high"


def test_parse_arabic_ticket() -> None:
    """تذكرة بوصف عربي: الأسماء الإنجليزية والتوقع موحّد."""
    tickets = parse_ticket("ريال مدريد تفوز اليوم", ARABIC_IMAGE, "قناة", "2")
    assert len(tickets) == 1
    ticket = tickets[0]
    assert ticket.home == "Real Madrid"
    assert ticket.away == "Athletic Bilbao"
    assert ticket.pick == "O1"
    assert ticket.odds == "1.79"
    assert ticket.date == "2026-12-06"


def test_ads_do_not_become_tickets() -> None:
    """الإعلانات والأكواد لا تُنتج تذاكر."""
    assert parse_ticket(AD_CAPTION, "", "قناة", "3") == []


def test_parse_messages_dedupes() -> None:
    """نفس التذكرة من نفس القناة مرة واحدة."""
    message = {
        "channel": "قناة",
        "msg_key": "9",
        "raw": AD_CAPTION,
        "image": FRENCH_IMAGE,
        "posted": "2026-12-06 12:00",
    }
    tickets = parse_messages([message, message])
    assert len(tickets) == 1


def test_team_alias_and_league_label() -> None:
    """توحيد الأسماء العربية إلى الإنجليزية."""
    assert canonical_team("نادي كرة القدم أتلتيك بيلباو")[0] == "Athletic Bilbao"
    assert canonical_team("ريال مدريد")[0] == "Real Madrid"
    assert league_label("Espagne", "LaLiga") == "La Liga (Spain)"


def _ticket(**changes: Any) -> Ticket:
    base = dict(
        date="2026-12-06",
        time="15:15",
        league="La Liga",
        home="Real Madrid",
        away="Barcelona",
        market="1X2",
        pick="1",
        odds="1.90",
        channel="قناة",
        msg_key="1",
        confidence="high",
    )
    base.update(changes)
    return Ticket(**base)


def test_store_sync_and_shown(settings: Settings) -> None:
    """الحفظ مرة واحدة، والمعروض لا يعود في العرض التالي."""
    store = MatchStore(settings)
    try:
        result = store.sync([_ticket(), _ticket(pick="X", odds="2.10")])
        assert result["new"] == 2
        assert len(store.rows()) == 2
        store.mark_shown([row["id"] for row in store.rows()])
        assert store.rows() == []
        assert len(store.rows(include_shown=True)) == 2
        # التحديث لا يعيد إظهار المعروض
        store.sync([_ticket()])
        assert store.rows() == []
    finally:
        store.close()


def test_store_apply_fix(settings: Settings) -> None:
    """الإكمال يملأ الحقل الفارغ ويعلّم الصف."""
    store = MatchStore(settings)
    try:
        store.sync([_ticket(time="", odds="")])
        row = store.rows(include_shown=True)[0]
        assert row["time"] == ""
        store.apply_fix(int(row["id"]), {"time": "16:00", "odds": "1.75"})
        partial = store.rows(include_shown=True)[0]
        assert partial["time"] == "16:00"
        # إكمال جزئي يبقى قابلاً للمحاولة مرة أخرى
        assert partial["fixed"] == 0
        store.apply_fix(int(row["id"]), {"odds": "1.80"}, complete=True)
        fixed = store.rows(include_shown=True)[0]
        assert fixed["fixed"] == 1
    finally:
        store.close()


def test_accepts_date_in_other_formats() -> None:
    """التاريخ يُقبل إذا ظهر في دليل البحث بأي صيغة."""
    from app.matches.enrich import _date_in_evidence

    assert _date_in_evidence("2026-12-10", "Fixture 10 December 2026 at 20:00")
    assert _date_in_evidence("2026-12-10", "match on 10/12/2026")
    assert not _date_in_evidence("2026-12-10", "no date here")


def test_table_command_uses_archive(settings: Settings, tmp_path: Any) -> None:
    """أمر /table يقرأ الأرشيف ويرسل جدولاً، ثم لا يكرره."""
    import asyncio
    import sqlite3

    from app.ai.cloudflare import CloudflareAIClient
    from app.ai.gemini import GeminiClient
    from app.archive.reader import ArchiveReader
    from app.handlers.bot import Bot
    from app.storage.state import StateManager
    from tests.test_flow import FakeContext, FakeUpdate, FakeMessage

    archive_path = str(tmp_path / "secretary.db")
    conn = sqlite3.connect(archive_path)
    try:
        conn.execute(
            "CREATE TABLE messages (msg_id INTEGER PRIMARY KEY, channel_title TEXT, "
            "raw_text TEXT, image_desc TEXT, created_at INTEGER)"
        )
        conn.execute(
            "INSERT INTO messages VALUES (1,'قناة الاختبار',?,?,1700000000)",
            ("ريال مدريد تفوز", FRENCH_IMAGE),
        )
        conn.commit()
    finally:
        conn.close()

    local = settings.replace(archive_db_path=archive_path)
    state = StateManager(local)
    archive = ArchiveReader(local)
    bot = Bot(
        local,
        state,
        archive,
        GeminiClient(local, state),
        CloudflareAIClient(local, state),
    )
    context = FakeContext()
    context.args = []
    update = FakeUpdate(FakeMessage("/table"))
    update.effective_chat.id = 42
    asyncio.run(bot.cmd_table(update, context))
    sent = "\n".join(item["text"] for item in context.bot.messages)
    assert "تذاكر" in sent
    assert "Osasuna" in sent
    # العرض الثاني لا يعيد نفس التذكرة
    context.bot.messages.clear()
    asyncio.run(bot.cmd_table(update, context))
    sent = "\n".join(item["text"] for item in context.bot.messages)
    assert "Osasuna" not in sent
    archive.close()
    state.close()
    bot.match_store.close()


def test_same_bet_from_two_channels_is_one_ticket() -> None:
    """نفس المباراة والتوقع من قناتين = تذكرة واحدة بأسماء القناتين."""
    messages = [
        {"raw": "توقع", "image": FRENCH_IMAGE, "channel": "قناة أ", "msg_key": "1"},
        {"raw": "توقع", "image": FRENCH_IMAGE, "channel": "قناة ب", "msg_key": "2"},
    ]
    tickets = parse_messages(messages)
    assert len(tickets) == 1
    assert "قناة أ" in tickets[0].channel
    assert "قناة ب" in tickets[0].channel


def test_store_merges_same_bet_with_other_odds(settings: Settings) -> None:
    """نفس التوقع بأسعار مختلفة يُدمج في صف واحد."""
    store = MatchStore(settings)
    try:
        store.sync(
            [
                Ticket(date="2026-12-06", home="A", away="B", pick="1", odds="1.50", channel="قناة أ"),
                Ticket(date="2026-12-06", home="A", away="B", pick="1", odds="1.62", channel="قناة ب"),
            ]
        )
        rows = store.rows(include_shown=True)
        assert len(rows) == 1
        assert "قناة أ" in rows[0]["channel"] and "قناة ب" in rows[0]["channel"]
    finally:
        store.close()


def test_merge_duplicates_removes_old_rows(settings: Settings) -> None:
    """صفوف قديمة بنفس المباراة والتوقع تُدمج بحقولها وقنواتها."""
    store = MatchStore(settings)
    try:
        store.sync(
            [
                Ticket(date="2026-12-06", home="A", away="B", pick="1", odds="1.50", time="", channel="قناة أ"),
                Ticket(date="2026-12-06", home="A", away="B", pick="1", odds="", time="18:00", channel="قناة ب"),
            ]
        )
        removed = store.merge_duplicates()
        rows = store.rows(include_shown=True)
        assert removed == 0  # sync دمجها أصلاً
        assert len(rows) == 1
        assert rows[0]["time"] == "18:00"
    finally:
        store.close()


def test_different_picks_collapse_into_one_row(settings: Settings) -> None:
    """ markets مختلفة (1 وBTTS وO2.5) تُجمع في صف واحد مع كل توقع."""
    store = MatchStore(settings)
    try:
        store.sync(
            [
                Ticket(date="2026-12-06", home="A", away="B", pick="1", odds="1.50", time="15:00", channel="قناة أ"),
                Ticket(date="2026-12-06", home="B", away="A", pick="BTTS", odds="1.80", time="16:00", channel="قناة ب"),
                Ticket(date="2026-12-06", home="A", away="B", pick="O2.5", odds="1.90", time="15:00", channel="قناة ج"),
            ]
        )
        assert len(store.rows(include_shown=True)) == 3
        removed = store.merge_duplicates()
        removed += store.collapse_matches()
        assert removed == 2
        rows = store.rows(include_shown=True)
        assert len(rows) == 1
        assert "1 1.50" in rows[0]["pick"]
        assert "BTTS 1.80" in rows[0]["pick"]
        assert "O2.5 1.90" in rows[0]["pick"]
    finally:
        store.close()


def test_same_pick_from_channels_merges(settings: Settings) -> None:
    """نفس التوقع من قنوات مختلفة يُدمج (قنوات مجمعة)."""
    store = MatchStore(settings)
    try:
        store.sync(
            [
                Ticket(date="2026-12-06", home="A", away="B", pick="1", odds="1.50", channel="قناة أ"),
                Ticket(date="2026-12-06", home="B", away="A", pick="1", odds="1.50", channel="قناة ب"),
            ]
        )
        assert len(store.rows(include_shown=True)) == 2
        removed = store.merge_duplicates()
        rows = store.rows(include_shown=True)
        assert removed == 1
        assert len(rows) == 1
        assert "قناة أ" in rows[0]["channel"] and "قناة ب" in rows[0]["channel"]
    finally:
        store.close()


def test_milan_and_inter_milan_are_distinct(settings: Settings) -> None:
    """Milan وInter Milan فريقان مختلفان، لا يُدمجان."""
    from app.matches.teams import same_team

    assert not same_team("Milan", "Inter Milan")
    # "Inter" وحده هو Inter Milan (اسم معروف)، لا نعتبره خطأ
    store = MatchStore(settings)
    try:
        store.sync(
            [
                Ticket(date="2026-12-06", home="Milan", away="Parma", pick="1", odds="1.60", channel="قناة أ"),
                Ticket(date="2026-12-06", home="Inter Milan", away="Parma", pick="X", odds="1.60", channel="قناة ب"),
            ]
        )
        assert len(store.rows(include_shown=True)) == 2
        removed = store.merge_duplicates() + store.collapse_matches()
        assert removed == 0
        assert len(store.rows(include_shown=True)) == 2
    finally:
        store.close()


def test_reversed_teams_are_one_ticket(settings: Settings) -> None:
    """نفس المباراة بترتيب معكوس تُدمج في صف واحد."""
    store = MatchStore(settings)
    try:
        store.sync(
            [
                Ticket(date="2026-12-06", home="Real Madrid", away="Bayern Munich", pick="BTTS", odds="2.91", channel="قناة أ"),
                Ticket(date="2026-12-06", home="Bayern Munich", away="Real Madrid", pick="BTTS", odds="2.91", channel="قناة ب"),
            ]
        )
        assert len(store.rows(include_shown=True)) == 2
        removed = store.merge_duplicates()
        assert removed == 1
        assert len(store.rows(include_shown=True)) == 1
    finally:
        store.close()


def test_atletico_with_connector_same_team() -> None:
    """Atlético de Madrid وAtletico Madrid فريق واحد."""
    assert canonical_team("Atlético de Madrid")[0] == "Atletico Madrid"
    assert canonical_team("Atletico Madrid")[0] == "Atletico Madrid"


def test_render_chunks() -> None:
    """الجدول يُقسَّم إلى رسائل قصيرة."""
    rows: List[Dict[str, Any]] = [
        {"id": index, "date": "2026-12-06", "time": "15:15", "league": "La Liga",
         "home": "Real Madrid", "away": "Barcelona", "pick": "1", "odds": "1.90",
         "confidence": "high"}
        for index in range(65)
    ]
    messages = render_table(rows, "تذاكر")
    assert len(messages) >= 1
    assert all(len(item) < 4000 for item in messages)


@pytest.mark.parametrize(
    "stamp,expected",
    [
        ("05:15 م", "17:15"),
        ("05.15 م", "17:15"),
        ("05:15م", "17:15"),
        ("05:15 ص", "05:15"),
        ("07:45 ص", "07:45"),
        ("12:30 م", "12:30"),
        ("12:30 ص", "00:30"),
        ("12:00 م", "12:00"),
        ("12:00 ص", "00:00"),
        ("19:05", "19:05"),
        ("05:15 PM", "17:15"),
        ("05:15 am", "05:15"),
        ("12:00 AM", "00:00"),
        ("12:00 PM", "12:00"),
    ],
)
def test_time_converts_meridiem_to_24h(stamp: str, expected: str) -> None:
    """«05:15 م» تصبح 17:15 لا 05:15، و«12:30 ص» تصبح 00:30."""
    image = (
        f"06.12.2026 ({stamp})\n"
        "ريال مدريد VS اتلتيك بيلباو\n"
        "مجموع 1. أكثر من (1) 1.79\n"
        "الحالة: مقبول"
    )
    tickets = parse_ticket("", image, "قناة", "t-1", "2026-12-06")
    assert len(tickets) == 1
    assert tickets[0].time == expected
