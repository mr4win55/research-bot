"""تركيب تطبيق تيليجرام، منفذ الصحة، والتشغيل الآمن.

ترتيب الإقلاع مهم لثبات البيانات:
1. سجلات آمنة (تحجب التوكن والمفاتيح).
2. استعادة آخر نسخة مثبّتة في قناة الأرشيف **قبل** فتح أي قاعدة بيانات،
   وإلا فُتحت ``matches.db`` القديمة (الفارغة) بعد مسح Render للقرص.
3. بناء الخدمات ثم التشغيل.
4. عند الإيقاف (SIGTERM من Render) نسخة أخيرة قبل مسح القرص.

لا تُطبع أي أسرار في السجلات: التوكن لا يظهر في أي رسالة سجل، ومسار
الويب هو الشيء الوحيد الذي يحتوي التوكن ولا يُسجَّل.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable, Dict, Optional

from telegram import Update
from telegram.error import Conflict, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from app.ai import http as shared_http
from app.ai.cloudflare import CloudflareAIClient
from app.ai.gemini import GeminiClient
from app.archive.reader import ArchiveReader
from app.archive.restore import restore_from_channel
from app.backup import backup_databases
from app.config import Settings, load_settings
from app.handlers.bot import Bot
from app.logging_setup import configure_logging, sensitive_values
from app.storage.state import StateManager

logger = logging.getLogger(__name__)

_STARTED_AT = time.time()
StatusProvider = Callable[[], Dict[str, Any]]

# قائمة الأوامر التي تظهر في زر القائمة داخل تيليجرام (بعد / في المحادثة)
BOT_COMMANDS: tuple = (
    ("start", "بدء البوت وقائمة المساعدة"),
    ("status", "الحصص والصور المقروءة اليوم"),
    ("table", "جدول التذاكر الجديدة"),
    ("last4", "آخر 4 تذاكر من الأرشيف"),
    ("next", "آخر قائمة توقعات 1X2"),
    ("missing", "التذاكر التي ينقصها حقل"),
    ("fill", "إكمال الدوري والبلد بالبحث"),
    ("clean", "حذف الصفوف الخردة"),
    ("export", "ملف CSV بكل التذاكر"),
    ("reset", "إعادة عرض التذاكر المعروضة"),
    ("pull", "سحب منشورات القنوات الآن"),
    ("channels", "إدارة قنوات المصدر"),
    ("backup", "نسخة احتياطية للقواعد"),
    ("result", "تسجيل نتيجة مباراة"),
    ("stats", "نسبة نجاح التوقعات"),
    ("diag", "تشخيص قراءة الأرشيف"),
    ("web", "بحث خارجي في الويب"),
)


async def publish_commands(bot: Any) -> int:
    """يضبط قائمة الأوامر في تيليجرام. يعيد عدد الأوامر المسجّلة (0 عند الفشل)."""
    try:
        from telegram import BotCommand

        await bot.set_my_commands([BotCommand(name, desc) for name, desc in BOT_COMMANDS])
        logger.info("قائمة الأوامر جاهزة: %d أمر", len(BOT_COMMANDS))
        return len(BOT_COMMANDS)
    except Exception as exc:  # noqa: BLE001 - القائمة لا تمنع التشغيل
        logger.warning("تعذر ضبط قائمة الأوامر: %s", type(exc).__name__)
        return 0


@dataclass
class Services:
    """الخدمات الحيّة للعملية الحالية (تُغلق عند الإيقاف)."""

    settings: Settings
    state: StateManager
    archive: ArchiveReader
    gemini: GeminiClient
    cloudflare: CloudflareAIClient
    bot: Bot

    def close(self) -> None:
        """يغلق قواعد البيانات والفهرس."""
        try:
            self.state.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر إغلاق قاعدة الحالة: %s", type(exc).__name__)
        try:
            self.archive.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر إغلاق فهرس الأرشيف: %s", type(exc).__name__)
        try:
            self.bot.match_store.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر إغلاق قاعدة التذاكر: %s", type(exc).__name__)


def build_services(settings: Settings) -> Services:
    """ينشئ كل الخدمات ويشغّل تحديث الفهرس إن أمكن."""
    state = StateManager(settings)
    archive = ArchiveReader(settings)
    gemini = GeminiClient(settings, state)
    cloudflare = CloudflareAIClient(settings, state)
    bot = Bot(settings, state, archive, gemini, cloudflare)
    services = Services(settings, state, archive, gemini, cloudflare, bot)

    # تعبئة الفهرس مرة واحدة عند بدء التشغيل (بدل انتظار أول رسالة)
    started = time.perf_counter()
    try:
        info = archive.warm_index()
        if info.indexed_sources:
            logger.info(
                "فهرس الأرشيف جاهز: %d سجل من %d مصدر في %dms (FTS=%s)",
                info.indexed_docs,
                info.indexed_sources,
                info.elapsed_ms,
                info.fts,
            )
        else:
            logger.info("فهرس الأرشيف محدّث مسبقاً (FTS=%s)", info.fts)
    except Exception as exc:  # noqa: BLE001 - فشل الفهرس لا يمنع التشغيل
        logger.warning("تعذر تجهيز فهرس الأرشيف: %s", type(exc).__name__)
    logger.debug("زمن تجهيز الخدمات: %.0fms", (time.perf_counter() - started) * 1000)
    return services


async def _restore_async(settings: Settings) -> str:
    """ينزّل النسخة المثبّتة ويستعيدها قبل فتح قواعد البيانات."""
    from telegram import Bot as TelegramBot

    reader = ArchiveReader(settings)
    try:
        async with TelegramBot(settings.telegram_bot_token) as bot:
            return await restore_from_channel(bot, settings, reader)
    finally:
        reader.close()


def restore_before_services(settings: Settings) -> str:
    """يستعيد النسخة الاحتياطية قبل بناء الخدمات. يعيد نص الحالة."""
    if not settings.archive_auto_restore:
        return "الاستعادة التلقائية مغلقة (ARCHIVE_AUTO_RESTORE=0)."
    if settings.archive_channel_id is None:
        return "لا توجد قناة أرشيف مضبوطة (ARCHIVE_CHANNEL_ID)."
    try:
        note = asyncio.run(_restore_async(settings))
    except Exception as exc:  # noqa: BLE001 - فشل الاستعادة لا يمنع التشغيل
        logger.warning("فشل الاستعادة التلقائية: %s", type(exc).__name__)
        return "تعذرت الاستعادة التلقائية عند الإقلاع."
    logger.info("استعادة الأرشيف: %s", note)
    return note


def build_application(settings: Optional[Settings] = None, restore_note: str = "") -> Application:
    """يبني تطبيق ``python-telegram-bot`` بكل معالجاته."""
    settings = settings or load_settings()
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN غير مضبوط.")

    services = build_services(settings)
    services.archive.last_restore = restore_note
    bot = services.bot

    async def _post_shutdown(application: Application) -> None:
        for key in ("pull_task", "backup_task"):
            task = application.bot_data.get(key)
            if task is not None and not task.done():
                task.cancel()
        # نسخة أخيرة قبل أن يمسح Render القرص (النشر يرسل SIGTERM)
        if settings.backup_on_shutdown and settings.archive_channel_id is not None:
            try:
                note = await asyncio.wait_for(
                    backup_databases(settings, application.bot, reason="إيقاف"), timeout=25
                )
                logger.info("نسخة الإيقاف: %s", note)
            except Exception as exc:  # noqa: BLE001 - الإيقاف لا يفشل أبداً
                logger.warning("تعذرت نسخة الإيقاف: %s", type(exc).__name__)
        await shared_http.close_client()
        services.close()

    async def _on_startup(application: Application) -> None:
        """يشغّل السحب التلقائي والنسخ الدوري بعد أن أصبح البوت جاهزاً."""
        if getattr(settings, "channel_usernames", ()) or getattr(
            settings, "telegram_string_session", ""
        ):
            async def _loop() -> None:
                """سحب دوري + قراءة الصور المؤجلة عند تجديد الحصة.

                حتى مع ``PULL_INTERVAL_MINUTES=0`` تبقى الحلقة تعمل كل 30 دقيقة:
                الصور المؤجلة تُقرأ تلقائياً بعد 00:00 UTC بلا أمر يدوي.
                """
                from app.alerts import send_note
                from app.collector import collect_all
                from app.collector.ocr_queue import retry_pending
                from app.concurrency import run_db

                await asyncio.sleep(5)
                while True:
                    try:
                        saved = await collect_all(settings, services.archive, services.cloudflare)
                        if saved:
                            await run_db(services.bot.tickets.refresh)
                            logger.info("سحب تلقائي: %d منشور", saved)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("فشل سحب تلقائي: %s", type(exc).__name__)
                    # صور لم تُقرأ بسبب انتهاء الحصة: تُعاد المحاولة الآن
                    try:
                        done = await retry_pending(
                            settings, services.archive, services.cloudflare
                        )
                        if done:
                            await run_db(services.bot.tickets.refresh)
                            logger.info("قراءة صور مؤجلة: %d", done)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("فشل قراءة الصور المؤجلة: %s", type(exc).__name__)
                    local_ready = getattr(
                        getattr(services.cloudflare, "local_ocr", None), "available", False
                    )
                    if getattr(services.cloudflare, "vision_blocked", False) and not local_ready:
                        await send_note(
                            application.bot,
                            settings,
                            "🔒 توقفت قراءة صور القنوات: حصة Cloudflare اليومية انتهت أو "
                            "التوكن مرفوض. الصور الجديدة محفوظة في الطابور وتُقرأ تلقائياً "
                            "بعد تجديد الحصة (00:00 UTC).",
                            fingerprint="ocr_quota",
                        )
                    interval = int(getattr(settings, "pull_interval_minutes", 0) or 0) * 60
                    await asyncio.sleep(max(300, interval if interval > 0 else 1800))
            application.bot_data["pull_task"] = asyncio.ensure_future(_loop())

        # نسخ احتياطي دوري لقواعد البيانات إلى قناة الأرشيف
        if getattr(settings, "archive_channel_id", None) and getattr(settings, "backup_interval_hours", 0):
            async def _backup_loop() -> None:
                await asyncio.sleep(120)
                while True:
                    try:
                        note = await backup_databases(settings, application.bot)
                        logger.info("نسخ احتياطي: %s", note)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("فشل النسخ الاحتياطي: %s", type(exc).__name__)
                    await asyncio.sleep(max(3600, int(settings.backup_interval_hours) * 3600))
            application.bot_data["backup_task"] = asyncio.ensure_future(_backup_loop())

    async def _post_init(application: Application) -> None:
        """يضبط قائمة الأوامر ثم يشغّل مهام الخلفية."""
        await publish_commands(application.bot)
        await _on_startup(application)

    app = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("start", bot.cmd_start))
    app.add_handler(CommandHandler("help", bot.cmd_start))
    app.add_handler(CommandHandler("status", bot.cmd_status))
    app.add_handler(CommandHandler("quota", bot.cmd_status))
    app.add_handler(CommandHandler("diag", bot.cmd_diag))
    app.add_handler(CommandHandler("web", bot.cmd_web))
    app.add_handler(CommandHandler("table", bot.cmd_table))
    app.add_handler(CommandHandler("tickets", bot.cmd_table))
    app.add_handler(CommandHandler("missing", bot.cmd_missing))
    app.add_handler(CommandHandler("fill", bot.cmd_fill))
    app.add_handler(CommandHandler("export", bot.cmd_export))
    app.add_handler(CommandHandler("reset", bot.cmd_reset))
    app.add_handler(CommandHandler("last4", bot.cmd_last4))
    app.add_handler(CommandHandler("next", bot.cmd_next))
    app.add_handler(CommandHandler("pull", bot.cmd_pull))
    app.add_handler(CommandHandler("channels", bot.cmd_channels))
    app.add_handler(CommandHandler("backup", bot.cmd_backup))
    app.add_handler(CommandHandler("clean", bot.cmd_clean))
    app.add_handler(CommandHandler("result", bot.cmd_result))
    app.add_handler(CommandHandler("stats", bot.cmd_stats))
    app.add_handler(CallbackQueryHandler(bot.on_callback))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, bot.on_message))
    app.add_error_handler(on_error)
    app.bot_data["services"] = services
    return app


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """يسجّل الخطأ كاملاً في السجل، ويُرسل تنبيهاً مختصراً بلا أسرار."""
    logger.error(
        "handler error: %s", type(context.error).__name__, exc_info=context.error
    )
    try:
        services = context.application.bot_data.get("services")
        settings = getattr(services, "settings", None)
        if settings is None or not isinstance(context.error, BaseException):
            return
        from app.alerts import send_alert

        await send_alert(
            context.application.bot, settings, context.error, where=type(update).__name__
        )
    except Exception as exc:  # noqa: BLE001 - التنبيه لا يُسقط معالج الأخطاء
        logger.debug("تعذر تنبيه الخطأ: %s", type(exc).__name__)


def _close_app(app: Application) -> None:
    """يغلق قواعد البيانات وعميل HTTP لتطبيق واحد بعد فشل التشغيل."""
    services = app.bot_data.get("services")
    if services is not None:
        try:
            services.close()
        except Exception as exc:  # noqa: BLE001 - الإغلاق لا يجب أن يُسقط المحاولة
            logger.debug("تعذر إغلاق الخدمات: %s", type(exc).__name__)
    try:
        asyncio.run(shared_http.close_client())
    except Exception as exc:  # noqa: BLE001
        logger.debug("تعذر إغلاق عميل HTTP: %s", type(exc).__name__)


def run_polling_resilient(settings: Settings, restore_note: str = "") -> bool:
    """يشغّل long polling ويعيد المحاولة عند تعارض النشر.

    أثناء النشر تبقى النسخة القديمة تعمل، فتنافس الجديدة على getUpdates
    وتحصل على ``Conflict``. الخروج هنا يترك البوت متوقفاً بعد موت القديمة،
    لذلك ننتظر ونجرب من جديد حتى تفرغ الساحة.
    """
    retries = max(1, settings.poll_conflict_retries)
    delay = max(1, settings.poll_conflict_delay)

    for attempt in range(1, retries + 1):
        # نداء بإعداد واحد: بعض الاختبارات تستبدل الدالة ببديل مبسّط
        app = build_application(settings)
        services = app.bot_data.get("services")
        if restore_note and services is not None:
            services.archive.last_restore = restore_note
        try:
            app.run_polling(drop_pending_updates=False, allowed_updates=Update.ALL_TYPES)
            return True
        except Conflict:
            _close_app(app)
            if attempt >= retries:
                logger.warning(
                    "تعارض مستمر بعد %d محاولات: نسخة أخرى تعمل بنفس التوكن.", retries
                )
                return False
            logger.warning(
                "تعارض getUpdates: نسخة أخرى من البوت تعمل. إعادة المحاولة خلال %d ثانية "
                "(محاولة %d/%d).",
                delay,
                attempt,
                retries,
            )
            time.sleep(delay)
            delay = min(delay * 2, 60)
        except TelegramError as exc:
            _close_app(app)
            logger.warning("خطأ تيليجرام عند التشغيل: %s", type(exc).__name__)
            return False
    return False


class _HealthHandler(BaseHTTPRequestHandler):
    """منفذ صحة خفيف: ``/health`` تفاصيل، و``/`` و``/ping`` رد OK.

    لا يلمس تيليجرام ولا الذكاء الاصطناعي، لذلك لا يستهلك أي حصة.
    """

    server_version = "research-bot"

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _payload(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "status": "ok",
            "uptime_seconds": int(time.time() - _STARTED_AT),
        }
        provider = getattr(self.server, "status_provider", None)
        if provider is not None:
            try:
                payload.update(provider() or {})
            except Exception as exc:  # noqa: BLE001 - الصحة لا تفشل
                payload["detail_error"] = type(exc).__name__
        return payload

    def do_GET(self) -> None:  # noqa: N802 - اسم يفرضه BaseHTTPRequestHandler
        path = (self.path or "/").split("?", 1)[0].rstrip("/") or "/"
        if path in ("/health", "/healthz"):
            body = json.dumps(self._payload(), ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path in ("/", "/ping"):
            self._send(200, b"OK", "text/plain; charset=utf-8")
            return
        self._send(404, b"Not Found", "text/plain; charset=utf-8")

    do_HEAD = do_GET

    def log_message(self, *args: object) -> None:
        return


def status_provider(settings: Settings, restore_note: str = "") -> StatusProvider:
    """يربط ``/health`` بحالة الملفات والاستعادة، بلا أي استعلام ثقيل."""
    matches_path = os.path.join(os.path.dirname(settings.state_db_path) or ".", "matches.db")

    def snapshot() -> Dict[str, Any]:
        """حالة الملفات + وضع OCR الحالي (بلا استيراد ثقيل)."""
        try:
            from app.ai.paddle_ocr import memory_headroom_mb

            headroom = memory_headroom_mb()
        except Exception:  # noqa: BLE001 - الصحة لا تفشل
            headroom = None
        return {
            "matches_db": os.path.exists(matches_path),
            "archive_db": os.path.exists(settings.archive_db_path),
            "boot_restore": restore_note,
            "backup_on_shutdown": settings.backup_on_shutdown,
            "ocr_engine": settings.ocr_engine,
            "mem_headroom_mb": headroom,
        }

    return snapshot


def start_health_server(
    port: int, provider: Optional[StatusProvider] = None
) -> Optional[HTTPServer]:
    """يشغّل خادم صحة صغيراً في خيط خفي ويعيده (أو ``None`` عند الفشل)."""
    try:
        server = HTTPServer(("0.0.0.0", port), _HealthHandler)
    except OSError as exc:
        logger.warning("تعذر تشغيل منفذ الصحة على %s: %s", port, exc)
        return None
    server.status_provider = provider  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info("منفذ الصحة يعمل على %s (/health و /ping)", port)
    return server


def stop_health_server(server: Optional[HTTPServer]) -> None:
    """يوقف خادم الصحة بهدوء."""
    if server is None:
        return
    try:
        server.shutdown()
        server.server_close()
    except Exception as exc:  # noqa: BLE001
        logger.debug("تعذر إيقاف منفذ الصحة: %s", type(exc).__name__)


def main() -> int:
    """نقطة التشغيل: polling أو webhook حسب ``WEBHOOK_URL``."""
    configure_logging()
    settings = load_settings()
    configure_logging(secrets=sensitive_values(settings))
    if not settings.telegram_bot_token:
        logger.error("TELEGRAM_BOT_TOKEN غير مضبوط — لا يمكن التشغيل.")
        return 1

    health: Optional[HTTPServer] = None
    try:
        restore_note = restore_before_services(settings)
        if settings.webhook_url:
            app = build_application(settings, restore_note)
            path = settings.telegram_bot_token
            logger.info("التشغيل عبر webhook على المنفذ %s", settings.port)
            app.run_webhook(
                listen="0.0.0.0",
                port=settings.port,
                url_path=path,
                webhook_url=f"{settings.webhook_url.rstrip('/')}/{path}",
                drop_pending_updates=False,
                allowed_updates=Update.ALL_TYPES,
            )
            return 0
        health = start_health_server(settings.port, status_provider(settings, restore_note))
        logger.info("التشغيل عبر long polling")
        return 0 if run_polling_resilient(settings, restore_note) else 1
    except RuntimeError as exc:
        logger.error("%s", exc)
        return 1
    except TelegramError as exc:
        logger.warning("خطأ تيليجرام عند التشغيل: %s", type(exc).__name__)
        return 0
    except KeyboardInterrupt:
        logger.info("إيقاف يدوي.")
        return 0
    finally:
        stop_health_server(health)


__all__ = [
    "Services",
    "build_application",
    "build_services",
    "configure_logging",
    "BOT_COMMANDS",
    "main",
    "publish_commands",
    "restore_before_services",
    "run_polling_resilient",
    "start_health_server",
    "status_provider",
    "stop_health_server",
]
