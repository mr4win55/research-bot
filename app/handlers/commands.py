"""معالجات الأوامر: /start و/status و/diag و/web."""

from __future__ import annotations

import csv
import logging
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any

from telegram import Update
from telegram.ext import ContextTypes

from app.concurrency import run_db
from app.formatting import esc
from app.handlers.base import HandlerBase

logger = logging.getLogger(__name__)

PICK_AR = {"H": "فوز الأرض", "D": "تعادل", "A": "فوز الضيف"}
COUNTRY_AR = {
    "England": "إنجلترا", "Germany": "ألمانيا", "Italy": "إيطاليا", "Spain": "إسبانيا",
    "France": "فرنسا", "Portugal": "البرتغال", "Netherlands": "هولندا",
    "Belgium": "بلجيكا", "Greece": "اليونان", "Turkey": "تركيا", "Scotland": "اسكتلندا",
}


def predictions_dir() -> Path:
    """مجلد التوقعات المحفوظة (يمكن تغييره بمتغير ``PREDICTIONS_DIR``)."""
    custom = os.environ.get("PREDICTIONS_DIR", "").strip()
    if custom:
        return Path(custom)
    return Path(__file__).resolve().parents[2] / "football_model_1x2" / "predictions"


def _pct(value: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _odds(raw: str, probability: float) -> str:
    """الأودز المحفوظ، أو 1 ÷ الاحتمال إذا كان الملف قديماً بلا عمود أودز."""
    if raw:
        return raw
    return f"{1 / probability:.2f}" if probability > 0 else "-"


def _tag_date(tag: str) -> date | None:
    """تاريخ أول يوم في اسم الملف، أو ``None`` إذا كان الاسم غير مفهوم."""
    try:
        return date.fromisoformat(tag.split("_")[0])
    except ValueError:
        return None


def _fetched_at(path: Path) -> str:
    """وقت آخر تحديث لملف التوقعات (وقت جلبه)."""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    except OSError:
        return "غير معروف"


def latest_predictions_report(wanted: str = "") -> str:
    """نص /next: آخر ملف توقعات محفوظ، أو تاريخ محدَّد."""
    folder = predictions_dir()
    files = sorted(folder.glob("daily_*.csv"), key=lambda p: p.name)
    if not files:
        return (
            "لا توجد توقعات محفوظة حتى الآن.\n"
            "شغّل `python scripts/daily.py --notify` أو انتظر مهمة GitHub Actions اليومية."
        )
    if wanted:
        match = [f for f in files if f.stem == f"daily_{wanted}"] or [
            f for f in files if wanted in f.stem
        ]
        if not match:
            available = "، ".join(f.stem.replace("daily_", "") for f in files[-5:])
            return f"لا يوجد ملف توقعات بتاريخ `{esc(wanted)}`.\nالمتاح: {esc(available)}"
        path = match[-1]
    else:
        path = files[-1]

    with path.open(newline="", encoding="utf-8") as handle:
        rows = [r for r in csv.DictReader(handle) if r.get("home")]
    if not rows:
        return f"ملف التوقعات فارغ: `{esc(path.name)}`"

    tag = path.stem.replace("daily_", "")
    lines = [
        f"**توقعات 1X2 — {esc(tag)}**",
        f"عدد المباريات: {len(rows)}",
        f"جُلب الملف: {esc(_fetched_at(path))}",
    ]
    tag_date = _tag_date(tag)
    if tag_date is not None and tag_date < date.today():
        lines.append(
            f"⚠️ **قائمة قديمة**: تاريخها {tag_date.isoformat()}، واليوم "
            f"{date.today().isoformat()}. لا توجد قائمة أحدث محفوظة."
        )
    lines.append("")
    for row in rows:
        league = row.get("league", "")
        country_en = row.get("country") or league.split("-")[0]
        country = row.get("country_ar") or COUNTRY_AR.get(country_en, country_en)
        competition = row.get("competition") or (
            league.split("-", 1)[1] if "-" in league else league
        )
        p_home, p_draw, p_away = (
            _pct(row.get("p_home")), _pct(row.get("p_draw")), _pct(row.get("p_away")),
        )
        odds_home = _odds(row.get("odds_home", ""), p_home)
        odds_draw = _odds(row.get("odds_draw", ""), p_draw)
        odds_away = _odds(row.get("odds_away", ""), p_away)
        mark = " ⭐" if str(row.get("edge", "")).lower() == "true" else ""
        pick_key = row.get("pick", "")
        pick = PICK_AR.get(pick_key, pick_key)
        pick_odds = {"H": odds_home, "D": odds_draw, "A": odds_away}.get(pick_key, "-")
        lines.append(f"• {esc(country)} · {esc(competition)}: {esc(row['home'])} × {esc(row.get('away', ''))}")
        lines.append(
            f"   1 {odds_home} · X {odds_draw} · 2 {odds_away} → {esc(pick)} {pick_odds}{mark}"
        )
    lines.append("")
    lines.append("1 = فوز الأرض · X = تعادل · 2 = فوز الضيف")
    lines.append("الأرقام = الأودز العادل (1 ÷ الاحتمال)")
    lines.append("⭐ = الاحتمال بين 54% و56%")
    return "\n".join(lines)


class CommandsMixin(HandlerBase):
    """أوامر تيليجرام الأساسية."""

    @staticmethod
    def start_text() -> str:
        """نص /start، ومعه قائمة الأوامر مبنية من ``BOT_COMMANDS`` نفسها."""
        from app.app import BOT_COMMANDS

        lines = [
            "أهلاً بك في **المساعد البحثي والتحليلي** 🤖\n",
            "• أرسل أي سؤال للبحث في **الأرشيف** أولاً مع قراءة تنفيذية وإحصائية وتحليلية عند الحاجة.",
            "• ابدأ سؤالك بـ `بحث ويب:` أو `/web` لإجبار البحث الخارجي في الويب.",
            "• أرسل ملف `.db` أو `.txt` إلى قناة الأرشيف لاستيراده تلقائياً.",
            "• خيارات القنوات: `/channels sync|remove <username>|export`",
            "• تسجيل النتيجة: `/result <مباراة> <نتيجة>`",
            "",
            "**الأوامر**",
        ]
        for name, desc in BOT_COMMANDS:
            lines.append(f"• `/{name}` — {desc}")
        return "\n".join(lines)

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/start — تعريف سريع بالبوت واستخدامه."""
        if not self.is_allowed(update):
            return
        await self.reply(
            context.bot,
            update.effective_chat.id,
            self.start_text(),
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

    async def cmd_next(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/next [التاريخ] — آخر قائمة توقعات 1X2 محفوظة."""
        if not self.is_allowed(update):
            return
        wanted = " ".join(context.args or []).strip()
        text = await run_db(latest_predictions_report, wanted)
        await self.reply(context.bot, update.effective_chat.id, text)


__all__ = ["CommandsMixin", "latest_predictions_report", "predictions_dir"]
