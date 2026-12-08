"""معالجات أزرار البحث الخارجي (الموافقة والإلغاء)."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from app.handlers.base import HandlerBase
from app.telegram_io import send_plain

logger = logging.getLogger(__name__)


class CallbacksMixin(HandlerBase):
    """يستقبل ضغطات الأزرار ويستكمل البحث الخارجي."""

    _CONFIRM_ACTIONS = {"ext_yes", "web"}
    _CANCEL_ACTIONS = {"ext_no", "cancel"}

    async def on_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """يعالج ``ext_yes``/``ext_no`` (ويقبل أسماء الأزرار القديمة)."""
        query = update.callback_query
        if not query or not self.is_allowed(update):
            return
        try:
            await query.answer()
        except TelegramError:
            pass
        data = query.data or ""
        if ":" not in data:
            return
        action, token = data.split(":", 1)
        chat_id = update.effective_chat.id if update.effective_chat else 0
        pending = await self.state.apop_pending(token, chat_id)
        try:
            await query.edit_message_reply_markup(reply_markup=None)
        except TelegramError:
            pass

        if action in self._CANCEL_ACTIONS:
            await send_plain(context.bot, chat_id, "تم الاكتفاء بالأرشيف.")
            return
        if action not in self._CONFIRM_ACTIONS:
            return
        if not pending:
            await send_plain(
                context.bot,
                chat_id,
                "انتهت صلاحية الطلب، أرسل سؤالك مجدداً أو ابدأه بـ `بحث:`.",
            )
            return
        await self.run_pipeline(update, context, pending, force_web=True)


__all__ = ["CallbacksMixin"]
