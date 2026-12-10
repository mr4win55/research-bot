"""نتائج المباريات وتسوية التوقعات.

المدخل نتيجة نهائية (أهداف الفريقين)، والمخرج حالة لكل توقع:
``win`` أو ``loss`` أو ``unknown``. لا تخمين: توقع غير مفهوم، أو مباراة
بلا نتيجة، أو تعادل في إعاقة آسيوية = ``unknown``.

يدعم: 1 / X / 2، فرصة مزدوجة (1X وX2 و12)، أكثر/أقل من، كلا الفريقين
يسجلان (BTTS)، الإعاقة الآسيوية (AH1 -1)، والنتيجة الصحيحة (CS 2-1).
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

from app.matches.model import normalize_pick

WIN = "win"
LOSS = "loss"
UNKNOWN = "unknown"

_AH = re.compile(r"^AH([12])([-+]?\d+(?:\.\d+)?)$")
_CS = re.compile(r"^CS(\d+)-(\d+)$")
_TOTAL = re.compile(r"^([OU])(\d+(?:\.\d+)?)$")
_DOUBLE = {"1X", "X2", "12"}


def parse_score(text: str) -> Optional[Tuple[int, int]]:
    """يقرأ نتيجة بصيغة ``2-1`` أو ``2:1``."""
    match = re.search(r"(?<!\d)(\d{1,2})\s*[-:]\s*(\d{1,2})(?!\d)", text or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def settle(
    pick: str,
    market: str,
    home_goals: Optional[int],
    away_goals: Optional[int],
) -> str:
    """هل التوقع صحيح حسب النتيجة؟ يعيد ``win``/``loss``/``unknown``."""
    if home_goals is None or away_goals is None:
        return UNKNOWN
    if home_goals < 0 or away_goals < 0:
        return UNKNOWN
    key = normalize_pick(pick, market)
    if not key:
        return UNKNOWN
    total = int(home_goals) + int(away_goals)
    outcome = "1" if home_goals > away_goals else "2" if away_goals > home_goals else "X"

    if key in ("1", "X", "2"):
        return WIN if key == outcome else LOSS
    if key.startswith("DC") and key[2:] in _DOUBLE:
        return WIN if outcome in key[2:] else LOSS
    if key in _DOUBLE:
        return WIN if outcome in key else LOSS
    if key == "BTTS":
        return WIN if home_goals > 0 and away_goals > 0 else LOSS

    total_match = _TOTAL.match(key)
    if total_match:
        side, limit_text = total_match.group(1), total_match.group(2)
        limit = float(limit_text)
        if total == limit:
            return UNKNOWN  # خط كامل بلا فائض: لا فوز ولا خسارة
        if side == "O":
            return WIN if total > limit else LOSS
        return WIN if total < limit else LOSS

    ah = _AH.match(key)
    if ah:
        side = int(ah.group(1))
        handicap = float(ah.group(2))
        if side == 1:
            margin = (home_goals - away_goals) + handicap
        else:
            margin = (away_goals - home_goals) + handicap
        if margin > 0:
            return WIN
        if margin < 0:
            return LOSS
        return UNKNOWN  # تعادل في الإعاقة = استرداد

    cs = _CS.match(key)
    if cs:
        exact = home_goals == int(cs.group(1)) and away_goals == int(cs.group(2))
        return WIN if exact else LOSS

    return UNKNOWN


def parse_result_args(args: list[str]) -> Optional[Dict[str, Any]]:
    """يقرأ وسائط ``/result``.

    الصيغ المقبولة::

        /result 2026-12-06 | Real Madrid | Barcelona | 2-1
        /result 2026-12-06 Real Madrid vs Barcelona 2-1
        /result Real Madrid 2-1 Barcelona

    يعيد ``{"date", "home", "away", "home_goals", "away_goals"}`` أو ``None``.
    """
    text = " ".join(str(part) for part in (args or [])).strip()
    if not text:
        return None
    date = ""
    date_match = re.match(r"^(\d{4}-\d{2}-\d{2})\s+", text)
    if date_match:
        date = date_match.group(1)
        text = text[date_match.end() :].strip()

    # صيغة الأنابيب: فريق | فريق | نتيجة
    if "|" in text:
        parts = [part.strip() for part in text.split("|") if part.strip()]
        if len(parts) >= 3:
            score = parse_score(parts[-1])
            if score:
                return {
                    "date": date,
                    "home": parts[0],
                    "away": parts[1],
                    "home_goals": score[0],
                    "away_goals": score[1],
                }

    # نتيجة في النهاية: فريق ضد فريق 2-1
    tail = re.match(
        r"^(?P<home>.+?)\s+(?:vs|VS|Vs|ضد)\s+(?P<away>.+?)\s+"
        r"(?P<score>\d{1,2}\s*[-:]\s*\d{1,2})$",
        text,
    )
    if tail:
        score = parse_score(tail.group("score"))
        if score:
            return {
                "date": date,
                "home": tail.group("home").strip(" .-"),
                "away": tail.group("away").strip(" .-"),
                "home_goals": score[0],
                "away_goals": score[1],
            }

    # نتيجة في الوسط: فريق 2-1 فريق
    middle = re.match(
        r"^(?P<home>.+?)\s+(?P<score>\d{1,2}\s*[-:]\s*\d{1,2})\s+(?P<away>.+)$",
        text,
    )
    if middle:
        score = parse_score(middle.group("score"))
        if score:
            return {
                "date": date,
                "home": middle.group("home").strip(" .-"),
                "away": middle.group("away").strip(" .-"),
                "home_goals": score[0],
                "away_goals": score[1],
            }
    return None


def context_result(date: str, home: str, away: str, home_goals: int, away_goals: int) -> Dict[str, Any]:
    """قاموس نتيجة جاهز للتخزين أو العرض."""
    return {
        "date": date,
        "home": home,
        "away": away,
        "home_goals": int(home_goals),
        "away_goals": int(away_goals),
    }


__all__ = [
    "LOSS",
    "UNKNOWN",
    "WIN",
    "context_result",
    "parse_result_args",
    "parse_score",
    "settle",
]
