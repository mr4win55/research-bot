"""طابور صور لم تُقرأ بسبب انتهاء الحصة، وإعادة المحاولة تلقائياً.

عند انتهاء حصة Cloudflare كان البوت يتخطى الصور نهائياً. الآن تُسجَّل الصورة
في ``ocr_queue`` بمفتاح ثابت ومرجع (رابط صورة أو قناة + معرّف رسالة)، ثم
تُعاد المحاولة بعد تجديد الحصة. النص الناجح يُحفظ في ذاكرة الصور، ويُضاف
إلى رسالة الأرشيف إن كانت معروفة.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 10
# عمر أقصى للصورة في الطابور: بعد 3 أيام تُحذف (تكرار المحاولة بلا جدوى)
MAX_AGE_SECONDS = 3 * 24 * 3600


async def enqueue(state: Any, key: str, source: str, ref: str) -> bool:
    """يضيف صورة إلى الطابور. لا يفعل شيئاً إن لم تكن قاعدة الحالة متاحة."""
    if state is None or not key or not ref:
        return False
    try:
        added = await state.aenqueue_ocr(key, source, ref)
    except Exception as exc:  # noqa: BLE001 - الطابور لا يكسر السحب
        logger.warning("تعذر إضافة صورة إلى الطابور: %s", type(exc).__name__)
        return False
    if added:
        logger.info("صورة مؤجلة في الطابور: %s", key[:90])
    return bool(added)


async def retry_pending(
    settings: Any,
    archive: Any,
    cloudflare: Any,
    limit: int = 0,
    budget_seconds: float = -1,
) -> int:
    """يقرأ أقدم صور الطابور ويعيد المحاولة. يعيد عدد الصور التي نجحت.

    الحد بالوقت لا بعدد ثابت: تُقرأ الصور حتى نهاية الميزانية الزمنية
    (``OCR_QUEUE_BUDGET_SECONDS``، الافتراضي 240 ثانية)، فتستفيد الدورة من
    كل وقتها المتاح بدل 5 صور فقط. ``limit`` سقف أمان لعدد الصفوف المقروءة.
    المحرك المحلي وحده يكفي: وجود Cloudflare ليس شرطاً.
    """
    state = getattr(cloudflare, "state", None)
    if state is None:
        return 0
    local_ready = bool(getattr(getattr(cloudflare, "local_ocr", None), "available", False))
    if not local_ready and not getattr(cloudflare, "configured", False):
        return 0
    if limit <= 0:
        limit = int(getattr(settings, "ocr_queue_limit", 200) or 200)
    if budget_seconds < 0:
        budget_seconds = float(getattr(settings, "ocr_queue_budget_seconds", 240) or 0)
    deadline = time.monotonic() + max(0.0, budget_seconds)
    try:
        rows = await state.apending_ocr(limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("تعذر قراءة طابور OCR: %s", type(exc).__name__)
        return 0
    if not rows:
        return 0

    done = 0
    for row in rows:
        if time.monotonic() >= deadline:
            logger.info("انتهى وقت قراءة الطابور — الباقي في الدورة القادمة")
            break
        key = str(row.get("image_key") or "")
        created = int(row.get("created_at") or 0)
        if created and time.time() - created > MAX_AGE_SECONDS:
            try:
                await state.adrop_ocr(key)
                logger.info("حذف صورة من الطابور بعد 3 أيام: %s", key[:90])
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر حذف صورة قديمة: %s", type(exc).__name__)
            continue
        text = ""
        try:
            if str(row.get("source") or "") == "url":
                text = await _from_url(cloudflare, key, str(row.get("ref") or ""))
            else:
                text = await _from_telegram(settings, cloudflare, archive, key, row)
        except Exception as exc:  # noqa: BLE001
            logger.warning("إعادة قراءة صورة مؤجلة فشلت: %s", type(exc).__name__)
        if text:
            try:
                await state.adrop_ocr(key)
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر حذف صورة من الطابور: %s", type(exc).__name__)
            done += 1
            continue
        if (
            getattr(cloudflare, "last_error", "") in ("daily_limit", "blocked")
            and not local_ready
        ):
            # الحصة ما زالت منتهية والمحرك المحلي غير متاح: نترك الباقي للدورة القادمة
            break
        try:
            attempts = await state.abump_ocr_attempt(key)
            if attempts >= MAX_ATTEMPTS:
                await state.adrop_ocr(key)
                logger.info("حذف صورة من الطابور بعد %d محاولات: %s", attempts, key[:90])
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر تحديث الطابور: %s", type(exc).__name__)
    if done:
        logger.info("قراءة صور مؤجلة: %d", done)
    return done


async def _from_url(cloudflare: Any, key: str, url: str) -> str:
    """ينزّل صورة من رابط ويقرأها."""
    if not url:
        return ""
    from app.ai import http as shared_http
    from app.matches.scrape import image_mime

    response = await shared_http.get_client().get(url)
    if response.status_code != 200:
        logger.info("تنزيل صورة مؤجلة رد %s", response.status_code)
        return ""
    data = response.content
    return await cloudflare.ocr_image(data, image_mime(data), key=key) or ""


async def _from_telegram(
    settings: Any, cloudflare: Any, archive: Any, key: str, row: Dict[str, Any]
) -> str:
    """يقرأ صورة مؤجلة من قناة تيليجرام عبر Telethon ويضيف النص للأرشيف."""
    api_id = int(getattr(settings, "telegram_api_id", 0) or 0)
    api_hash = (getattr(settings, "telegram_api_hash", "") or "").strip()
    session = (getattr(settings, "telegram_string_session", "") or "").strip()
    if not (api_id and api_hash and session):
        return ""
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except Exception as exc:  # noqa: BLE001
        logger.debug("Telethon غير متاح للطابور: %s", type(exc).__name__)
        return ""
    try:
        ref = json.loads(str(row.get("ref") or "{}"))
    except ValueError:
        return ""
    channel = ref.get("channel")
    if isinstance(channel, str) and channel.lstrip("-").isdigit():
        channel = int(channel)
    message_id = int(ref.get("message") or 0)
    if not channel or not message_id:
        return ""

    from app.concurrency import run_db
    from app.matches.scrape import image_mime

    client = TelegramClient(StringSession(session), api_id, api_hash)
    text = ""
    try:
        await client.connect()
        if not await client.is_user_authorized():
            return ""
        if isinstance(channel, int):
            # get_entity بالمعرّف الرقمي يحتاج ذاكرة كيانات مليئة أولاً
            await client.get_dialogs(limit=200)
        entity = await client.get_entity(channel)
        source = str(getattr(entity, "id", channel))
        msgs = await client.get_messages(entity, ids=message_id)
        msg = msgs[0] if isinstance(msgs, list) else msgs
        if msg is None:
            return ""
        data = await client.download_media(msg, bytes)
        if not data:
            return ""
        text = await cloudflare.ocr_image(data, image_mime(data), key=key) or ""
        if text and archive is not None:
            await run_db(archive.append_ocr_text, source, message_id, text)
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
    return text


__all__ = ["MAX_AGE_SECONDS", "MAX_ATTEMPTS", "enqueue", "retry_pending"]
