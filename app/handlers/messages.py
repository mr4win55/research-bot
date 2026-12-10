"""معالجات الرسائل: منشورات القناة، الملفات، والأسئلة النصية."""

from __future__ import annotations

import logging
import os
import uuid
from datetime import timezone
from typing import Any, Optional

from telegram import Message, Update
from telegram.ext import ContextTypes

from app.archive.restore import pin_backup
from app.concurrency import run_db
from app.config import IMPORT_EXT, MAX_DOWNLOAD
from app.handlers.base import HandlerBase
from app.text import BACKUP_MARK, norm, parse_force_search_query

logger = logging.getLogger(__name__)


class MessagesMixin(HandlerBase):
    """يستقبل رسائل القناة والأسئلة ويشغّل خط المعالجة."""

    async def on_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """المعالج الوحيد لكل الرسائل غير الأوامر."""
        post = update.channel_post or update.edited_channel_post
        if post is not None:
            await self._handle_channel_post(post, context)
            return

        if not self.is_allowed(update) or not update.message:
            return
        message = update.message
        # منشورات مُعاد توجيهها من قنوات (بدون اشراف): احفظها كأرشيف
        if self._is_forwarded(message):
            await self._handle_forwarded(message, context)
            return
        if message.document:
            await self._handle_doc(context, message, message.document, silent=False)
            return

        raw = (message.text or message.caption or "").strip()
        if not raw:
            return
        if await self.try_ticket_command(update, context, raw):
            return
        force_web, query = parse_force_search_query(raw)
        if not query:
            await self.reply(
                context.bot, update.effective_chat.id, "اكتب سؤالك بعد عبارة البحث."
            )
            return
        if self.gate.is_duplicate((update.effective_chat.id, norm(query))):
            logger.info("تم تجاهل سؤال مكرر خلال نافذة قصيرة")
            return
        await self.run_pipeline(update, context, query, force_web=force_web)

    @staticmethod
    def _is_forwarded(message: Any) -> bool:
        """هل الرسالة مُعاد توجيهها من قناة/محادثة؟"""
        origin = getattr(message, "forward_origin", None)
        if origin is not None:
            return True
        return getattr(message, "forward_from_chat", None) is not None

    async def _handle_forwarded(
        self, message: Any, context: Any
    ) -> None:
        """يحفظ منشوراً مُعاد توجيهه (نص + صورة) في الأرشيف."""
        origin = getattr(message, "forward_origin", None)
        chat = getattr(origin, "chat", None) if origin is not None else getattr(message, "forward_from_chat", None)
        source = getattr(chat, "title", None) or str(getattr(chat, "id", "forwarded"))
        body = (message.text or message.caption or "").strip()
        image_text = ""
        image_file_id = None
        image_mime = "image/jpeg"
        if getattr(message, "photo", None):
            image_file_id = message.photo[-1].file_id
        elif getattr(message, "document", None) and (message.document.mime_type or "").startswith("image/"):
            image_file_id = message.document.file_id
            image_mime = message.document.mime_type or "image/jpeg"
        if image_file_id and self.cloudflare.configured:
            try:
                tg_file = await context.bot.get_file(image_file_id)
                data = await tg_file.download_as_bytearray()
                image_text = await self.cloudflare.ocr_image(bytes(data), mime=image_mime) or ""
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر استخراج نص الصورة: %s", type(exc).__name__)
        if image_text:
            body = (body + "\n[نص مستخرج من الصورة: " + image_text + "]").strip()
        if not body:
            await self.reply(context.bot, message.chat_id, "📭 لا يوجد نص في المنشور.")
            return
        from app.text import BACKUP_MARK, norm as _norm
        if BACKUP_MARK in _norm(body):
            return
        from datetime import timezone as _tz
        date = ""
        if getattr(message, "forward_date", None):
            date = message.forward_date.astimezone(_tz.utc).strftime("%Y-%m-%d %H:%M")
        elif getattr(message, "date", None):
            date = message.date.astimezone(_tz.utc).strftime("%Y-%m-%d %H:%M")
        await run_db(
            self.archive.ingest_channel_message,
            source,
            getattr(message, "message_id", None),
            date,
            body,
        )
        await self.reply(
            context.bot,
            message.chat_id,
            f"✅ تم حفظ منشور من «{source}». شغّل `/table` أو `/last4` لعرضه.",
        )

    # ------------------------------------------------------------- القناة
    async def _handle_channel_post(
        self, post: Message, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        """يحفظ منشورات قناة الأرشيف ويستورد النسخ المرفوعة."""
        if not post.chat:
            return
        # قنوات التوقعات: قائمة source أو قناة الأرشيف (fallback)
        source_ids = getattr(self.settings, "source_channel_ids", frozenset())
        if not source_ids and self.settings.archive_channel_id is not None:
            source_ids = frozenset({self.settings.archive_channel_id})
        # إذا لم تُضبط any قناة، اقبل أي منشور (سلوك أصلي للاختبارات)
        if source_ids and post.chat.id not in source_ids:
            return
        source = post.chat.title or str(post.chat.id)
        body = (post.text or post.caption or "").strip()
        # تنزيل الصورة إلى bytes + OCR
        image_text = ""
        image_file_id = None
        image_mime = "image/jpeg"
        if getattr(post, "photo", None):
            image_file_id = post.photo[-1].file_id
        elif getattr(post, "document", None) and (post.document.mime_type or "").startswith("image/"):
            image_file_id = post.document.file_id
            image_mime = post.document.mime_type or "image/jpeg"
        if image_file_id and self.cloudflare.configured:
            try:
                tg_file = await context.bot.get_file(image_file_id)
                data = await tg_file.download_as_bytearray()
                image_text = await self.cloudflare.ocr_image(bytes(data), mime=image_mime) or ""
            except Exception as exc:  # noqa: BLE001
                logger.warning("تعذر استخراج نص الصورة: %s", type(exc).__name__)
        if image_text:
            body = (body + "\n[نص مستخرج من الصورة: " + image_text + "]").strip()
        if body and BACKUP_MARK not in norm(body):
            date = ""
            if post.date:
                date = post.date.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")
            await run_db(
                self.archive.ingest_channel_message,
                source,
                post.message_id,
                date,
                body,
            )

        document = post.document
        if document and (document.file_name or "").lower().endswith(IMPORT_EXT):
            await self._handle_doc(context, post, document, silent=True)

    # ------------------------------------------------------------- الملفات
    async def _handle_doc(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        message: Message,
        document: Any,
        silent: bool,
    ) -> None:
        """ينزّل ملف نسخة احتياطية ويستورده، ويتحقق من صلاحيته."""
        name = document.file_name or "upload.bin"
        chat_id = message.chat_id
        if not name.lower().endswith(IMPORT_EXT):
            if not silent:
                await self.reply(
                    context.bot, chat_id, "الصيغ المدعومة للاستيراد: `.db` ، `.sqlite` ، `.txt`"
                )
            return
        if document.file_size and document.file_size > MAX_DOWNLOAD:
            if not silent:
                await self.reply(context.bot, chat_id, "حجم الملف أكبر من الحد المسموح (19MB).")
            return

        os.makedirs(self.settings.import_dir, exist_ok=True)
        tmp = os.path.join(
            self.settings.import_dir,
            f"tmp_{uuid.uuid4().hex}_{os.path.basename(name)}",
        )
        status = "skip"
        try:
            telegram_file = await context.bot.get_file(document.file_id)
            await telegram_file.download_to_drive(custom_path=tmp)
            status = await run_db(self.archive.import_file, tmp, name)
        except Exception as exc:  # noqa: BLE001 - ملف تالف لا يجب أن يُسقط البوت
            logger.warning("تعذر تنزيل/استيراد الملف: %s", type(exc).__name__)
            status = "invalid"
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

        if silent:
            if status in ("db", "txt"):
                # تثبيت النسخة يجعل البوت يستعيدها تلقائياً بعد كل نشر
                await pin_backup(context.bot, message)
                for chat in self.settings.allowed_chat_ids:
                    try:
                        await context.bot.send_message(
                            chat_id=chat, text=f"✅ تم استيراد نسخة الأرشيف: {name}"
                        )
                    except Exception:  # noqa: BLE001
                        pass
            return

        messages = {
            "db": f"✅ تم استيراد قاعدة الأرشيف `{self.escape_name(name)}` بنجاح.",
            "txt": f"✅ تم استيراد ملف الأرشيف النصي `{self.escape_name(name)}` بنجاح.",
            "invalid": "❌ الملف ليس قاعدة بيانات SQLite صالحة.",
            "skip": "تم تجاهل الملف.",
        }
        await self.reply(context.bot, chat_id, messages.get(status, "تمت المعالجة."))

    @staticmethod
    def escape_name(name: str) -> str:
        """يهرّب اسم الملف قبل عرضه داخل Markdown."""
        from app.formatting import esc

        return esc(name)


__all__ = ["MessagesMixin"]
