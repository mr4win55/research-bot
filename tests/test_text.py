"""اختبارات تطبيع النص العربي وتجذيع الكلمات وتحليل الاستعلام."""

from __future__ import annotations

from app.text import norm, parse_force_search_query, parse_query, stem, stems


def test_norm_removes_diacritics_and_unifies_letters() -> None:
    assert norm("أَحْمَد") == "احمد"
    assert norm("إجتماع") == "اجتماع"
    assert norm("مدرسةٌ") == "مدرسه"
    assert norm("") == ""


def test_stem_strips_prefix_and_one_suffix() -> None:
    assert stem("والكتاب") == "كتاب"
    assert stem("بالشبكة") == "شبك"
    assert stem("اجتماعات") == "اجتماع"
    # اللاحقة "ه" تُحذف إن بقي ثلاثة أحرف على الأقل (سلوك التجذيع الحالي)
    assert stem("مياه") == "ميا"
    assert stem("مدرسه") == "مدرس"


def test_stems_ignores_short_tokens() -> None:
    assert stems("من 3 في الشبكة") == ["من", "في", "شبك"]


def test_parse_query_extracts_keywords() -> None:
    keywords, overview, wants_ai = parse_query("فاتورة الكهرباء لشهر يناير")
    assert "فاتور" in keywords
    assert overview is False
    assert wants_ai is False


def test_parse_query_overview_mode() -> None:
    keywords, overview, wants_ai = parse_query("ملخص الأرشيف")
    assert keywords == []
    assert overview is True
    assert wants_ai is True


def test_parse_query_detects_analysis_words() -> None:
    keywords, overview, wants_ai = parse_query("حلل بيانات المياه")
    assert wants_ai is True
    assert overview is False
    assert "ميا" in keywords


def test_parse_query_limits_keywords_to_eight() -> None:
    keywords, _, _ = parse_query("واحد اثنان ثلاثة أربعة خمسة ستة سبعة ثمانية تسعة عشرة")
    assert len(keywords) <= 8


def test_parse_force_search_query_variants() -> None:
    assert parse_force_search_query("بحث: أسعار الذهب") == (True, "أسعار الذهب")
    assert parse_force_search_query("ابحث: الطقس") == (True, "الطقس")
    assert parse_force_search_query("/web أخبار اليوم") == (True, "أخبار اليوم")
    assert parse_force_search_query("سؤال عادي") == (False, "سؤال عادي")
