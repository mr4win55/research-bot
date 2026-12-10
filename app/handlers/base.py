"""الأسس المشتركة للمعالجات: التحقق من التصريح، الإرسال، ومؤشر الكتابة."""

from __future__ import annotations

import logging
from typing import Any, Optional

from telegram import Update
from telegram.constants import ChatAction
from telegram.error import TelegramError

from app.ai.cloudflare import CloudflareAIClient
from app.ai.gemini import GeminiClient
from app.archive.reader import ArchiveReader
from app.concurrency import ChatGate
from app.config import Settings
from app.matches.service import TicketService
from app.matches.store import MatchStore
from app.storage.state import StateManager
from app.telegram_io import send_text

logger = logging.getLogger(__name__)


class HandlerBase:
    """يحمل الخدمات المشتركة بين معالجات الأوامر والرسائل والأزرار."""

    def __init__(
        self,
        settings: Settings,
        state: StateManager,
        archive: ArchiveReader,
        gemini: GeminiClient,
        cloudflare: CloudflareAIClient,
    ) -> None:
        self.settings = settings
        self.state = state
        self.archive = archive
        self.gemini = gemini
        self.cloudflare = cloudflare
        self.gate = ChatGate()
        self.match_store = MatchStore(settings)
        self.tickets = TicketService(settings, self.match_store)

    def is_allowed(self, update: Update) -> bool:
        """هل المحادثة ضمن ``ALLOWED_CHAT_ID`` (أو القائمة فارغة)؟"""
        allowed = self.settings.allowed_chat_ids
        if not allowed:
            return True
        chat = update.effective_chat if update else None
        return bool(chat and chat.id in allowed)

    def is_admin(self, update: Update) -> bool:
        """هل المستخدم مشرف؟ ``ADMIN_USER_ID`` فارغ = نفس صلاحية المحادثة."""
        admins = self.settings.admin_user_ids
        if not admins:
            return self.is_allowed(update)
        user = getattr(update, "effective_user", None) if update else None
        return bool(user is not None and getattr(user, "id", None) in admins)

    async def reply(
        self,
        bot: Any,
        chat_id: int,
        text: str,
        markup: Optional[Any] = None,
    ) -> None:
        """يرسل نصاً مقسّماً مع الرجوع لنص عادي عند فشل التنسيق."""
        await send_text(bot, chat_id, text, markup)

    @staticmethod
    async def typing(bot: Any, chat_id: int) -> None:
        """يُظهر مؤشر "يكتب الآن" ويتجاهل أي فشل."""
        try:
            await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        except TelegramError:
            pass
        except Exception as exc:  # noqa: BLE001 - لا نُسقط المعالجة بسبب مؤشر
            logger.debug("typing failed: %s", type(exc).__name__)


__all__ = ["HandlerBase"]
