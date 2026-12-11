"""أمر /channels: عرض قنوات المصدر واكتشافها وحذفها وتصديرها.

الأمر للمشرف فقط (``ADMIN_USER_ID``) إن كان مضبوطاً، مثل بقية الأوامر
الحساسة. الاكتشاف يقرأ dialogs حساب Telethon ويضيف الجديد فقط.
"""

from __future__ import annotations

import logging
from typing import List

from telegram import Update
from telegram.ext import ContextTypes

from app.channels import ChannelRegistry, discover_subscribed, telethon_ready
from app.concurrency import run_db
from app.handlers.base import HandlerBase

logger = logging.getLogger(__name__)

USAGE = (
    "استخدام الأمر:\n"
    "`/channels` — عرض القنوات المستخدمة ومصدر كل واحدة\n"
    "`/channels sync` — اكتشاف القنوات المشترك بها عبر Telethon\n"
    "`/channels remove <username>` — حذف قناة من القائمة المكتشفة\n"
    "`/channels export` — سطر جاهز لـ `CHANNEL_USERNAMES` في Render"
)


class ChannelsMixin(HandlerBase):
    """معالج أوامر القنوات."""

    def _registry(self) -> ChannelRegistry:
        """ينشئ مدير القنوات على قاعدة الحالة الحالية."""
        return ChannelRegistry(self.settings, self.state)

    async def cmd_channels(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/channels [sync|remove <name>|export] — إدارة قنوات المصدر."""
        if not self.is_allowed(update):
            return
        chat_id = update.effective_chat.id
        if not self.is_admin(update):
            await self.reply(
                context.bot, chat_id, "⛔ أوامر القنوات للمشرف فقط (اضبط `ADMIN_USER_ID`)."
            )
            return
        args: List[str] = [str(item) for item in (context.args or [])]
        action = args[0].lower() if args else ""
        if action == "sync":
            await self._channels_sync(update, context)
        elif action == "remove":
            await self._channels_remove(update, context, args[1:])
        elif action == "export":
            await self._channels_export(update, context)
        elif action in ("", "list", "عرض"):
            await self._channels_list(update, context)
        else:
            await self.reply(context.bot, chat_id, "⚠️ أمر غير معروف.\n\n" + USAGE)

    async def _channels_list(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """يعرض القنوات الفعلية ومصدر كل واحدة وحالة Telethon."""
        chat_id = update.effective_chat.id
        registry = self._registry()
        entries = await run_db(registry.entries)
        ready = telethon_ready(self.settings)
        if not entries:
            await self.reply(
                context.bot,
                chat_id,
                "📭 لا توجد قنوات مصدر بعد.\n"
                "اضبط `CHANNEL_USERNAMES`، أو شغّل `/channels sync` بعد ضبط Telethon.",
            )
            return
        lines = [f"📡 **قنوات المصدر ({len(entries)})**"]
        for entry in entries[:60]:
            lines.append(f"• `{entry.name}` — {entry.source}")
        if len(entries) > 60:
            lines.append(f"… و{len(entries) - 60} أخرى.")
        lines.append("")
        lines.append(f"Telethon: {'جاهز' if ready else 'غير جاهز'}.")
        lines.append("`/channels sync` للاكتشاف | `/channels export` للنسخ إلى Render")
        await self.reply(context.bot, chat_id, "\n".join(lines))

    async def _channels_sync(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """يضيف القنوات المشترك بها في حساب Telethon. لا يحذف شيئاً."""
        chat_id = update.effective_chat.id
        await self.typing(context.bot, chat_id)
        result = await discover_subscribed(self.settings)
        if not result.ok:
            await self.reply(context.bot, chat_id, "⚠️ " + (result.message or "تعذر الاكتشاف."))
            return
        registry = self._registry()
        added = await run_db(registry.add, result.usernames)
        existing = max(0, len(result.usernames) - len(added))
        lines = [
            f"✅ أضفت {len(added)} قناة جديدة، و{existing} كانت موجودة.",
        ]
        if added:
            lines.append("الجديدة: " + "، ".join(f"`{name}`" for name in added[:30]))
            if len(added) > 30:
                lines.append(f"… و{len(added) - 30} أخرى.")
        if result.skipped:
            lines.append(f"تجاهلت {result.skipped} قناة بلا username (خاصة).")
        lines.append(
            "⚠️ Render Free يمسح الملفات والقاعدة عند كل نشر: انسخ الأسماء من "
            "`/channels export` إلى `CHANNEL_USERNAMES` وإلا تفقدها في النشر التالي."
        )
        await self.reply(context.bot, chat_id, "\n".join(lines))

    async def _channels_remove(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE, args: List[str]
    ) -> None:
        """يحذف قناة من الجدول والملف فقط، ولا يمس متغيرات البيئة."""
        chat_id = update.effective_chat.id
        name = (args[0] if args else "").strip()
        if not name:
            await self.reply(
                context.bot, chat_id, "اكتب اسم القناة: `/channels remove username`"
            )
            return
        registry = self._registry()
        removed = await run_db(registry.remove, name)
        if removed:
            await self.reply(
                context.bot,
                chat_id,
                f"🗑 حذفت `{name.lstrip('@')}` من القائمة المكتشفة والملف.\n"
                "متغيرات البيئة لم تتغير.",
            )
        else:
            await self.reply(
                context.bot,
                chat_id,
                f"ℹ️ `{name.lstrip('@')}` غير موجودة في القائمة المكتشفة "
                "(قد تكون في `CHANNEL_USERNAMES`، وهي لا تُحذف من هنا).",
            )

    async def _channels_export(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """يطبع سطراً جاهزاً للصق في CHANNEL_USERNAMES."""
        chat_id = update.effective_chat.id
        registry = self._registry()
        line = await run_db(registry.export_line)
        if not line:
            await self.reply(context.bot, chat_id, "📭 لا توجد أسماء قنوات للتصدير.")
            return
        await self.reply(
            context.bot,
            chat_id,
            "انسخ السطر إلى `CHANNEL_USERNAMES` في Render:\n\n`" + line + "`",
        )


__all__ = ["ChannelsMixin"]
