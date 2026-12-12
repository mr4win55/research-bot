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
    reason = ""
    try:
        telegram_file = await bot.get_file(document.file_id)
        await telegram_file.download_to_drive(custom_path=tmp)
        if name.lower().endswith(".zip"):
            status, reason = await _run(_restore_zip, settings, tmp)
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
        size = int(getattr(document, "file_size", 0) or 0)
        detail = f" ({name}، {size} بايت)" if name else ""
        if reason:
            detail += f": {reason}"
        logger.warning("النسخة المثبتة غير صالحة%s", detail)
        return f"الملف المثبّت ليس نسخة صالحة{detail}. راجع سجل Render."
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


def _valid_sqlite(path: str) -> bool:
    """هل الملف قاعدة SQLite سليمة يمكن فتحها؟"""
    import sqlite3

    try:
        with open(path, "rb") as handle:
            if not handle.read(16).startswith(b"SQLite format 3"):
                return False
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        try:
            conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        finally:
            conn.close()
        return True
    except (OSError, sqlite3.Error) as exc:
        logger.warning("نسخة غير صالحة (%s): %s", os.path.basename(path), type(exc).__name__)
        return False


def _restore_zip(settings: Any, zip_path: str) -> tuple:
    """يستخرج matches.db و archive.db و bot_state.db من ملف zip إلى مساراتها.

    يعيد ``(status, reason)``: ``("zip", "")`` عند النجاح، و``("invalid", سبب)``
    عند الفشل مع سبب يظهر في السجل و``/status``. لا يُستبدل أي ملف محلي
    إلا بعد التحقق من أن المستخرج قاعدة SQLite سليمة، حتى لا تدمّر نسخة
    تالفة البيانات الحالية.
    """
    import shutil
    import tempfile
    import zipfile

    archive_path = settings.archive_db_path
    matches_dir = os.path.dirname(settings.state_db_path) or "."
    os.makedirs(matches_dir, exist_ok=True)
    matches_path = os.path.join(matches_dir, "matches.db")
    mapping = {
        os.path.basename(archive_path): archive_path,
        "matches.db": matches_path,
        "bot_state.db": settings.state_db_path,
    }
    restored = 0
    # المجلد المؤقت يجب أن يكون على نفس قرص الهدف، وإلا فشل ``os.replace``
    # بخطأ Invalid cross-device link (‏/tmp على قرص آخر في Render).
    stage_dir = os.path.dirname(os.path.abspath(archive_path)) or "."
    os.makedirs(stage_dir, exist_ok=True)
    try:
        if not zipfile.is_zipfile(zip_path):
            size = os.path.getsize(zip_path) if os.path.exists(zip_path) else 0
            return "invalid", f"الملف ليس zip صالحاً (size={size})"
        with zipfile.ZipFile(zip_path) as zf, tempfile.TemporaryDirectory(
            dir=stage_dir
        ) as work:
            staged = []
            for info in zf.infolist():
                base = os.path.basename(info.filename)
                if base not in mapping or info.is_dir():
                    continue
                temp_path = os.path.join(work, base)
                with zf.open(info) as src, open(temp_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                if not _valid_sqlite(temp_path):
                    logger.warning("تخطي %s من النسخة: ملف غير صالح", base)
                    continue
                staged.append((temp_path, mapping[base]))
            # الاستبدال بعد التحقق من كل الملفات (استبدال ذرّي لكل ملف)
            for temp_path, target in staged:
                os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
                os.replace(temp_path, target)
                restored += 1
    except (zipfile.BadZipFile, OSError, EOFError, ValueError) as exc:
        logger.warning(
            "تعذر استخراج النسخة zip %s (%d بايت): %s: %s",
            os.path.basename(zip_path),
            os.path.getsize(zip_path) if os.path.exists(zip_path) else 0,
            type(exc).__name__,
            exc,
        )
        return "invalid", f"{type(exc).__name__}: {exc}"[:200]
    if not restored:
        return "invalid", "لا ملف SQLite صالحاً داخل zip"
    return "zip", ""


__all__ = ["restore_from_channel", "pin_backup"]
