"""إرسال رسائل تيليجرام بأمان.

* يحدّ الطول الكلي ثم يقسّم الرسالة بنفس دالة التقسيم السابقة.
* يحاول Markdown، وإن فشل التحليل يعيد الإرسال نصاً عادياً.
* يعالج ``RetryAfter`` (FloodWait) بعدد محاولات محدود وانتظار محدود.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, List, Optional

from telegram.constants import ParseMode
from telegram.error import RetryAfter, TelegramError

from app.formatting import cap_reply, split_telegram_message

logger = logging.getLogger(__name__)

MAX_RETRY_WAIT = 15
MAX_SEND_ATTEMPTS = 3


async def _send_chunk(
    bot: Any,
    chat_id: int,
    text: str,
    markup: Optional[Any] = None,
    parse_mode: Optional[str] = ParseMode.MARKDOWN,
) -> bool:
    """يرسل مقطعاً واحداً مع إعادة المحاولة عند FloodWait والرجوع لنص عادي."""
    payload: dict = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }
    if markup is not None:
        payload["reply_markup"] = markup
    if parse_mode:
        payload["parse_mode"] = parse_mode

    attempt = 0
    while attempt < MAX_SEND_ATTEMPTS:
        attempt += 1
        try:
            await bot.send_message(**payload)
            return True
        except RetryAfter as exc:
            wait = min(int(getattr(exc, "retry_after", 1) or 1) + 1, MAX_RETRY_WAIT)
            if attempt >= MAX_SEND_ATTEMPTS:
                logger.warning("تيليجرام طلب انتظاراً طويلاً (%ss) — تم التخلي عن الإرسال", wait)
                return False
            logger.info("FloodWait من تيليجرام: انتظار %ss ثم إعادة المحاولة", wait)
            await asyncio.sleep(wait)
        except TelegramError:
            if payload.pop("parse_mode", None) is not None:
                # فشل تحليل Markdown: أعد الإرسال كنص عادي
                continue
            raise
    return False


async def send_text(
    bot: Any,
    chat_id: int,
    text: str,
    markup: Optional[Any] = None,
    parse_mode: Optional[str] = ParseMode.MARKDOWN,
) -> List[str]:
    """يرسل نصاً طويلاً مقسّماً، والأزرار فقط مع المقطع الأخير."""
    capped = cap_reply(text)
    chunks = split_telegram_message(capped)
    for index, chunk in enumerate(chunks):
        chunk_markup = markup if index == len(chunks) - 1 else None
        await _send_chunk(bot, chat_id, chunk, chunk_markup, parse_mode)
    return chunks


async def send_plain(bot: Any, chat_id: int, text: str) -> None:
    """يرسل نصاً بسيطاً بلا تنسيق (يُستخدم لرسائل الحالة القصيرة)."""
    try:
        await bot.send_message(chat_id=chat_id, text=text, disable_web_page_preview=True)
    except TelegramError as exc:
        logger.warning("تعذر إرسال رسالة قصيرة: %s", type(exc).__name__)


__all__ = ["send_text", "send_plain"]
