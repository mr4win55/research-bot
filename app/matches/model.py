"""نموذج التذكرة: الحقول النظيفة التي نعرضها للمستخدم.

مفتاحان للتجميع:
- ``match_key``: المباراة نفسها (الفريقان بعد التوحيد + اليوم)، بلا توقع.
- ``dedupe_key``: المباراة + اليوم + السوق + التوقع الموحّد.
  هو المفتاح الوحيد الذي يمنع تكرار نفس التوقع من عدة قنوات.

الوقت ليس جزءاً من المفتاح: القنوات تنشر نفس التوقع بأوقات مختلفة
(19:00 و19:05)، فيُدمج الوقت كحقل عرض في الصف الباقي.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

# الحقول التي إن غابت نطلب من الذكاء الاصطناعي إكمالها
REQUIRED = ("date", "home", "away", "pick")


def _name_key(name: str) -> str:
    """مفتاح اسم مطبّع (من جدول الأسماء المستعارة)."""
    from app.matches.teams import name_key

    return name_key(name)


def normalize_pick(pick: str, market: str = "") -> str:
    """يوحّد صيغة التوقع: حروف كبيرة، بلا مسافات، فاصلة عشرية بنقطة.

    أمثلة: ``o2,5`` ← ``O2.5``، ``dc 1x`` ← ``DC1X``، ``1.50`` يبقى أودداً.
    """
    text = str(pick or market or "").strip().upper()
    text = text.replace("،", " ").replace(",", ".")
    text = " ".join(text.split())
    if text.startswith(("AH", "DC", "O", "U")) or text in ("BTTS", "X", "1", "2", "12", "1X", "X2"):
        head, _, tail = text.partition(" ")
        return head + tail
    return text.replace(" ", "")


def match_key_for(home: str, away: str, date: str) -> str:
    """مفتاح المباراة: الفريقان بعد التوحيد + اليوم."""
    return "|".join(
        (
            f"h:{_name_key(home)}",
            f"a:{_name_key(away)}",
            f"d:{str(date or '').strip()}",
        )
    )


def dedupe_key_for(
    home: str, away: str, date: str, time: str = "", market: str = "", pick: str = ""
) -> str:
    """مفتاح واحد لمنع التكرار: الفريقان + اليوم + السوق + التوقع الموحّد.

    ``time`` مقبول للتوقيع لكنه لا يدخل المفتاح (انظر شرح الوحدة أعلاه).
    """
    return "|".join(
        (
            match_key_for(home, away, date),
            f"m:{str(market or '').strip().upper()}",
            f"p:{normalize_pick(pick, market)}",
        )
    )


@dataclass
class Ticket:
    """تذكرة واحدة: مباراة + توقع + أودد."""

    date: str = ""
    time: str = ""
    country: str = ""
    league: str = ""
    home: str = ""
    away: str = ""
    market: str = ""
    pick: str = ""
    odds: str = ""
    stake: str = ""
    status: str = ""
    channel: str = ""
    msg_key: str = ""
    confidence: str = "low"
    note: str = ""
    raw: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)
    # كل المصادر التي نشرت هذا التوقع: قناة + معرّف رسالة + وقت النشر
    sources: List[Dict[str, str]] = field(default_factory=list)

    def dedupe_key(self) -> str:
        """مفتاح منع التكرار: نفس المباراة ونفس التوقع، من أي قناة."""
        return dedupe_key_for(self.home, self.away, self.date, self.time, self.market, self.pick)

    def match_key(self) -> str:
        """مفتاح المباراة بلا توقع (يجمع كل أسواق المباراة)."""
        return match_key_for(self.home, self.away, self.date)

    def source(self) -> Dict[str, str]:
        """مصدر واحد لهذه التذكرة."""
        return {
            "channel": self.channel,
            "msg_key": self.msg_key,
            "posted": str(self.extra.get("posted") or ""),
            "pick": self.pick,
            "odds": self.odds,
        }

    def missing(self) -> List[str]:
        """الحقول الناقصة التي تحتاج إكمالاً أو تصحيحاً."""
        return [name for name in REQUIRED if not str(getattr(self, name)).strip()]

    def as_row(self) -> Dict[str, str]:
        """صف جاهز للحفظ في قاعدة التذاكر."""
        return {
            "date": self.date,
            "time": self.time,
            "country": self.country,
            "league": self.league,
            "home": self.home,
            "away": self.away,
            "market": self.market,
            "pick": self.pick,
            "odds": self.odds,
            "stake": self.stake,
            "status": self.status,
            "channel": self.channel,
            "msg_key": self.msg_key,
            "confidence": self.confidence,
            "note": self.note,
            "raw": self.raw[:500],
            "dedupe_key": self.dedupe_key(),
            "match_key": self.match_key(),
        }


__all__ = [
    "REQUIRED",
    "Ticket",
    "dedupe_key_for",
    "match_key_for",
    "normalize_pick",
]
