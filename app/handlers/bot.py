"""خط المعالجة الموحّد: أرشيف ← تحليل/تنسيق ← بحث خارجي عند الحاجة."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from app.archive.extract import build_web_query, extract_details, needs_external
from app.concurrency import run_db
from app.formatting import (
    build_context_bundle_text,
    esc,
    render_analysis,
    render_archive,
    render_ext,
)
from app.handlers.callbacks import CallbacksMixin
from app.handlers.channels import ChannelsMixin
from app.handlers.commands import CommandsMixin
from app.handlers.messages import MessagesMixin
from app.handlers.tickets import TicketsMixin
logger = logging.getLogger(__name__)


class Bot(TicketsMixin, ChannelsMixin, CommandsMixin, MessagesMixin, CallbacksMixin):
    """كل معالجات البوت في كائن واحد يحمل خدماته المشتركة."""

    async def run_pipeline(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        query: str,
        force_web: bool = False,
    ) -> None:
        """يبحث في الأرشيف ثم يقرّر: تحليل، تنسيق، أو اقتراح بحث خارجي."""
        chat_id = update.effective_chat.id if update.effective_chat else 0
        await self.typing(context.bot, chat_id)
        async with self.gate.hold(chat_id):
            result: Dict[str, Any] = await run_db(self.archive.search, query)
            archive_text, found = render_archive(result, query)
            bundle = build_context_bundle_text(result)
            wants_ai = bool(result.get("wants_ai"))

            hits = result.get("hits") or []
            if force_web:
                await self._force_web(update, context, query, archive_text, bundle, hits)
                return

            if found:
                if (
                    self.settings.archive_web_auto
                    and self.gemini.configured
                    and needs_external(hits)
                ):
                    # ثلاث خطوات: أرشيف ← ويب بتفاصيل الأرشيف ← ترتيب الرد
                    await self._external_answer(
                        update, context, query, archive_text, bundle, hits
                    )
                else:
                    await self._answer_from_archive(
                        update, context, query, archive_text, bundle, result, wants_ai
                    )
                return

            if not self.gemini.configured and not self.settings.web_search_enabled:
                await self.reply(
                    context.bot,
                    chat_id,
                    archive_text + "\n\n🌐 **البحث الخارجي غير مفعّل** (اضبط `WEB_SEARCH=1`).",
                )
                return

            token = uuid.uuid4().hex[:12]
            await self.state.asave_pending(token, chat_id, query)
            keyboard = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("✅ ابحث خارجياً", callback_data=f"ext_yes:{token}"),
                        InlineKeyboardButton("❌ لا", callback_data=f"ext_no:{token}"),
                    ]
                ]
            )
            await self.reply(
                context.bot,
                chat_id,
                archive_text + "\n\nلم أجد نتيجة كافية في الأرشيف. هل تريد البحث في الويب؟",
                keyboard,
            )

    async def _force_web(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        query: str,
        archive_text: str,
        bundle: str,
        hits: list | None = None,
    ) -> None:
        """مسار البحث الخارجي الإجباري مع تحليل أو قراءة Cloudflare."""
        await self._external_answer(
            update, context, query, archive_text, bundle, hits or []
        )

    async def _external_answer(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        query: str,
        archive_text: str,
        bundle: str,
        hits: list,
    ) -> None:
        """يبحث في الويب باستعلام مستخرج من الأرشيف ثم يرتّب الرد."""
        chat_id = update.effective_chat.id if update.effective_chat else 0
        details = extract_details(hits)
        web_query, added = build_web_query(query, details)
        await self.typing(context.bot, chat_id)
        ext = await self.gemini.search_external(web_query)
        parts = [archive_text]
        if added:
            parts.append(
                "🔎 **استعلام الويب المستخرج من الأرشيف:** "
                + esc(" ، ".join(added[:8]))
                + "\n🌐 بحث الويب: "
                + esc(web_query[:200])
            )
        parts.append(render_ext(ext))
        analysis, error = await self.gemini.analyze_archive_and_web(query, bundle, ext)
        if analysis:
            parts.append(render_analysis(analysis))
        else:
            # Gemini المجاني محدود بـ20 طلباً/موديل يومياً: Cloudflare بديل مجاني
            cloudflare_text = await self.cloudflare.analyze(query, bundle, ext)
            if cloudflare_text:
                parts.append(render_analysis(cloudflare_text))
            else:
                cloudflare_text = await self.cloudflare.synthesize(
                    query, bundle, ext, force_run=True
                )
                if cloudflare_text:
                    parts.append("🧩 **قراءة إضافية (Cloudflare):**\n" + esc(cloudflare_text[:2500]))
                elif error:
                    parts.append("⚠️ **ملاحظة التحليل:** " + esc(error))
        await self.reply(context.bot, chat_id, "\n\n".join(parts))

    async def _answer_from_archive(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        query: str,
        archive_text: str,
        bundle: str,
        result: Dict[str, Any],
        wants_ai: bool,
    ) -> None:
        """يبني الرد من نتائج الأرشيف مع تحليل أو تنسيق اختياري."""
        chat_id = update.effective_chat.id if update.effective_chat else 0
        parts = [archive_text]
        if wants_ai and self.gemini.configured:
            analysis, error = await self.gemini.analyze_archive_and_web(query, bundle, None)
            if not analysis:
                analysis = await self.cloudflare.analyze(query, bundle, None)
            if analysis:
                parts.append(render_analysis(analysis))
            elif error:
                parts.append("⚠️ **ملاحظة التحليل:** " + esc(error))
        elif self.cloudflare.configured and self.settings.use_cf_format:
            cloudflare_text = await self.cloudflare.synthesize(
                query, bundle, None, force_run=False
            )
            if cloudflare_text:
                parts.append("🧩 **تنسيق وتلخيص (Cloudflare):**\n" + esc(cloudflare_text[:2200]))
        await self.reply(context.bot, chat_id, "\n\n".join(parts))


__all__ = ["Bot"]
