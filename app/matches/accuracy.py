"""مقارنة حقول التذكرة بالقيم الصحيحة (يستخدمها سكربتا التقييم).

المقارنة تُطبّق نفس التوحيد المستخدم في التخزين: أسماء الفرق بعد الأسماء
المستعارة، الدوري بعد التوحيد، والتوقع بعد توحيد الصيغة. لذلك «ريال مدريد»
تساوي «Real Madrid»، و«o2,5» تساوي «O2.5».
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from app.matches.model import normalize_pick
from app.matches.teams import canonical_league, name_key

FIELDS = ("date", "time", "league", "home", "away", "pick", "odds")

LABELS = {
    "date": "التاريخ",
    "time": "الوقت",
    "league": "الدوري",
    "home": "الفريق 1",
    "away": "الفريق 2",
    "pick": "التوقع",
    "odds": "الأودد",
}


def same_field(field: str, expected: str, actual: str) -> bool:
    """هل القيمتان متساويتان بعد التوحيد المناسب للحقل؟"""
    expected = str(expected or "").strip()
    actual = str(actual or "").strip()
    if not expected:
        return False
    if field in ("home", "away"):
        a, b = name_key(expected), name_key(actual)
        if a and b:
            return a == b
        return expected.lower() == actual.lower()
    if field == "league":
        return canonical_league(expected).lower() == canonical_league(actual).lower()
    if field == "pick":
        return normalize_pick(expected) == normalize_pick(actual)
    if field == "odds":
        try:
            return abs(float(expected.replace(",", ".")) - float(actual.replace(",", "."))) < 0.005
        except ValueError:
            return False
    return expected == actual


def score(
    expected: Dict[str, Any], actual: Dict[str, Any], case_id: str = ""
) -> Tuple[int, int, List[Dict[str, Any]]]:
    """يقارن حقولاً متوقعة بحقول فعلية.

    يعيد ``(صحيح، مجموع، أخطاء)``. الحقل الغائب أو الفارغ في ``expected``
    لا يُحسب.
    """
    ok = 0
    total = 0
    errors: List[Dict[str, Any]] = []
    for field in FIELDS:
        wanted = expected.get(field)
        if wanted in ("", None):
            continue
        total += 1
        got = actual.get(field, "")
        if same_field(field, str(wanted), str(got)):
            ok += 1
        else:
            errors.append(
                {"id": case_id, "field": field, "expected": wanted, "actual": got}
            )
    return ok, total, errors


__all__ = ["FIELDS", "LABELS", "same_field", "score"]
