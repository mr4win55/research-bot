"""أدوات النص العربي: التطبيع والتجذيع وتحليل الاستعلام.

المنطق مأخوذ من النسخة الأحدث (``research_bot_v2``) مع الحفاظ على نفس
الجذور والكلمات الموقوفة حتى تبقى نتائج البحث كما هي.
"""

from __future__ import annotations

import re
from typing import List, Tuple

BACKUP_MARK = "secretarydbbackup"
# علامة نص الصورة المستخرج: تمنع قراءة الصورة مرة أخرى
OCR_MARK = "[نص مستخرج من الصورة"

FORCE_SEARCH_PREFIXES = (
    "بحث ويب:",
    "بحث في الويب:",
    "الويب:",
    "بحث:",
    "ابحث:",
    "/web",
    "/search",
)

_DIAC = re.compile(r"[\u064B-\u0652\u0640]")
_TR = str.maketrans(
    {"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"}
)
_TOKEN = re.compile(r"[\w\u0600-\u06FF]+")

_PREFIXES = ("وال", "بال", "كال", "فال", "لل", "ال")
_SUFFIXES = ("يات", "ات", "ون", "ين", "ان", "ها", "هم", "هن", "كم", "كن", "نا", "ه", "ة", "ي")


def norm(text: str) -> str:
    """يطبّع النص: حروف صغيرة، بلا تشكيل ولا تطويل، بحروف عربية موحّدة."""
    return _DIAC.sub("", (text or "").lower()).translate(_TR)


def stem(word: str) -> str:
    """يجذّع كلمة عربية واحدة بإزالة سابقة ولواحق محدودة."""
    w = norm(word)
    for prefix in _PREFIXES:
        if w.startswith(prefix) and len(w) - len(prefix) >= 2:
            w = w[len(prefix):]
            break
    for suffix in _SUFFIXES:
        if len(w) - len(suffix) >= 3 and w.endswith(suffix):
            w = w[: -len(suffix)]
            break
    return w


def tokenize(text: str) -> List[str]:
    """يعيد كلمات النص التي طولها حرفان أو أكثر."""
    return [t for t in _TOKEN.findall(text or "") if len(t) >= 2]


def stems(text: str) -> List[str]:
    """يعيد جذور كلمات النص."""
    return [stem(t) for t in tokenize(text)]


def terms(text: str) -> str:
    """يبني سلسلة الجذور المفصولة بمسافة، وهي الصيغة المفهرسة في FTS5."""
    return " ".join(stems(text))


STOP = {
    stem(w)
    for w in (
        "في من على الى إلى عن مع هذا هذه ذلك تلك التي الذي ما ماذا كيف لماذا متى هل كان كانت أو ثم قد "
        "بعض غير بين عند حتى إذا لو لم لن لا نعم انا أنا أنت هو هي هم شيء معلومات تفاصيل لي لك به بها هات "
        "الارشيف الأرشيف كلمة ابحث بحث اعطني اعرض اظهر وريني السجل السجلات"
    ).split()
}

OVERVIEW = {
    stem(w)
    for w in (
        "ملخص ملخصات احصاء احصائيات إحصائيات احصائية اجمالي إجمالي كل جميع اخر آخر احدث أحدث حالة محتوى المحتوى "
        "جديد الجديد وضع شامل شاملة نظرة"
    ).split()
}

AI_WORDS = {
    stem(w)
    for w in "لخص لخّص حلل تحليل قارن مقارنة اشرح شرح استخرج رتب اتجاه اتجاهات نمط أنماط مشاكل مشكلة متكررة أبرز".split()
}


def parse_query(query: str) -> Tuple[List[str], bool, bool]:
    """يحلّل الاستعلام إلى ``(كلمات مفتاحية، نظرة شاملة، يحتاج تحليلاً)``.

    نفس سلوك النسخة الحالية: النظرة الشاملة تعني "لا كلمات مفتاحية صالحة"،
    ولذلك تُعدّ استعلاماً عاماً يعرض إحصاءات وسجلات حديثة.
    """
    tokens = tokenize(query)
    word_stems = [stem(t) for t in tokens]
    overview = any(s in OVERVIEW for s in word_stems)
    wants_ai = any(s in AI_WORDS for s in word_stems) or overview
    keywords: List[str] = []
    for s in word_stems:
        if s in STOP or s in OVERVIEW or s in AI_WORDS or len(s) < 2 or s in keywords:
            continue
        keywords.append(s)
    return keywords[:8], (overview or not keywords), wants_ai


def parse_force_search_query(raw: str) -> Tuple[bool, str]:
    """يفصل بادئة البحث الإجباري عن السؤال.

    يعيد ``(هل نبحث خارجياً؟، السؤال النظيف)``.
    """
    text = (raw or "").strip()
    low = text.lower()
    for prefix in FORCE_SEARCH_PREFIXES:
        if low.startswith(prefix):
            return True, text[len(prefix):].lstrip(":：- \t\n").strip()
    return False, text
