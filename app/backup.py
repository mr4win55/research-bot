"""نسخ احتياطي لقواعد البيانات إلى قناة الأرشيف (zip) وتثبيته.

Render Free يمسح القرص عند كل نشر. نُرسل ملف zip يحتوي matches.db و
archive.db إلى قناة الأرشيف ونثبّته؛ restore_from_channel يقرأه عند البدء.
"""

from __future__ import annotations

import logging
import os
import uuid
import zipfile
from typing import Any

logger = logging.getLogger(__name__)


async def backup_databases(settings: Any, bot: Any) -> str:
    """يُنشئ zip من DBs ويرسله إلى قناة الأرشيف ويثبّته. يعيد نصاً قصيراً."""
    channel_id = getattr(settings, "archive_channel_id", None)
    if channel_id is None:
        return "لا توجد قناة أرشيف (ARCHIVE_CHANNEL_ID)."

    matches_dir = os.path.dirname(settings.state_db_path) or "."
    matches_path = os.path.join(matches_dir, "matches.db")
    archive_path = settings.archive_db_path

    files = [(p, os.path.basename(p)) for p in (matches_path, archive_path) if p and os.path.exists(p)]
    if not files:
        return "لا توجد قواعد بيانات للنسخ."

    os.makedirs(settings.import_dir, exist_ok=True)
    name = f"backup_{uuid.uuid4().hex[:8]}.zip"
    tmp = os.path.join(settings.import_dir, name)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for path, base in files:
                zf.write(path, arcname=base)
    except OSError as exc:
        logger.warning("تعذر إنشاء zip النسخ: %s", type(exc).__name__)
        return "تعذر إنشاء النسخة."

    try:
        with open(tmp, "rb") as handle:
            msg = await bot.send_document(
                chat_id=channel_id,
                document=handle,
                filename=name,
                caption="نسخة احتياطية تلقائية (matches.db + archive.db)",
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("تعذر إرسال النسخة: %s", type(exc).__name__)
        try:
            os.remove(tmp)
        except OSError:
            pass
        return "تعذر إرسال النسخة إلى القناة."

    # تثبيت
    try:
        await bot.pin_chat_message(
            chat_id=channel_id, message_id=msg.message_id, disable_notification=True
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("تعذر تثبيت النسخة: %s", type(exc).__name__)

    try:
        os.remove(tmp)
    except OSError:
        pass
    return f"تم النسخ: {name} ({len(files)} ملفات) إلى قناة الأرشيف."


__all__ = ["backup_databases"]