"""استخراج تفاصيل من نتائج الأرشيف لبناء استعلام بحث خارجي.

الفكرة: بعد البحث المحلي، نأخذ أقوى السجلات ونستخرج منها الأرقام والتواريخ
والعبارات المسمّاة (قرار، عقد، فاتورة...) والكلمات المميزة، ثم نبني بها
استعلام الويب. الاستخراج محلي بالكامل بلا أي استدعاء خارجي أو تكلفة.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Sequence, Tuple

_AR = "\u0600-\u06FF"
_WORD = f"{_AR}\\w"

DATE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:19|20)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}\b"),
    re.compile(r"\b\d{1,2}[-/.]\d{1,2}[-/.](?:19|20)?\d{2}\b"),
    re.compile(r"\b(?:19|20)\d{2}\b"),
)
NUMBER = re.compile(r"\d{2,}")
LABEL = re.compile(
    rf"(?:قرار|عقد|فاتورة|طلب|مشروع|شركة|مؤسسة|هيئة|وزارة|بلدية|اتفاقية|رقم)"
    rf"\s+[{_WORD}]+(?:\s+[{_WORD}]+)?"
)
QUOTED = re.compile(r"[«\"]([^»\"]{3,60})[»\"]")
TOKEN = re.compile(rf"[{_WORD}]{{4,}}")

STOPWORDS = frozenset(
    {
        "اجتماع", "تقرير", "ملاحظة", "مناقشة", "متابعة", "شهر", "السنة", "العام",
        "اليوم", "الأسبوع", "الماضي", "القادم", "الجديد", "الجديدة", "عن", "مع",
        "هذا", "هذه", "ذلك", "التي", "الذي", "كان", "كانت", "تم", "يتم", "إلى",
        "على", "في", "من", "أن", "إن", "كما", "بعد", "قبل", "بين", "حول", "خلال",
    }
)

MAX_HITS = 5


def _clean(text: str) -> str:
    """يوحّد الفراغات ويقصّ النص."""
    return re.sub(r"\s+", " ", text or "").strip()


def _add(target: List[str], value: str, limit: int) -> None:
    """يضيف قيمة فريدة حتى الحد المطلوب."""
    value = _clean(value)
    if value and value not in target and len(target) < limit:
        target.append(value)


def extract_details(
    hits: Sequence[Dict[str, Any]],
    keywords: Iterable[str] = (),
    limit_sources: int = MAX_HITS,
) -> Dict[str, List[str]]:
    """يستخرج الأرقام والتواريخ والعبارات والكلمات المميزة من أفضل السجلات."""
    numbers: List[str] = []
    dates: List[str] = []
    phrases: List[str] = []
    terms: List[str] = []
    frequency: Dict[str, int] = {}

    for hit in list(hits)[:limit_sources]:
        text = _clean(str(hit.get("text") or ""))
        if not text:
            continue
        found_dates: List[str] = []
        for pattern in DATE_PATTERNS:
            for match in pattern.findall(text):
                _add(found_dates, match, 8)
                _add(dates, match, 6)
        for match in NUMBER.findall(text):
            if any(match in date for date in found_dates):
                continue
            if re.fullmatch(r"(?:19|20)\d{2}", match):
                continue
            _add(numbers, match, 8)
        for match in LABEL.findall(text):
            _add(phrases, match, 6)
        for match in QUOTED.findall(text):
            _add(phrases, match, 6)
        for token in TOKEN.findall(text):
            if token in STOPWORDS:
                continue
            frequency[token] = frequency.get(token, 0) + 1

    for keyword in keywords:
        if keyword:
            _add(terms, keyword, 8)
    for token, _count in sorted(frequency.items(), key=lambda item: (-item[1], -len(item[0]))):
        _add(terms, token, 8)

    return {"numbers": numbers, "dates": dates, "phrases": phrases, "terms": terms}


def build_web_query(
    query: str, details: Dict[str, List[str]], max_chars: int = 220
) -> Tuple[str, List[str]]:
    """يبني استعلام الويب من السؤال الأصلي + التفاصيل المستخرجة.

    يعيد ``(الاستعلام، القطع المضافة)``. لا يكرر شيئاً موجوداً في السؤال.
    """
    base = _clean(query)
    added: List[str] = []
    seen_words = set(re.findall(rf"[{_WORD}]+", base))
    parts: List[str] = [base]

    for group in ("phrases", "numbers", "dates", "terms"):
        for value in details.get(group) or []:
            if value in added:
                continue
            candidate = base + " " + " ".join(added + [value])
            if len(candidate) > max_chars:
                continue
            tokens = set(re.findall(rf"[{_WORD}]+", value))
            if value in base or (tokens and tokens <= seen_words):
                continue
            added.append(value)
            seen_words |= tokens

    if added:
        parts.append(" ".join(added))
    return _clean(" ".join(parts))[:max_chars], added


def needs_external(hits: Sequence[Dict[str, Any]], minimum: int = 2) -> bool:
    """هل نتائج الأرشيف ناقصة؟ (أقل من ``minimum`` سجلات حقيقية مطابقة)."""
    real = [hit for hit in hits if not hit.get("context_neighbor")]
    return len(real) < minimum


__all__ = ["extract_details", "build_web_query", "needs_external"]
