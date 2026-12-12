"""معالجات الأوامر: /start و/status و/diag و/web."""

from __future__ import annotations

import logging
import os
from typing import Any

from telegram import Update
from telegram.ext import ContextTypes

from app.concurrency import run_db
from app.handlers.base import HandlerBase

logger = logging.getLogger(__name__)


class CommandsMixin(HandlerBase):
    """أوامر تيليجرام الأساسية."""

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/start — تعريف سريع بالبوت واستخدامه."""
        if not self.is_allowed(update):
            return
        await self.reply(
            context.bot,
            update.effective_chat.id,
            "أهلاً بك في **المساعد البحثي والتحليلي** 🤖\n\n"
            "• أرسل أي سؤال للبحث في **الأرشيف** أولاً مع قراءة تنفيذية وإحصائية وتحليلية عند الحاجة.\n"
            "• ابدأ سؤالك بـ `بحث ويب:` أو `/web` لإجبار البحث الخارجي في الويب.\n"
            "• أرسل ملف `.db` أو `.txt` إلى قناة الأرشيف لاستيراده تلقائياً.\n"
            "• الجدول: `/table` لعرض تذاكر جديدة، `/missing` للناقص، `/fill` لإكماله بالبحث، `/export` لملف CSV.\n"
            "• القنوات: `/channels` للعرض، `/channels sync` لاكتشاف قنواتك، `/channels export` لنسخها إلى Render.\n"
            "• الأوامر: `/status` ، `/diag` ، `/web <سؤال>`",
        )

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/status (و/quota) — ملخص الحصص والاستخدام."""
        if not self.is_allowed(update):
            return
        quota = await self.state.aget_quota_summary()
        queued = await self.state.aocr_queue_count()
        ocr_limit = self.settings.ocr_daily_limit
        has_backup = os.path.exists(self.settings.backup_db_path)
        await self.reply(
            context.bot,
            update.effective_chat.id,
            f"📈 **حالة الحصص والاستخدام ({quota['day']})**\n"
            f"• Cloudflare: {quota['cf_calls']} طلب | ~{quota['cf_neurons']}/"
            f"{self.settings.cf_daily_neuron_limit} neuron اليوم\n"
            f"• الصور المقروءة اليوم: {quota.get('ocr_images', 0)}/"
            f"{ocr_limit if ocr_limit > 0 else 'بلا حد'} | في الطابور: {queued}\n"
            f"• Gemini: {quota['gem_day']}/{self.settings.gemini_daily_req_limit} اليوم | "
            f"{quota['gem_month']}/{self.settings.gemini_monthly_req_limit} في {quota['month']}\n"
            f"• Gemini: {'مفعّل' if self.gemini.configured else 'غير مضبوط'} | "
            f"Cloudflare: {'مفعّل' if self.cloudflare.configured else 'غير مضبوط'}\n"
            f"• البحث المجاني في الويب: {'مفعّل' if self.settings.web_search_enabled else 'مغلق'}\n"
            f"• التنسيق الذكي: {'مفعّل' if self.settings.use_cf_format else 'مغلق'} | "
            f"نسخة أرشيف مستوردة: {'نعم' if has_backup else 'لا'}\n"
            f"• استعادة تلقائية من القناة: "
            f"{self.settings.archive_auto_restore and 'مفعّلة' or 'مغلقة'}"
            + (f" — {self.archive.last_restore}" if self.archive.last_restore else ""),
        )

    async def cmd_diag(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/diag — تشخيص القراءة من الأرشيف بدون استهلاك حصة."""
        if not self.is_allowed(update):
            return
        report = await run_db(self.archive.diagnose)
        await self.reply(context.bot, update.effective_chat.id, report)

    async def cmd_web(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/web <سؤال> — إجبار البحث الخارجي."""
        if not self.is_allowed(update):
            return
        query = " ".join(context.args or []).strip()
        if not query:
            await self.reply(
                context.bot,
                update.effective_chat.id,
                "اكتب السؤال بعد الأمر، مثال: `/web أسعار الذهب اليوم`",
            )
            return
        await self.run_pipeline(update, context, query, force_web=True)


__all__ = ["CommandsMixin"]
