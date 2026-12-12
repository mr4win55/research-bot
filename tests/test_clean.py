"""اختبارات تنظيف الصفوف الخردة وتذكير النتائج الناقصة."""

from __future__ import annotations

from app.config import Settings
from app.matches.model import Ticket
from app.matches.parse import _is_junk_team
from app.matches.store import MatchStore


def test_junk_team_names_are_detected() -> None:
    """أسماء OCR الوهمية تُرفض، والأسماء الحقيقية تمر."""
    assert _is_junk_team("لاعب")
    assert _is_junk_team("مصرفي")
    assert _is_junk_team("Player")
    assert _is_junk_team("غير معروف")
    assert not _is_junk_team("Osasuna")
    assert not _is_junk_team("Real Madrid")


def test_delete_junk_removes_bad_rows(settings: Settings) -> None:
    """الصفوف الخردة تُحذف، والتذكرة السليمة تبقى."""
    store = MatchStore(settings)
    try:
        store.sync(
            [
                Ticket(date="2026-12-06", home="لاعب", away="Elche", pick="U3.5"),
                Ticket(date="2026-12-06", home="Osasuna", away="Elche", pick="U3.5"),
            ]
        )
        assert store.delete_junk() == 1
        rows = store.rows("", True)
        assert len(rows) == 1
        assert rows[0]["home"] == "Osasuna"
    finally:
        store.close()


def test_pending_results_lists_past_matches(settings: Settings) -> None:
    """مباراة مضت بلا نتيجة تظهر في قائمة التذكير."""
    store = MatchStore(settings)
    try:
        store.sync([Ticket(date="2020-01-01", home="A Team", away="B Team", pick="1")])
        pending = store.pending_results()
        assert pending
        assert pending[0]["home"] == "A Team"
    finally:
        store.close()
