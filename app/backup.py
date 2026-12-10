"""نسخ احتياطي دائم لقواعد البيانات إلى قناة الأرشيف (zip) واسترجاعها.

Render Free يمسح القرص عند كل نشر (وعند كل إيقاف للخدمة الخاملة). لذلك:
- نأخذ لقطة متسقة لكل قاعدة عبر واجهة SQLite ``backup`` (لا نسخ ملف WAL خام).
- نضع اللقطات في zip ونرسله إلى قناة الأرشيف ونثبّته (pin).
- عند الإقلاع يقرأ ``app.archive.restore`` الرسالة المثبّتة ويعيد الملفات.
- نسخة أخيرة تُؤخذ عند الإيقاف (SIGTERM) قبل أن يمسح Render القرص.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import tempfile
import uuid
import zipfile
from typing import Any, List, Tuple

logger = logging.getLogger(__name__)

BACKUP_PREFIX = "backup_"


def db_files(settings: Any) -> List[Tuple[str, str]]:
    """أزواج (المسار، الاسم داخل zip) لقواعد البيانات القابلة للنسخ."""
    matches_dir = os.path.dirname(settings.state_db_path) or "."
    matches_path = os.path.join(matches_dir, "matches.db")
    state_path = settings.state_db_path
    archive_path = settings.archive_db_path
    pairs = [
        (matches_path, "matches.db"),
        (archive_path, os.path.basename(archive_path)),
        (state_path, "bot_state.db"),
    ]
    return [(path, base) for path, base in pairs if path and os.path.exists(path)]


def snapshot_sqlite(src: str, dst: str) -> None:
    """ينسخ قاعدة SQLite إلى ملف جديد بأمان (يشمل بيانات WAL المعلّقة)."""
    source = sqlite3.connect(src, timeout=30)
    try:
        target = sqlite3.connect(dst)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def make_backup_zip(settings: Any, dest_dir: str) -> Tuple[str, int]:
    """يبني zip من لقطات متسقة. يعيد (مسار الملف، عدد القواعد)."""
    os.makedirs(dest_dir, exist_ok=True)
    name = f"{BACKUP_PREFIX}{uuid.uuid4().hex[:8]}.zip"
    tmp = os.path.join(dest_dir, name)
    files = db_files(settings)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf, tempfile.TemporaryDirectory() as work:
        for path, base in files:
            snap = os.path.join(work, base)
            try:
                snapshot_sqlite(path, snap)
            except sqlite3.Error as exc:
                # قاعدة تالفة أو مقفلة: انسخ الملف كما هو بدل إسقاط النسخة كلها
                logger.warning("تعذر أخذ لقطة %s: %s — نسخ الملف الخام", base, type(exc).__name__)
                snap = path
            zf.write(snap, arcname=base)
    return tmp, len(files)


async def _previous_pinned(bot: Any, channel_id: int) -> Any:
    """يعيد الرسالة المثبّتة السابقة إن كانت نسخة احتياطية من البوت."""
    try:
        chat = await bot.get_chat(channel_id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("تعذر قراءة الرسالة المثبّتة السابقة: %s", type(exc).__name__)
        return None
    pinned = getattr(chat, "pinned_message", None)
    document = getattr(pinned, "document", None)
    if document is None:
        return None
    name = (getattr(document, "file_name", "") or "").lower()
    return pinned if name.startswith(BACKUP_PREFIX) else None


async def backup_databases(settings: Any, bot: Any, reason: str = "دورية") -> str:
    """يبني zip من القواعد ويرسله إلى قناة الأرشيف ويثبّته. يعيد نصاً قصيراً."""
    channel_id = getattr(settings, "archive_channel_id", None)
    if channel_id is None:
        return "لا توجد قناة أرشيف (ARCHIVE_CHANNEL_ID)."

    files = db_files(settings)
    if not files:
        return "لا توجد قواعد بيانات للنسخ."

    os.makedirs(settings.import_dir, exist_ok=True)
    try:
        tmp, count = make_backup_zip(settings, settings.import_dir)
    except OSError as exc:
        logger.warning("تعذر إنشاء zip النسخ: %s", type(exc).__name__)
        return "تعذر إنشاء النسخة."
    name = os.path.basename(tmp)
    previous = await _previous_pinned(bot, channel_id)
    try:
        with open(tmp, "rb") as handle:
            msg = await bot.send_document(
                chat_id=channel_id,
                document=handle,
                filename=name,
                caption=f"نسخة احتياطية ({reason}): matches.db + archive.db + bot_state.db",
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("تعذر إرسال النسخة: %s", type(exc).__name__)
        try:
            os.remove(tmp)
        except OSError:
            pass
        return "تعذر إرسال النسخة إلى القناة."

    # تثبيت النسخة الجديدة
    pinned = False
    try:
        await bot.pin_chat_message(
            chat_id=channel_id, message_id=msg.message_id, disable_notification=True
        )
        pinned = True
    except Exception as exc:  # noqa: BLE001
        logger.info("تعذر تثبيت النسخة: %s", type(exc).__name__)

    # إزالة النسخة القديمة بعد نجاح الجديدة (وإلا نفقد المرساة إن فشل التثبيت)
    if pinned and previous is not None and getattr(previous, "message_id", None):
        try:
            await bot.delete_message(chat_id=channel_id, message_id=previous.message_id)
        except Exception as exc:  # noqa: BLE001
            logger.debug("تعذر حذف النسخة السابقة: %s", type(exc).__name__)

    try:
        os.remove(tmp)
    except OSError:
        pass
    logger.info("نسخ احتياطي (%s): %s — %d قواعد", reason, name, count)
    return f"تم النسخ: {name} ({count} قواعد) إلى قناة الأرشيف."


__all__ = ["BACKUP_PREFIX", "backup_databases", "db_files", "make_backup_zip", "snapshot_sqlite"]
