"""واجهة جمع واحدة: منشورات القنوات العامة ثم Telethon.

هذه الواجهة تفصل ``app.app`` عن تفاصيل كل collector: استدعاء واحد يجمع
من كل المصادر المتاحة ويعيد عدد الرسائل المحفوظة.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


async def collect_all(settings: Any, archive: Any, cloudflare: Any) -> int:
    """يجمع من كل المصادر المتاحة. يعيد عدد الرسائل المحفوظة."""
    total = 0
    if getattr(settings, "channel_usernames", ()):
        try:
            from app.matches.scrape import pull_channels

            total += await pull_channels(settings, archive, cloudflare)
        except Exception as exc:  # noqa: BLE001 - فشل مصدر لا يوقف الآخر
            logger.warning("فشل سحب القنوات العامة: %s", type(exc).__name__)
    if getattr(settings, "telegram_string_session", ""):
        try:
            from app.collector.telethon_collector import collect as telethon_collect

            total += await telethon_collect(settings, archive, cloudflare)
        except Exception as exc:  # noqa: BLE001
            logger.warning("فشل سحب Telethon: %s", type(exc).__name__)
    return total


__all__ = ["collect_all"]
