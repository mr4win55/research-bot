"""أدوات مشتركة للاختبارات: إعدادات مؤقتة وأرشيف اصطناعي.

كل الاختبارات تعمل بلا شبكة: لا تيليجرام ولا Gemini ولا Cloudflare.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import List, Sequence

import pytest

from app.config import Settings, load_settings


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    """إعدادات معزولة داخل مجلد مؤقت مع حصص صغيرة."""
    base = load_settings({})
    return base.replace(
        archive_db_path=str(tmp_path / "secretary.db"),
        archive_txt_path=str(tmp_path / "archive_dump.txt"),
        state_db_path=str(tmp_path / "bot_state.db"),
        import_dir=str(tmp_path / "archive_import"),
        telegram_bot_token="test-token",
    )


def create_archive(path: str, rows: Sequence[str], table: str = "messages") -> None:
    """ينشئ قاعدة أرشيف اصطناعية بجدول نصي واحد."""
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {table} (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "content TEXT NOT NULL, category TEXT, created_at INTEGER)"
        )
        for index, row in enumerate(rows):
            conn.execute(
                f"INSERT INTO {table} (content, category, created_at) VALUES (?,?,?)",
                (row, "عام", 1700000000 + index),
            )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def archive_rows() -> List[str]:
    """سجلات عربية بسيطة للبحث."""
    return [
        "اجتماع مع فريق المياه لمناقشة شبكة التوزيع",
        "فاتورة كهرباء شهر يناير بمبلغ 250 ريال",
        "تقرير صيانة الشبكة في حي النرجس",
        "ملاحظة عن عقد الصيانة السنوي للشبكة",
        "اجتماع متابعة مشروع المياه الجديد",
    ]
