"""اختبار استيراد النسخ الاحتياطية والتحقق من صلاحيتها."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from app.archive.reader import ArchiveReader
from app.config import Settings


@pytest.fixture()
def reader(settings: Settings) -> ArchiveReader:
    return ArchiveReader(settings)


def test_rejects_non_sqlite_file_named_db(reader: ArchiveReader, tmp_path: Path) -> None:
    fake = tmp_path / "backup.db"
    fake.write_text("هذا ليس ملف قاعدة بيانات", encoding="utf-8")
    assert reader.import_file(str(fake), "backup.db") == "invalid"
    assert not os.path.exists(reader.backup_db)


def test_rejects_truncated_sqlite_header(reader: ArchiveReader, tmp_path: Path) -> None:
    broken = tmp_path / "broken.sqlite"
    broken.write_bytes(b"SQLite format 3\x00" + b"\x00" * 4)
    assert reader.import_file(str(broken), "broken.sqlite") == "invalid"


def test_imports_valid_sqlite_backup(reader: ArchiveReader, tmp_path: Path) -> None:
    source = tmp_path / "real.db"
    conn = sqlite3.connect(source)
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, content TEXT)")
    conn.execute("INSERT INTO messages (content) VALUES ('سجل تجريبي')")
    conn.commit()
    conn.close()

    assert reader.import_file(str(source), "real.db") == "db"
    assert os.path.exists(reader.backup_db)


def test_imports_txt_backup(reader: ArchiveReader, tmp_path: Path) -> None:
    source = tmp_path / "dump.txt"
    source.write_text("كتلة أولى\n\nكتلة ثانية", encoding="utf-8")
    assert reader.import_file(str(source), "dump.txt") == "txt"
    assert os.path.exists(reader.backup_txt)


def test_unsupported_extension_is_skipped(reader: ArchiveReader, tmp_path: Path) -> None:
    other = tmp_path / "notes.md"
    other.write_text("نص", encoding="utf-8")
    assert reader.import_file(str(other), "notes.md") == "skip"
