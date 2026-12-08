"""اختبارات البحث في الأرشيف: FTS5، الترتيب، السياق المجاور، ومسار المسح."""

from __future__ import annotations

from typing import List

import pytest

from app.archive.index import FtsIndex
from app.archive.reader import ArchiveReader
from app.config import Settings
from tests.conftest import create_archive


@pytest.fixture()
def reader(settings: Settings, archive_rows: List[str]) -> ArchiveReader:
    create_archive(settings.archive_db_path, archive_rows)
    return ArchiveReader(settings)


def test_fts_index_is_built_and_used(reader: ArchiveReader) -> None:
    result = reader.search("المياه")
    assert result["mode"] == "fts"
    assert result["hits"], "يجب أن يجد البحث سجلات عن المياه"
    assert "المياه" in result["hits"][0]["text"]
    assert reader.index.doc_count() >= 5


def test_fts_ranking_prefers_more_matches(reader: ArchiveReader) -> None:
    result = reader.search("المياه الشبكة")
    assert result["hits"]
    # السجل الذي يجمع الكلمتين يجب أن يتقدّم
    assert result["hits"][0]["score"] >= 2


def test_context_neighbour_is_attached(reader: ArchiveReader) -> None:
    result = reader.search("كهرباء")
    neighbours = [hit for hit in result["hits"] if hit["context_neighbor"]]
    assert neighbours, "يجب إضافة الصف المجاور كسياق"


def test_overview_mode_returns_recent_records(reader: ArchiveReader) -> None:
    result = reader.search("ملخص الأرشيف")
    assert result["overview"] is True
    assert result["hits"]
    assert result["stats"], "النظرة الشاملة تعرض إحصاءات الجداول"


def test_scan_fallback_when_fts_unavailable(
    reader: ArchiveReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FtsIndex, "open", lambda self: False)
    result = reader.search("المياه")
    assert result["mode"] == "scan"
    assert result["hits"]
    assert "المياه" in result["hits"][0]["text"]


def test_missing_archive_returns_empty(settings: Settings) -> None:
    reader = ArchiveReader(settings)
    result = reader.search("أي شيء")
    assert result["hits"] == []
    assert result["real"] == 0


def test_ingest_updates_index_incrementally(reader: ArchiveReader) -> None:
    reader.search("اختبار")  # يبني الفهرس
    assert reader.ingest_channel_message("قناة", 10, "2024-01-01 10:00", "تقرير جديد عن المياه")
    result = reader.search("تقرير جديد")
    assert result["mode"] == "fts"
    assert any("تقرير جديد" in hit["text"] for hit in result["hits"])


def test_edited_channel_message_replaces_old_text(reader: ArchiveReader) -> None:
    reader.search("اختبار")
    reader.ingest_channel_message("قناة", 11, "2024-01-01", "نص قديم عن الصيانة")
    reader.ingest_channel_message("قناة", 11, "2024-01-01", "نص محدّث عن الكهرباء")
    result = reader.search("الكهرباء")
    texts = " ".join(hit["text"] for hit in result["hits"])
    assert "نص محدّث" in texts
    assert "نص قديم" not in texts


def test_ingest_does_not_trigger_full_reindex(
    reader: ArchiveReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader.search("اختبار")
    calls: list = []
    monkeypatch.setattr(
        reader.index, "index_source", lambda *args, **kwargs: calls.append(args) or 0
    )
    reader.ingest_channel_message("قناة", 99, "2024-02-02", "خبر جديد عن الكهرباء")
    result = reader.search("الكهرباء")
    assert calls == [], "إدخال رسالة قناة يجب ألا يعيد بناء الفهرس كاملاً"
    assert any("خبر جديد" in hit["text"] for hit in result["hits"])


def test_read_only_archive_is_still_searchable(settings: Settings, archive_rows: List[str]) -> None:
    import os

    create_archive(settings.archive_db_path, archive_rows)
    os.chmod(settings.archive_db_path, 0o444)
    try:
        reader = ArchiveReader(settings)
        result = reader.search("المياه")
        assert result["hits"]
    finally:
        os.chmod(settings.archive_db_path, 0o644)


def test_diagnose_reports_real_records(reader: ArchiveReader) -> None:
    report = reader.diagnose()
    assert "يقرأ من داخل الأرشيف" in report
    assert "جدول messages" in report
