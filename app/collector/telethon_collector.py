"""قراءة قنوات تيليجرام مباشرة (بما فيها الخاصة) عبر Telethon userbot.

يتطلب: TELEGRAM_API_ID, TELEGRAM_API_HASH, TELEGRAM_STRING_SESSION.
"""

from __future__ import annotations

import logging
from typing import Any, List

logger = logging.getLogger(__name__)


async def collect(
    settings: Any, archive: Any, cloudflare: Any, usernames: Any = None
) -> int:
    """يقرأ رسائل القنوات ويحفظها. ``usernames`` قائمة مدمجة اختيارية."""
    api_id = int(getattr(settings, "telegram_api_id", 0) or 0)
    api_hash = (getattr(settings, "telegram_api_hash", "") or "").strip()
    session = (getattr(settings, "telegram_string_session", "") or "").strip()
    if not (api_id and api_hash and session):
        return 0

    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except Exception as exc:  # noqa: BLE001
        logger.warning("Telethon غير متاح: %s", type(exc).__name__)
        return 0

    channels: List[Any] = []
    channels.extend(list(getattr(settings, "source_channel_ids", ()) or ()))
    names = usernames if usernames is not None else getattr(settings, "channel_usernames", ())
    channels.extend(list(names or ()))
    # إذا لم تُحدد قنوات، اقرأ جميع القنوات (dialogs) في الحساب
    collect_all = not channels

    from app.concurrency import run_db

    client = TelegramClient(StringSession(session), api_id, api_hash)
    total = 0
    try:
        await client.connect()
        if not await client.is_user_authorized():
            logger.warning("جلسة Telethon غير مخوّلة.")
            return 0
        if collect_all:
            try:
                dialogs = await client.get_dialogs(limit=100)
                channels = [d.entity for d in dialogs if (getattr(d.entity, "broadcast", False) or getattr(d.entity, "megagroup", False))][:30]
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر جلب قائمة القنوات: %s", type(exc).__name__)
                channels = []

        for channel in channels:
            try:
                entity = await client.get_entity(channel)
                title = getattr(entity, "title", None) or str(channel)
                source = str(getattr(entity, "id", channel))
                msgs = await client.get_messages(entity, limit=50)
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر قراءة القناة %s: %s", channel, type(exc).__name__)
                continue
            for msg in msgs:
                body = (getattr(msg, "message", None) or "").strip()
                img_text = ""
                if getattr(msg, "photo", None) and cloudflare is not None and getattr(cloudflare, "configured", False):
                    try:
                        data = await client.download_media(msg, bytes)
                        if data:
                            from app.matches.scrape import image_mime

                            img_text = (
                                await cloudflare.ocr_image(data, image_mime(data)) or ""
                            )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "OCR صورة Telethon فشل: %s: %s",
                            type(exc).__name__,
                            str(exc)[:200],
                        )
                if img_text:
                    body = (body + "\n[نص مستخرج من الصورة: " + img_text + "]").strip()
                if not body:
                    continue
                posted = ""
                if getattr(msg, "date", None):
                    posted = msg.date.strftime("%Y-%m-%d %H:%M")
                try:
                    ok = await run_db(
                        archive.ingest_channel_message, title, getattr(msg, "id", None), posted, body
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("حفظ رسالة Telethon فشل: %s", type(exc).__name__)
                    ok = False
                if ok:
                    total += 1
    except Exception as exc:  # noqa: BLE001
        logger.warning("Telethon collect فشل: %s", type(exc).__name__)
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
    logger.info("Telethon: %d رسالة محفوظة", total)
    return total


__all__ = ["collect"]