"""اختبارات تنسيق الرسائل: التقسيم، الحد الأقصى، والتهريب."""

from __future__ import annotations

from app.formatting import cap_reply, esc, render_archive, split_telegram_message


def test_split_keeps_short_text_whole() -> None:
    assert split_telegram_message("مرحباً") == ["مرحباً"]


def test_split_empty_text_returns_notice() -> None:
    assert split_telegram_message("   ") == ["لا توجد نتيجة لعرضها."]


def test_split_respects_limit() -> None:
    text = "\n\n".join("سطر رقم " + str(i) + " " * 50 for i in range(300))
    chunks = split_telegram_message(text, limit=1000)
    assert len(chunks) > 1
    assert all(len(chunk) <= 1000 for chunk in chunks)
    assert "".join(chunks).replace("\n", "") != ""


def test_split_breaks_single_long_paragraph() -> None:
    chunks = split_telegram_message("ا" * 4500, limit=1000)
    assert [len(chunk) for chunk in chunks] == [1000, 1000, 1000, 1000, 500]


def test_cap_reply_truncates_and_marks() -> None:
    capped = cap_reply("ب" * 300, limit=100)
    assert len(capped) <= 100
    assert capped.endswith("(تم اختصار الرد)")


def test_escape_markdown_specials() -> None:
    assert esc("a_b*c`d[e") == r"a\_b\*c\`d\[e"


def test_render_archive_never_leaves_raw_markdown() -> None:
    result = {
        "keywords": ["مياه"],
        "overview": False,
        "stats": [],
        "backup": None,
        "hits": [
            {
                "source": "قناة_الاختبار",
                "date": "2024-01-01",
                "category": "عام",
                "tags": "",
                "text": "نص فيه *نجمة* و_سطر_",
                "score": 2,
                "context_neighbor": False,
            }
        ],
        "real": 1,
    }
    text, found = render_archive(result, "مياه *سؤال*")
    assert found is True
    assert r"قناة\_الاختبار" in text
    assert r"\*نجمة\*" in text
