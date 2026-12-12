"""أوامر جدول التذاكر: /table و/missing و/fill و/export.

الأوامر اللاتينية هي التي يفهمها تيليجرام، والأسماء العربية تُوجَّه من
نص الرسالة قبل خط البحث العادي.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from typing import Any, Dict, List, Optional

from telegram import Update
from telegram.ext import ContextTypes

from app.concurrency import run_db
from app.formatting import esc
from app.handlers.base import HandlerBase
from app.matches.render import SEP, render_missing, render_table, summarize
from app.matches.results import parse_result_args

logger = logging.getLogger(__name__)

TABLE_WORDS = ("جدول", "التذاكر", "تذاكر", "table", "tickets")
MISSING_WORDS = ("ناقص", "ناقصة", "missing")
FILL_WORDS = ("اكمل", "أكمل", "fill")
EXPORT_WORDS = ("تصدير", "export", "csv")
LAST4_WORDS = ("last4", "last", "اخر4", "آخر4", "recent4")
PULL_WORDS = ("pull", "سحب", "جلب")
BACKUP_WORDS = ("backup", "نسخ", "نسخة")
RESET_WORDS = ("اعادة", "إعادة", "reset")
RESULT_WORDS = ("result", "نتيجة", "نتائج")
STATS_WORDS = ("stats", "احصائيات", "إحصائيات")
CLEAN_WORDS = ("clean", "تنظيف", "نظف")

_DATE_ARG = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_SHORT_ARG = re.compile(r"^(\d{1,2})[-/](\d{1,2})$")


class TicketsMixin(HandlerBase):
    """معالج جدول التذاكر."""

    def _date_filter(self, args: Optional[List[str]]) -> str:
        """يقرأ تاريخاً من الأمر أو يعيد نصاً فارغاً."""
        if not args:
            return ""
        raw = args[0].strip()
        full = _DATE_ARG.match(raw)
        if full:
            return raw
        short = _SHORT_ARG.match(raw)
        if short:
            return f"{short.group(2).zfill(2)}-{short.group(1).zfill(2)}"
        return ""

    async def _sync(self) -> Dict[str, int]:
        """يحدّث القاعدة من الأرشيف في خيط منفصل."""
        return await run_db(self.tickets.refresh)

    async def cmd_table(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/table [التاريخ|all] — جدول التذاكر الجديدة فقط."""
        if not self.is_allowed(update):
            return
        await self._show_table(update, context, list(context.args or []))

    async def _show_table(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE, args: List[str]
    ) -> None:
        """يبني الجدول ويرسله ويعلّم المعروض."""
        chat_id = update.effective_chat.id
        await self.typing(context.bot, chat_id)
        async with self.gate.hold(chat_id):
            refresh = await self._sync()
            include_all = any(str(arg).lower() in ("all", "الكل", "كل") for arg in args)
            date = self._date_filter([arg for arg in args if arg.lower() not in ("all", "الكل", "كل")])
            rows = await run_db(self.tickets.listed, date, include_all)
            if not rows:
                hint = (
                    f"\n\nالقاعدة فيها {refresh.get('total', 0)} تذكرة، كلها عُرضت سابقاً. "
                    "اكتب `/table all` لعرض الكل، أو أرسل ملف الأرشيف أولاً."
                )
                await self.reply(context.bot, chat_id, "📭 لا توجد تذاكر جديدة." + hint)
                return
            title = "🎟 **تذاكر المراهنة**"
            if date:
                title += f" — {date}"
            footer = summarize(rows) + "\n`/اكمل` لإكمال الناقص | `/تصدير` لملف CSV"
            messages = render_table(rows, title, footer)
            for chunk in messages:
                await self.reply(context.bot, chat_id, chunk)
            await run_db(self.tickets.store.mark_shown, [int(row["id"]) for row in rows])

    async def cmd_missing(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/missing — التذاكر التي تحتاج إكمالاً."""
        if not self.is_allowed(update):
            return
        await self.typing(context.bot, update.effective_chat.id)
        await self._sync()
        rows = await run_db(self.tickets.store.needs_work, 60)
        await self.reply(context.bot, update.effective_chat.id, render_missing(rows))

    async def cmd_fill(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/fill — يبحث في الويب ويكمل الحقول الناقصة."""
        if not self.is_allowed(update):
            return
        chat_id = update.effective_chat.id
        await self.typing(context.bot, chat_id)
        if not self.cloudflare.configured:
            await self.reply(
                context.bot, chat_id, "⚠️ Cloudflare غير مضبوط، لا يمكن إكمال الناقص."
            )
            return
        await self.reply(
            context.bot, chat_id, "⏳ أبحث وأكمل التذاكر الناقصة… قد يأخذ دقيقة."
        )
        await self._sync()
        enricher = self.tickets.enrich(self.cloudflare, self.gemini, limit=18)
        try:
            result = await enricher.fill(limit=18)
        except Exception as exc:  # noqa: BLE001 - نُظهر السبب بدل الصمت
            logger.exception("فشل إكمال التذاكر")
            await self.reply(
                context.bot,
                chat_id,
                f"⚠️ توقف الإكمال: {type(exc).__name__}: {exc}"[:400],
            )
            return
        await self.reply(
            context.bot,
            chat_id,
            f"🔧 **إكمال التذاكر**\n"
            f"• فُحص: {result['checked']}\n"
            f"• اكتمل: {result['fixed']}\n"
            f"• أُكمل جزئياً: {result.get('partial', 0)}\n"
            f"• بلا دليل (بقي كما هو): {result['skipped']}\n\n"
            "شغّل `/اكمل` مرة أخرى للناقص، و`/table all` لرؤية النتيجة.",
        )

    async def cmd_export(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/export — ملف CSV بكل التذاكر."""
        if not self.is_allowed(update):
            return
        chat_id = update.effective_chat.id
        await self.typing(context.bot, chat_id)
        await self._sync()
        rows = await run_db(self.tickets.store.rows, "", True)
        if not rows:
            await self.reply(context.bot, chat_id, "📭 لا توجد تذاكر للتصدير.")
            return
        columns = [
            "date", "time", "country", "league", "home", "away",
            "market", "pick", "odds", "confidence", "channel",
        ]
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
        data = buffer.getvalue().encode("utf-8-sig")
        try:
            await context.bot.send_document(
                chat_id=chat_id,
                document=data,
                filename="tickets.csv",
                caption=f"📊 {len(rows)} تذكرة",
            )
        except Exception as exc:  # noqa: BLE001 - نرجع لرسالة نصية عند فشل الإرسال
            logger.warning("تعذر إرسال ملف CSV: %s", type(exc).__name__)
            await self.reply(context.bot, chat_id, "تعذر إرسال الملف. جرّب `/table all`.")

    async def cmd_reset(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/reset — يسمح بعرض التذاكر المعروضة من جديد."""
        if not self.is_allowed(update):
            return
        count = await run_db(self.tickets.store.reset_shown)
        await self.reply(
            context.bot,
            update.effective_chat.id,
            f"♻️ أُعيد تعليم {count} تذكرة كغير معروضة.",
        )

    async def cmd_last4(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/last4 — آخر 4 تذاكر من الأرشيف (بدون تكرار المستخرجة سابقاً)."""
        if not self.is_allowed(update):
            return
        chat_id = update.effective_chat.id
        await self.typing(context.bot, chat_id)
        await self._sync()

        def _extract(settings):
            from app.matches.source import read_archive_messages
            from app.matches.parse import parse_messages
            msgs = read_archive_messages(settings)
            return parse_messages(msgs)

        tickets = await run_db(_extract, self.tickets.settings)
        shown = await run_db(self.tickets.store.shown_dedupe_keys)

        # اختيار آخر 4 غير معروضة (من النهاية)، مع إزالة التكرار
        chosen: list = []
        seen_keys: set = set()
        for t in reversed(tickets):
            k = t.dedupe_key()
            if k in seen_keys:
                continue
            if k in shown:
                continue
            seen_keys.add(k)
            chosen.append(t)
            if len(chosen) == 4:
                break
        chosen.reverse()

        # fallback: إذا كلها معروضة، أظهر آخر 4 خام (مميزة)
        if not chosen:
            chosen = []
            seen_keys = set()
            for t in reversed(tickets):
                k = t.dedupe_key()
                if k in seen_keys:
                    continue
                seen_keys.add(k)
                chosen.append(t)
                if len(chosen) == 4:
                    break
            chosen.reverse()

        rows = [t.as_row() for t in chosen]
        if not rows:
            await self.reply(
                context.bot, chat_id,
                "📭 لا توجد تذاكر في الأرشيف.",
            )
            return
        title = "🎟 **آخر 4 تذاكر من الأرشيف**"
        messages = render_table(rows, title, "")
        for chunk in messages:
            await self.reply(context.bot, chat_id, chunk)
        # علّمها كمعروضة لتقدم الاستدعاءات اللاحقة
        await run_db(
            self.tickets.store.mark_shown_by_keys,
            [t.dedupe_key() for t in chosen],
        )

    async def cmd_pull(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/pull — يسحب منشورات القنوات العامة (t.me/s) ويحفظها."""
        if not self.is_allowed(update):
            return
        chat_id = update.effective_chat.id
        await self.typing(context.bot, chat_id)
        telethon_ready = bool(
            getattr(self.settings, "telegram_api_id", 0)
            and getattr(self.settings, "telegram_api_hash", "")
            and getattr(self.settings, "telegram_string_session", "")
        )
        # القائمة مدمجة: بيئة + مكتشفة عبر /channels sync
        from app.channels import ChannelRegistry

        registry = ChannelRegistry(self.settings, self.state)
        merged = await run_db(registry.merged)
        usernames = [name for name in merged if not name.lstrip("-").isdigit()]
        if not (usernames or telethon_ready or getattr(self.settings, "source_channel_ids", ())):
            await self.reply(
                context.bot, chat_id,
                "⚠️ لم تُضبط CHANNEL_USERNAMES أو Telethon (TELEGRAM_API_ID/HASH/STRING_SESSION).",
            )
            return
        await self.reply(context.bot, chat_id, "⏳ جاري سحب منشورات القنوات…")
        saved = 0
        try:
            from app.matches.scrape import pull_channels
            saved += await pull_channels(
                self.settings, self.archive, self.cloudflare, usernames=usernames
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("فشل سحب القنوات")
            await self.reply(context.bot, chat_id, f"⚠️ توقف السحب (t.me/s): {type(exc).__name__}: {exc}"[:200])
        # Telethon (قنوات خاصة/مباشرة)
        try:
            from app.collector.telethon_collector import collect as telethon_collect
            saved += await telethon_collect(
                self.settings, self.archive, self.cloudflare, usernames=usernames
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("فشل Telethon")
            await self.reply(context.bot, chat_id, f"⚠️ توقف Telethon: {type(exc).__name__}: {exc}"[:200])
        refresh = await self._sync()
        await self.reply(
            context.bot, chat_id,
            f"✅ تم حفظ {saved} منشور. القاعدة: {refresh.get('total', 0)} تذكرة.\n"
            "شغّل `/table` أو `/last4` لعرض التذاكر.",
        )

    async def cmd_backup(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/backup — نسخ احتياطي لقواعد البيانات إلى قناة الأرشيف."""
        if not self.is_allowed(update):
            return
        chat_id = update.effective_chat.id
        await self.typing(context.bot, chat_id)
        await self.reply(context.bot, chat_id, "⏳ جاري إنشاء نسخة احتياطية…")
        from app.backup import backup_databases
        try:
            note = await backup_databases(self.settings, context.bot)
        except Exception as exc:  # noqa: BLE001
            logger.exception("فشل النسخ الاحتياطي")
            note = f"⚠️ توقف: {type(exc).__name__}: {exc}"[:200]
        await self.reply(context.bot, chat_id, note)

    async def cmd_clean(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/clean — يحذف الصفوف الخردة (فريق وهمي أو صف ناقص بلا فريق/توقع)."""
        if not self.is_allowed(update):
            return
        chat_id = update.effective_chat.id
        await self.typing(context.bot, chat_id)
        removed = await run_db(self.tickets.store.delete_junk)
        await self.reply(
            context.bot,
            chat_id,
            f"🧹 **تنظيف التذاكر**\n"
            f"• حُذف: {removed} صف خردة\n"
            "الباقي في `/table all`. استخدم `/fill` لإكمال الناقص.",
        )

    async def cmd_result(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/result — يسجّل نتيجة مباراة ويسوّي التوقعات (للمشرف)."""
        if not self.is_allowed(update):
            return
        chat_id = update.effective_chat.id
        if not self.is_admin(update):
            await self.reply(
                context.bot, chat_id, "⛔ تسجيل النتائج للمشرف فقط (اضبط `ADMIN_USER_ID`)."
            )
            return
        parsed = parse_result_args(list(context.args or []))
        if not parsed:
            await self.reply(
                context.bot,
                chat_id,
                "اكتب النتيجة هكذا:\n"
                "`/result 2026-12-06 Real Madrid vs Barcelona 2-1`\n"
                "أو: `/result Real Madrid 2-1 Barcelona`",
            )
            return
        date = parsed["date"] or await run_db(
            self.match_store.find_match_date, parsed["home"], parsed["away"]
        )
        if not date:
            await self.reply(
                context.bot,
                chat_id,
                "لم أجد تاريخاً لهذه المباراة. أضف التاريخ أولاً: "
                "`/result 2026-12-06 ...`",
            )
            return
        saved = await run_db(
            self.match_store.save_result,
            date,
            parsed["home"],
            parsed["away"],
            parsed["home_goals"],
            parsed["away_goals"],
            "يدوي",
        )
        counts = await run_db(self.match_store.settle_all)
        await self.reply(
            context.bot,
            chat_id,
            f"✅ **نتيجة مسجلة**\n"
            f"• المباراة: {esc(saved['home'])} × {esc(saved['away'])}\n"
            f"• التاريخ: {saved['date']}\n"
            f"• النتيجة: {saved['home_goals']}-{saved['away_goals']}\n"
            f"• المصدر: {esc(saved['source'])}\n"
            f"• التسوية: {counts['settled']} محسومة "
            f"({counts['wins']} صحيحة، {counts['losses']} خاطئة) — "
            f"{counts['unknown']} بلا نتيجة.",
        )

    async def cmd_stats(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/stats — نسبة نجاح التوقعات لكل قناة."""
        if not self.is_allowed(update):
            return
        chat_id = update.effective_chat.id
        await self.typing(context.bot, chat_id)
        await self._sync()
        counts = await run_db(self.match_store.settle_all)
        rows = await run_db(self.match_store.channel_stats)
        if not rows:
            await self.reply(context.bot, chat_id, "📊 لا توجد توقعات بعد.")
            return
        lines = ["📊 **نجاح التوقعات لكل قناة**", SEP]
        total = settled = wins = 0
        for row in rows:
            rate = (
                f"{row['wins'] / row['settled'] * 100:.1f}%" if row["settled"] else "—"
            )
            lines.append(
                f"• {esc(row['channel'])}: {row['total']} توقع | "
                f"{row['settled']} محسومة | {row['wins']} صحيحة | {rate}"
            )
            total += row["total"]
            settled += row["settled"]
            wins += row["wins"]
        overall = f"{wins / settled * 100:.1f}%" if settled else "—"
        lines.extend(
            [
                SEP,
                f"📈 الإجمالي: {total} توقع | {settled} محسومة | {wins} صحيحة | {overall}",
                f"⏳ توقعات بلا نتيجة: {counts['unknown']} (تبقى «غير معروف» ولا تُحسب).",
            ]
        )
        pending = await run_db(self.match_store.pending_results, 5)
        if pending:
            lines.append("📝 **مباريات مضت بلا نتيجة — سجّلها بـ `/result`:**")
            for row in pending:
                lines.append(
                    f"• {row['date']} — {esc(row['home'])} × {esc(row['away'])}"
                )
        else:
            lines.append("✅ كل المباريات الماضية لها نتيجة مسجّلة.")
        await self.reply(context.bot, chat_id, "\n".join(lines))

    async def try_ticket_command(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE, raw: str
    ) -> bool:
        """يوجّه الأوامر العربية المكتوبة كنص (``/جدول`` مثلاً)."""
        if not raw.startswith("/"):
            return False
        parts = raw[1:].split()
        if not parts:
            return False
        name = parts[0].strip().lower()
        args = parts[1:]
        if name in TABLE_WORDS:
            if self.is_allowed(update):
                await self._show_table(update, context, args)
            return True
        if name in MISSING_WORDS:
            await self.cmd_missing(update, context)
            return True
        if name in FILL_WORDS:
            context.args = args
            await self.cmd_fill(update, context)
            return True
        if name in EXPORT_WORDS:
            await self.cmd_export(update, context)
            return True
        if name in RESET_WORDS:
            await self.cmd_reset(update, context)
            return True
        if name in LAST4_WORDS:
            context.args = args
            await self.cmd_last4(update, context)
            return True
        if name in PULL_WORDS:
            context.args = args
            await self.cmd_pull(update, context)
            return True
        if name in BACKUP_WORDS:
            context.args = args
            await self.cmd_backup(update, context)
            return True
        if name in RESULT_WORDS:
            context.args = args
            await self.cmd_result(update, context)
            return True
        if name in STATS_WORDS:
            await self.cmd_stats(update, context)
            return True
        if name in CLEAN_WORDS:
            await self.cmd_clean(update, context)
            return True
        return False


__all__ = ["TicketsMixin"]
