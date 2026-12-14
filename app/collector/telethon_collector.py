"""قراءة قنوات تيليجرام مباشرة (بما فيها الخاصة) عبر Telethon userbot.

يقرأ كل القنوات المشترك بها الحساب (dialogs) إضافة إلى القنوات المضبوطة في
البيئة، ويستخرج نص الصور (OCR) من المنشورات التي فيها صورة.

يتطلب: TELEGRAM_API_ID, TELEGRAM_API_HASH, TELEGRAM_STRING_SESSION.
"""

from __future__ import annotations

import logging
from typing import Any, List

logger = logging.getLogger(__name__)


def _has_image(message: Any) -> bool:
    """هل الرسالة صورة (photo أو ملف نوعه صورة)؟"""
    if getattr(message, "photo", None):
        return True
    document = getattr(message, "document", None)
    mime = (getattr(document, "mime_type", "") or "") if document is not None else ""
    return mime.startswith("image/")


def _username_of(entity: Any) -> str:
    """اسم القناة بلا @ وبحروف صغيرة (فارغ للقنوات الخاصة)."""
    return (getattr(entity, "username", "") or "").strip().lstrip("@").lower()


def _queue_ref(entity: Any, source: str, msg_id: Any) -> str:
    """مرجع صورة مُؤجّلة: اسم القناة إن وُجد وإلا معرّفها، مع معرّف الرسالة."""
    import json

    username = _username_of(entity)
    # القناة الخاصة بلا اسم: نحفظ معرّفها رقماً، لأن Telethon يرفض
    # سلسلة أرقام في get_entity (يفسّرها كرقم هاتف).
    channel: Any = username or (
        int(source) if str(source).lstrip("-").isdigit() else str(source)
    )
    return json.dumps(
        {"channel": channel, "message": int(msg_id) if msg_id is not None else 0},
        ensure_ascii=False,
    )


def _cursor_key(entity: Any, source: str) -> str:
    """مفتاح مؤشر القناة: اسمها إن وُجد وإلا معرّفها."""
    return _username_of(entity) or str(source)


async def _read_cursor(cloudflare: Any, key: str) -> int:
    """آخر معرّف رسالة قُرئت في القناة. 0 إن لم يتوفر مخزن الحالة."""
    state = getattr(cloudflare, "state", None)
    getter = getattr(state, "aget_channel_cursor", None)
    if getter is None:
        return 0
    try:
        return int(await getter(key) or 0)
    except Exception as exc:  # noqa: BLE001 - المؤشر لا يكسر السحب
        logger.warning("تعذر قراءة مؤشر القناة: %s", type(exc).__name__)
        return 0


async def _write_cursor(cloudflare: Any, key: str, message_id: int) -> None:
    """يحفظ آخر معرّف رسالة قُرئت في القناة."""
    state = getattr(cloudflare, "state", None)
    setter = getattr(state, "aset_channel_cursor", None)
    if setter is None:
        return
    try:
        await setter(key, int(message_id))
    except Exception as exc:  # noqa: BLE001
        logger.warning("تعذر حفظ مؤشر القناة: %s", type(exc).__name__)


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

    from app.concurrency import run_db

    target_ids: List[Any] = list(getattr(settings, "source_channel_ids", ()) or ())
    names = usernames if usernames is not None else getattr(settings, "channel_usernames", ())
    names = [str(name) for name in (names or ())]
    configured = {name.strip().lstrip("@").lower() for name in names if not name.lstrip("-").isdigit()}

    client = TelegramClient(StringSession(session), api_id, api_hash)
    total = 0
    try:
        await client.connect()
        if not await client.is_user_authorized():
            logger.warning("جلسة Telethon غير مخوّلة.")
            return 0

        # 1) القنوات المشترك بها الحساب: تشمل القنوات بلا اسم (خاصة)
        channels: List[Any] = []
        try:
            dialogs = await client.get_dialogs(limit=100)
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر جلب قائمة القنوات: %s", type(exc).__name__)
            dialogs = []
        for dialog in dialogs:
            entity = getattr(dialog, "entity", None)
            if entity is None:
                continue
            if not (getattr(entity, "broadcast", False) or getattr(entity, "megagroup", False)):
                continue
            if _username_of(entity) and _username_of(entity) in configured:
                continue  # ستُقرأ من القائمة المضبوطة، بلا تكرار
            channels.append(entity)
        # 2) القنوات المضبوطة في البيئة أو المكتشفة
        channels.extend(target_ids)
        channels.extend(names)

        if not channels:
            logger.info("Telethon: لا توجد قنوات للقراءة.")
            return 0
        logger.info("Telethon: قراءة %d قناة", len(channels))

        for channel in channels:
            try:
                entity = await client.get_entity(channel)
                title = getattr(entity, "title", None) or str(channel)
                source = str(getattr(entity, "id", channel))
                cursor_key = _cursor_key(entity, source)
                cursor = await _read_cursor(cloudflare, cursor_key)
                # الجديد فقط: كل ما بعد آخر رسالة قُرئت في هذه القناة
                msgs = await client.get_messages(entity, limit=50, min_id=cursor)
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر قراءة القناة %s: %s", channel, type(exc).__name__)
                continue
            highest = cursor
            failed = False
            for msg in msgs:
                body = (getattr(msg, "message", None) or "").strip()
                msg_id = getattr(msg, "id", None)
                has_image = _has_image(msg)
                # لا نعيد OCR لصورة سبق استخراج نصها (توفيراً للحصة)
                if msg_id is not None:
                    try:
                        existing = await run_db(
                            archive.channel_message_content, source, msg_id
                        )
                    except Exception:  # noqa: BLE001
                        existing = None
                    if existing is not None and (
                        not has_image or "[نص مستخرج من الصورة" in existing
                    ):
                        continue
                img_text = ""
                # محرك محلي (PaddleOCR) أو نماذج الرؤية — أيهما متاح
                ocr_ready = cloudflare is not None and bool(
                    getattr(cloudflare, "ocr_ready", False)
                )
                image_key = f"tg:{source}:{msg_id}"
                if has_image and ocr_ready:
                    try:
                        data = await client.download_media(msg, bytes)
                        if data:
                            from app.matches.scrape import image_mime

                            img_text = (
                                await cloudflare.ocr_image(
                                    data, image_mime(data), key=image_key
                                )
                                or ""
                            )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "OCR صورة Telethon فشل: %s: %s",
                            type(exc).__name__,
                            str(exc)[:200],
                        )
                if (
                    has_image
                    and not img_text
                    and cloudflare is not None
                    and getattr(cloudflare, "configured", False)
                    and (
                        not ocr_ready
                        or getattr(cloudflare, "last_error", "")
                        in ("daily_limit", "blocked")
                    )
                ):
                    # الحصة انتهت: نؤجل الصورة إلى الطابور بدل ضياعها
                    from app.collector.ocr_queue import enqueue

                    await enqueue(
                        getattr(cloudflare, "state", None),
                        image_key,
                        "tg",
                        _queue_ref(entity, source, msg_id),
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
                        archive.ingest_channel_message, title, msg_id, posted, body
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("حفظ رسالة Telethon فشل: %s", type(exc).__name__)
                    ok = False
                if ok:
                    total += 1
                else:
                    # لا نتقدم بالمؤشر فوق رسالة لم تُحفظ: تُعاد في السحب القادم
                    failed = True
                if msg_id is not None and int(msg_id) > highest:
                    highest = int(msg_id)
            if highest > cursor and not failed:
                await _write_cursor(cloudflare, cursor_key, highest)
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

