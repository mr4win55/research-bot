"""خدمة التذاكر: تحديث القاعدة من الأرشيف ثم العرض والإكمال."""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from app.config import Settings
from app.matches.enrich import Enricher
from app.matches.parse import parse_messages
from app.matches.source import read_archive_messages
from app.matches.store import MatchStore

logger = logging.getLogger(__name__)


class TicketService:
    """واجهة واحدة يستدعيها معالج تيليجرام."""

    def __init__(self, settings: Settings, store: MatchStore) -> None:
        self.settings = settings
        self.store = store
        self.last_refresh: Dict[str, int] = {}

    def refresh(self) -> Dict[str, int]:
        """يقرأ الأرشيف ويستخرج التذاكر ويحدّث القاعدة."""
        messages = read_archive_messages(self.settings)
        tickets = parse_messages(messages)
        result = self.store.sync(tickets)
        result["merged"] = self.store.merge_duplicates()
        result["collapsed"] = self.store.collapse_matches()
        result["messages"] = len(messages)
        result["parsed"] = len(tickets)
        self.last_refresh = result
        logger.info(
            "تحديث التذاكر: %d رسالة، %d تذكرة، %d جديدة",
            len(messages),
            len(tickets),
            result.get("new", 0),
        )
        return result

    def listed(self, date: str = "", include_shown: bool = False) -> List[Dict[str, Any]]:
        """التذاكر الجاهزة للعرض."""
        return self.store.rows(date=date, include_shown=include_shown)

    def enrich(self, cloudflare: Any, gemini: Any = None, limit: int = 18) -> Any:
        """يعيد كائن الإكمال لاستخدامه من المعالج غير المتزامن."""
        return Enricher(self.settings, self.store, cloudflare, gemini)


__all__ = ["TicketService"]
