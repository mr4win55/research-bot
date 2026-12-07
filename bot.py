import site
from pathlib import Path

# إضافة حزم البيئة الافتراضية .venv إن وُجدت قبل استيراد المكتبات الخارجية
_venv_site = Path(__file__).resolve().parent / ".venv" / "lib"
if _venv_site.exists():
    for _p in _venv_site.glob("python*/site-packages"):
        site.addsitedir(str(_p))

import asyncio
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
from ddgs import DDGS
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

# إعداد السجلات
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# قراءة المتغيرات البيئية
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
MISTRAL_API_KEY = os.getenv("MISTRAL_API_KEY", "").strip()
ALLOWED_CHAT_ID_RAW = os.getenv("ALLOWED_CHAT_ID", "").strip()
MISTRAL_MODEL = os.getenv("MISTRAL_MODEL", "mistral-small-latest").strip()
PORT = int(os.getenv("PORT", "10000"))

ALLOWED_CHAT_ID: int | None = None
if ALLOWED_CHAT_ID_RAW:
    try:
        ALLOWED_CHAT_ID = int(ALLOWED_CHAT_ID_RAW)
    except ValueError:
        logger.warning("ALLOWED_CHAT_ID ليس رقماً صحيحاً؛ سيتم تجاهل التقييد الرقمي.")

# أرشيف بسيط داخل الذاكرة لآخر الأبحاث لكل محادثة
RESEARCH_ARCHIVE: dict[int, list[dict[str, Any]]] = {}


class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK - Bot is running")

    def log_message(self, format: str, *args: Any) -> None:
        return


def start_health_server() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthCheckHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Health server listening on port %s", PORT)


def is_authorized(update: Update) -> bool:
    if ALLOWED_CHAT_ID is None:
        return True
    chat = update.effective_chat
    return chat is not None and chat.id == ALLOWED_CHAT_ID


async def call_mistral(prompt: str) -> str:
    if not MISTRAL_API_KEY:
        raise RuntimeError("المتغير البيئي MISTRAL_API_KEY غير مضبوط.")

    url = "https://api.mistral.ai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {MISTRAL_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": MISTRAL_MODEL,
        "messages": [{"role": "user", "content": prompt}],
    }

    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()

    choices = data.get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    return (message.get("content") or "").strip()


def search_duckduckgo(query: str, max_results: int = 6) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    with DDGS() as ddgs:
        for item in ddgs.text(query, max_results=max_results):
            results.append(
                {
                    "title": item.get("title", ""),
                    "href": item.get("href", ""),
                    "body": item.get("body", ""),
                }
            )
    return results


async def generate_search_queries(topic: str) -> list[str]:
    if not MISTRAL_API_KEY:
        return [topic]

    prompt = (
        "حوّل موضوع البحث التالي إلى 3 استعلامات بحث قصيرة ودقيقة لمحرك البحث "
        "(باللغة المناسبة للموضوع، دون ترقيم زائد أو شرح). أعد النتيجة كقائمة JSON من نصوص فقط.\n"
        f"الموضوع: {topic}"
    )
    try:
        content = await call_mistral(prompt)
        cleaned = content.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        parsed = json.loads(cleaned)
        if isinstance(parsed, list):
            queries = [str(q).strip() for q in parsed if str(q).strip()]
            if queries:
                return queries[:3]
    except Exception:
        pass
    return [topic]


async def synthesize_research(topic: str, sources: list[dict[str, str]]) -> str:
    if not MISTRAL_API_KEY:
        lines = [f"نتائج البحث حول: {topic}\n"]
        for idx, s in enumerate(sources, start=1):
            lines.append(f"{idx}. {s['title']}\n{s['body']}\n{s['href']}\n")
        return "\n".join(lines)

    formatted_sources = "\n".join(
        f"- [{i}] العنوان: {s['title']} | الرابط: {s['href']} | الملخص: {s['body']}"
        for i, s in enumerate(sources, start=1)
    )
    prompt = (
        "أنت باحث دقيق ومنظّم. لخّص المعلومات التالية للإجابة عن الموضوع المطلوب "
        "بأسلوب واضح ومنهجي مع الإشارة إلى أرقام المصادر [1]، [2]، إلخ، وتجنّب اختلاق أي معلومة "
        "غير موجودة في المصادر.\n\n"
        f"الموضوع: {topic}\n\n"
        f"المصادر:\n{formatted_sources}"
    )
    text = await call_mistral(prompt)
    return text or "تعذر إنشاء التقرير."


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.message:
        return
    await update.message.reply_text(
        "أهلاً بك! أرسل أي موضوع بحث وسأقوم بتوليد استعلامات، البحث في الويب، وإعداد ملخص بالمصادر.\n"
        "الأوامر المتاحة:\n"
        "/start - بدء الاستخدام\n"
        "/archive - عرض آخر الأبحاث المحفوظة في هذه الجلسة"
    )


async def archive_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.message or not update.effective_chat:
        return
    chat_id = update.effective_chat.id
    items = RESEARCH_ARCHIVE.get(chat_id, [])
    if not items:
        await update.message.reply_text("لا توجد أبحاث محفوظة في الأرشيف بعد.")
        return

    lines = ["📚 آخر الأبحاث المحفوظة:\n"]
    for idx, entry in enumerate(reversed(items[-5:]), start=1):
        lines.append(f"{idx}. {entry['topic']} ({len(entry['sources'])} مصادر)")
    await update.message.reply_text("\n".join(lines))


async def handle_research_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.message or not update.message.text or not update.effective_chat:
        return

    topic = update.message.text.strip()
    if not topic:
        return

    status_msg = await update.message.reply_text("🔎 جاري تجهيز استعلامات البحث...")

    try:
        queries = await generate_search_queries(topic)
        await status_msg.edit_text(f"🌐 جاري البحث في الويب ({len(queries)} استعلامات)...")

        all_results: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        for q in queries:
            found = await asyncio.to_thread(search_duckduckgo, q, 4)
            for item in found:
                url = item.get("href", "")
                if url and url not in seen_urls:
                    seen_urls.add(url)
                    all_results.append(item)

        if not all_results:
            await status_msg.edit_text("لم أجد نتائج بحث كافية لهذا الموضوع. جرّب صياغة أخرى.")
            return

        await status_msg.edit_text("✍️ جاري تحليل النتائج وصياغة التقرير...")
        report = await synthesize_research(topic, all_results[:8])

        sources_text = "\n".join(
            f"[{i}] {s['title']} - {s['href']}"
            for i, s in enumerate(all_results[:8], start=1)
        )
        full_reply = f"{report}\n\n🔗 المصادر:\n{sources_text}"

        chat_id = update.effective_chat.id
        RESEARCH_ARCHIVE.setdefault(chat_id, []).append(
            {"topic": topic, "sources": all_results[:8]}
        )

        await status_msg.delete()

        max_len = 4000
        for i in range(0, len(full_reply), max_len):
            await update.message.reply_text(full_reply[i : i + max_len], disable_web_page_preview=True)

    except Exception as exc:
        logger.exception("Error while processing research topic: %s", exc)
        await status_msg.edit_text(f"⚠️ حدث خطأ أثناء البحث: {exc}")


def main() -> None:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("المتغير البيئي TELEGRAM_BOT_TOKEN غير مضبوط.")

    start_health_server()

    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("archive", archive_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_research_message))

    logger.info("Bot is running...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
