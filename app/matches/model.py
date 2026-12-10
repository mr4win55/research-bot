"""نموذج التذكرة: الحقول النظيفة التي نعرضها للمستخدم."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

# الحقول التي إن غابت نطلب من الذكاء الاصطناعي إكمالها
REQUIRED = ("date", "home", "away", "pick")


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

    def dedupe_key(self) -> str:
        """مفتاح منع التكرار: نفس المباراة ونفس التوقع، من أي قناة."""
        from app.matches.teams import name_key

        parts = [
            self.date,
            name_key(self.home),
            name_key(self.away),
            (self.pick or self.market).lower(),
        ]
        return "|".join(p.strip() for p in parts)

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
        }


__all__ = ["Ticket", "REQUIRED"]
