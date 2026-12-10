"""اختبارات المفتاح الموحّد وجدول المصادر والترحيل غير الهدّام."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.config import Settings
from app.matches.model import Ticket, dedupe_key_for, match_key_for, normalize_pick
from app.matches.store import MatchStore


def _ticket(**changes: object) -> Ticket:
    base = dict(
        date="2026-12-06",
        time="15:15",
        league="La Liga",
        home="Real Madrid",
        away="Barcelona",
        market="1X2",
        pick="1",
        odds="1.90",
        channel="قناة أ",
        msg_key="1",
        confidence="high",
    )
    base.update(changes)
    return Ticket(**base)  # type: ignore[arg-type]


def test_dedupe_key_unifies_team_spellings() -> None:
    """نفس المباراة والتوقع بمختلف التهجئات = مفتاح واحد."""
    arabic = _ticket(home="ريال مدريد", away="برشلونة")
    latin = _ticket(home="Real Madrid", away="Barcelona")
    short = _ticket(home="ريال", away="برشلونه")
    assert arabic.dedupe_key() == latin.dedupe_key() == short.dedupe_key()
    assert arabic.match_key() == latin.match_key()


def test_dedupe_key_separates_pick_and_day() -> None:
    """التوقع واليوم يفصلان المفتاح، والوقت لا يفصله."""
    base = _ticket()
    assert base.dedupe_key() != _ticket(pick="X").dedupe_key()
    assert base.dedupe_key() != _ticket(date="2026-12-07").dedupe_key()
    assert base.dedupe_key() == _ticket(time="20:00").dedupe_key()


def test_pick_normalization() -> None:
    """صيغ التوقع المختلفة تُوحّد قبل بناء المفتاح."""
    assert normalize_pick("o2,5") == "O2.5"
    assert normalize_pick("O2.5") == "O2.5"
    assert normalize_pick("dc 1x") == "DC1X"
    assert normalize_pick(" btts ") == "BTTS"
    assert dedupe_key_for("A", "B", "2026-12-06", market="TOTAL", pick="o2,5") == dedupe_key_for(
        "A", "B", "2026-12-06", market="TOTAL", pick="O2.5"
    )
    assert match_key_for("ريال مدريد", "برشلونة", "2026-12-06") == match_key_for(
        "Real Madrid", "Barcelona", "2026-12-06"
    )


def test_sync_keeps_every_source(settings: Settings) -> None:
    """نفس التوقع من قناتين = صف واحد ومصدران محفوظان."""
    store = MatchStore(settings)
    try:
        store.sync(
            [
                _ticket(channel="قناة أ", msg_key="10"),
                _ticket(channel="قناة ب", msg_key="20", odds="1.95"),
            ]
        )
        rows = store.rows(include_shown=True)
        assert len(rows) == 1
        sources = store.sources(int(rows[0]["id"]))
        assert {item["channel"] for item in sources} == {"قناة أ", "قناة ب"}
        assert {item["msg_key"] for item in sources} == {"10", "20"}
        assert all(item["captured_at"] > 0 for item in sources)
    finally:
        store.close()


def test_merge_and_collapse_do_not_drop_sources(settings: Settings) -> None:
    """الدمج والتجميع ينقلان المصادر إلى الصف الباقي."""
    store = MatchStore(settings)
    try:
        store.sync(
            [
                _ticket(channel="قناة أ", msg_key="1", pick="1"),
                _ticket(channel="قناة ب", msg_key="2", pick="BTTS", odds="1.80"),
                _ticket(channel="قناة ج", msg_key="3", pick="O2.5", odds="1.90"),
            ]
        )
        assert store.sources_count() == 3
        store.merge_duplicates()
        store.collapse_matches()
        rows = store.rows(include_shown=True)
        assert len(rows) == 1
        sources = store.sources(int(rows[0]["id"]))
        assert {item["channel"] for item in sources} == {"قناة أ", "قناة ب", "قناة ج"}
        assert store.sources_count() == 3
    finally:
        store.close()


def test_parse_messages_keeps_sources_of_duplicates() -> None:
    """الدمج في الذاكرة يحفظ مصدر كل قناة."""
    from tests.test_matches import FRENCH_IMAGE

    from app.matches.parse import parse_messages

    messages = [
        {"raw": "توقع", "image": FRENCH_IMAGE, "channel": "قناة أ", "msg_key": "1", "posted": "2026-12-06 12:00"},
        {"raw": "توقع", "image": FRENCH_IMAGE, "channel": "قناة ب", "msg_key": "2", "posted": "2026-12-06 12:05"},
    ]
    tickets = parse_messages(messages)
    assert len(tickets) == 1
    channels = {item["channel"] for item in tickets[0].sources}
    assert channels == {"قناة أ", "قناة ب"}
    assert {item["posted"] for item in tickets[0].sources} == {"2026-12-06 12:00", "2026-12-06 12:05"}


def _old_database(path: Path) -> None:
    """ينشئ قاعدة بالشكل القديم: بلا match_key وبلا ticket_sources."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE tickets (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "dedupe_key TEXT NOT NULL UNIQUE, date TEXT NOT NULL DEFAULT '', "
            "time TEXT NOT NULL DEFAULT '', country TEXT NOT NULL DEFAULT '', "
            "league TEXT NOT NULL DEFAULT '', home TEXT NOT NULL DEFAULT '', "
            "away TEXT NOT NULL DEFAULT '', market TEXT NOT NULL DEFAULT '', "
            "pick TEXT NOT NULL DEFAULT '', odds TEXT NOT NULL DEFAULT '', "
            "stake TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT '', "
            "channel TEXT NOT NULL DEFAULT '', msg_key TEXT NOT NULL DEFAULT '', "
            "confidence TEXT NOT NULL DEFAULT 'low', note TEXT NOT NULL DEFAULT '', "
            "raw TEXT NOT NULL DEFAULT '', fixed INTEGER NOT NULL DEFAULT 0, "
            "shown_at INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO tickets (dedupe_key, date, time, league, home, away, market, "
            "pick, odds, channel, msg_key, confidence, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "2026-12-06|real madrid|barcelona|1",
                "2026-12-06",
                "15:15",
                "La Liga",
                "Real Madrid",
                "Barcelona",
                "1X2",
                "1",
                "1.90",
                "قناة أ، قناة ب",
                "77",
                "high",
                1700000000,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def test_migration_builds_key_and_sources_without_deleting(settings: Settings, tmp_path: Path) -> None:
    """الترحيل يبني المفتاح الجديد ويعبّئ المصادر ويحفظ الصفوف."""
    db_path = tmp_path / "data" / "matches.db"
    _old_database(db_path)
    local = settings.replace(state_db_path=str(tmp_path / "data" / "bot_state.db"))

    store = MatchStore(local)
    try:
        rows = store.rows(include_shown=True)
        assert len(rows) == 1  # لا حذف
        row = rows[0]
        assert row["dedupe_key"] == dedupe_key_for(
            "Real Madrid", "Barcelona", "2026-12-06", "15:15", "1X2", "1"
        )
        assert row["match_key"] == match_key_for("Real Madrid", "Barcelona", "2026-12-06")
        sources = store.sources(int(row["id"]))
        assert {item["channel"] for item in sources} == {"قناة أ", "قناة ب"}
        assert all(item["msg_key"] == "77" for item in sources)
        assert store.migration["sources_added"] == 2
    finally:
        store.close()


def test_migration_is_idempotent(settings: Settings, tmp_path: Path) -> None:
    """تشغيل الترحيل مرة ثانية لا يغيّر شيئاً."""
    db_path = tmp_path / "data" / "matches.db"
    _old_database(db_path)
    local = settings.replace(state_db_path=str(tmp_path / "data" / "bot_state.db"))

    first = MatchStore(local)
    first.close()
    second = MatchStore(local)
    try:
        assert second.migration["keys_updated"] == 0
        assert second.migration["sources_added"] == 0
        assert second.sources_count() == 2
    finally:
        second.close()
