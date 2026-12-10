"""استعادة الأرشيف تلقائياً عند كل تشغيل من قناة الأرشيف.

القرص في الخطة المجانية يضيع بعد كل نشر. الحل المجاني: نُثبّت (pin) آخر
ملف نسخة في قناة الأرشيف، وعند بدء التشغيل يقرأ البوت الرسخة المثبّتة
وينزّلها ويعيد بناء الفهرس، بلا أي تدخل من المستخدم.

Bot API لا يسمح بقراءة تاريخ القناة، لكنه يعيد الرسالة المثبّتة من
``getChat``. لذلك يُثبّت البوت كل نسخة يستوردها تلقائياً.
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any, Optional

from telegram.error import TelegramError

from app.config import IMPORT_EXT
from app.archive.reader import ArchiveReader

logger = logging.getLogger(__name__)


def _backup_document(message: Optional[Any]) -> Optional[Any]:
    """يعيد مستند النسخة إن كانت الرسالة المثبّتة تحمل ملف .db صالحاً."""
    document = getattr(message, "document", None)
    if document is None:
        return None
    name = (getattr(document, "file_name", "") or "").lower()
    return document if name.endswith(IMPORT_EXT) else None


async def restore_from_channel(bot: Any, settings: Any, archive: ArchiveReader) -> str:
    """ينزّل النسخة المثبّتة في قناة الأرشيف ويستوردها.

    يعيد نصاً قصيراً يظهر في السجل وفي ``/status``.
    """
    if not settings.archive_auto_restore:
        return "الاستعادة التلقائية مغلقة (ARCHIVE_AUTO_RESTORE=0)."

    channel_id = settings.archive_channel_id
    if channel_id is None:
        return "لا توجد قناة أرشيف مضبوطة (ARCHIVE_CHANNEL_ID)."

    try:
        chat = await bot.get_chat(channel_id)
    except TelegramError as exc:
        logger.warning("تعذر قراءة قناة الأرشيف: %s", type(exc).__name__)
        return "تعذر الوصول لقناة الأرشيف (هل البوت عضو فيها؟)."

    pinned = getattr(chat, "pinned_message", None)
    document = _backup_document(pinned)
    if document is None:
        return "لا توجد نسخة .db مثبتة في قناة الأرشيف."

    os.makedirs(settings.import_dir, exist_ok=True)
    name = os.path.basename(getattr(document, "file_name", "") or "backup.db")
    tmp = os.path.join(settings.import_dir, f"restore_{uuid.uuid4().hex}_{name}")
    try:
        telegram_file = await bot.get_file(document.file_id)
        await telegram_file.download_to_drive(custom_path=tmp)
        if name.lower().endswith(".zip"):
            status = await _run(_restore_zip, settings, tmp)
        else:
            status = await _run(archive.import_file, tmp, name)
    except (TelegramError, OSError) as exc:
        logger.warning("تعذر تنزيل النسخة المثبتة: %s", type(exc).__name__)
        return "تعذر تنزيل النسخة المثبتة من القناة."
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass

    if status not in ("db", "txt", "zip"):
        return "الملف المثبّت ليس نسخة صالحة."
    try:
        info = await _run(archive.warm_index)
        return f"تمت استعادة {name}: {info.indexed_docs} سجل مفهرس."
    except Exception as exc:  # noqa: BLE001 - فشل الفهرس لا يمنع التشغيل
        logger.warning("تعذر فهرسة النسخة المستعادة: %s", type(exc).__name__)
        return f"تمت استعادة {name}، لكن تعذر تحديث الفهرس."


async def _run(func: Any, *args: Any) -> Any:
    """ينفّذ عملية SQLite متزامنة في خيط منفصل."""
    from app.concurrency import run_db

    return await run_db(func, *args)


async def pin_backup(bot: Any, message: Any) -> bool:
    """يثبّت رسالة النسخة في القناة حتى يجدها البوت بعد إعادة النشر."""
    chat_id = getattr(message, "chat_id", None)
    message_id = getattr(message, "message_id", None)
    if chat_id is None or message_id is None:
        return False
    try:
        await bot.pin_chat_message(
            chat_id=chat_id, message_id=message_id, disable_notification=True
        )
        return True
    except TelegramError as exc:
        logger.info("تعذر تثبيت النسخة (هل البوت مشرف؟): %s", type(exc).__name__)
        return False


def _restore_zip(settings: Any, zip_path: str) -> str:
    """يستخرج matches.db و archive.db من ملف zip إلى مساراتها."""
    import zipfile

    archive_path = settings.archive_db_path
    matches_dir = os.path.dirname(settings.state_db_path) or "."
    os.makedirs(matches_dir, exist_ok=True)
    matches_path = os.path.join(matches_dir, "matches.db")
    mapping = {
        os.path.basename(archive_path): archive_path,
        "matches.db": matches_path,
    }
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                base = os.path.basename(info.filename)
                if base in mapping and not info.is_dir():
                    target = mapping[base]
                    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
                    with zf.open(info) as src, open(target, "wb") as dst:
                        import shutil
                        shutil.copyfileobj(src, dst)
    except (zipfile.BadZipFile, OSError) as exc:
        logger.warning("تعذر استخراج النسخة zip: %s", type(exc).__name__)
        return "invalid"
    return "zip"


__all__ = ["restore_from_channel", "pin_backup"]
