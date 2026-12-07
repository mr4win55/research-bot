import site
from pathlib import Path

# إضافة حزم البيئة الافتراضية .venv إن وُجدت قبل استيراد المكتبات الخارجية
_venv_site = Path(__file__).resolve().parent / ".venv" / "lib"
if _venv_site.exists():
    for _p in _venv_site.glob("python*/site-packages"):
        site.addsitedir(str(_p))

import asyncio
import base64
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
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
ARCHIVE_CHANNEL_ID_RAW = os.getenv("ARCHIVE_CHANNEL_ID", "").strip()
MISTRAL_MODEL = os.getenv("MISTRAL_MODEL", "mistral-small-latest").strip()
PORT = int(os.getenv("PORT", "10000"))


def parse_optional_int(raw: str, name: str) -> int | None:
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        logger.warning("%s ليس رقماً صحيحاً؛ سيتم تجاهله.", name)
        return None


ALLOWED_CHAT_ID: int | None = parse_optional_int(ALLOWED_CHAT_ID_RAW, "ALLOWED_CHAT_ID")
ARCHIVE_CHANNEL_ID: int | None = parse_optional_int(ARCHIVE_CHANNEL_ID_RAW, "ARCHIVE_CHANNEL_ID")

# أرشيف آخر الأبحاث لكل محادثة
RESEARCH_ARCHIVE: dict[int, list[dict[str, Any]]] = {}

# تخزين محتوى ملف أرشيف السكرتير المجلوب من القناة الخاصة
SECRETARY_ARCHIVE_DATA: dict[str, str] = {
    "name": "",
    "content": "",
}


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


def extract_text_from_sqlite_bytes(raw_bytes: bytes, max_chars: int = 12000) -> str:
    """يستخرج الجداول والصفوف من قاعدة بيانات SQLite بصيغة نصية مقروءة."""
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp.write(raw_bytes)
            tmp_path = tmp.name

        conn = sqlite3.connect(tmp_path)
        cursor = conn.cursor()
        tables = [
            row[0]
            for row in cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
            ).fetchall()
        ]

        sections: list[str] = []
        total_len = 0

        for table in tables:
            safe_table = table.replace('"', '""')
            cols = [col[1] for col in cursor.execute(f'PRAGMA table_info("{safe_table}");').fetchall()]
            rows = cursor.execute(f'SELECT * FROM "{safe_table}" LIMIT 200;').fetchall()

            table_lines = [f"=== جدول: {table} ==="]
            if cols:
                table_lines.append("الأعمدة: " + " | ".join(str(c) for c in cols))
            for r in rows:
                formatted_row = " | ".join(
                    "" if val is None else str(val).replace("\n", " ").strip()
                    for val in r
                )
                table_lines.append(f"- {formatted_row}")

            block = "\n".join(table_lines)
            if total_len + len(block) > max_chars:
                remaining = max(0, max_chars - total_len)
                if remaining > 50:
                    sections.append(block[:remaining] + "\n...[تم الاقتطاع لضبط الحجم]")
                break

            sections.append(block)
            total_len += len(block) + 2

        conn.close()
        return "\n\n".join(sections).strip()
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def parse_archive_bytes(file_name: str, raw_bytes: bytes) -> str:
    is_sqlite = raw_bytes.startswith(b"SQLite format 3") or file_name.lower().endswith(
        (".db", ".sqlite", ".sqlite3")
    )
    if is_sqlite:
        return extract_text_from_sqlite_bytes(raw_bytes, max_chars=12000)
    return raw_bytes.decode("utf-8", errors="replace").strip()[:12000]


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

    async with httpx.AsyncClient(timeout=90.0) as client:
        response = await client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()

    choices = data.get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    return (message.get("content") or "").strip()


async def handle_channel_archive_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """يلتقط ملف أو رسالة أرشيف السكرتير المرسلة في القناة الخاصة."""
    msg = update.channel_post or update.edited_channel_post
    if not msg or ARCHIVE_CHANNEL_ID is None or msg.chat.id != ARCHIVE_CHANNEL_ID:
        return

    if msg.document:
        doc = msg.document
        file_name = doc.file_name or "secretary_archive.db"
        try:
            tg_file = await context.bot.get_file(doc.file_id)
            raw_bytes = bytes(await tg_file.download_as_bytearray())
            text = await asyncio.to_thread(parse_archive_bytes, file_name, raw_bytes)
            if text:
                SECRETARY_ARCHIVE_DATA["name"] = file_name
                SECRETARY_ARCHIVE_DATA["content"] = text
                logger.info("تم تحديث ملف أرشيف السكرتير من القناة: %s", file_name)
        except Exception as exc:
            logger.exception("تعذر قراءة ملف الأرشيف من القناة: %s", exc)
    elif msg.text:
        SECRETARY_ARCHIVE_DATA["name"] = "channel_note"
        SECRETARY_ARCHIVE_DATA["content"] = msg.text.strip()[:12000]
        logger.info("تم تحديث نص أرشيف السكرتير من القناة.")


BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ar,en-US;q=0.9,en;q=0.8",
}

TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "").strip()
BRAVE_API_KEY = os.getenv("BRAVE_API_KEY", "").strip()


def _strip_tags(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")
    return (
        text.replace("&amp;", "&")
        .replace("&quot;", '"')
        .replace("&#x27;", "'")
        .replace("&#39;", "'")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .strip()
    )


def _clean_ddg_href(href: str) -> str:
    href = href.replace("&amp;", "&")
    if href.startswith("//"):
        href = "https:" + href
    if "uddg=" in href:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        if "uddg" in qs:
            return qs["uddg"][0]
    return href


def _search_tavily(query: str, max_results: int) -> list[dict[str, str]]:
    if not TAVILY_API_KEY:
        return []
    try:
        with httpx.Client(timeout=25.0) as client:
            resp = client.post(
                "https://api.tavily.com/search",
                json={"api_key": TAVILY_API_KEY, "query": query, "max_results": max_results},
            )
            resp.raise_for_status()
            data = resp.json()
        return [
            {"title": r.get("title", ""), "href": r.get("url", ""), "body": r.get("content", "")[:500]}
            for r in data.get("results", [])
            if r.get("url")
        ]
    except Exception as exc:
        logger.warning("Tavily search failed: %s", exc)
        return []


def _search_brave(query: str, max_results: int) -> list[dict[str, str]]:
    if not BRAVE_API_KEY:
        return []
    try:
        with httpx.Client(timeout=25.0) as client:
            resp = client.get(
                "https://api.search.brave.com/res/v1/web/search",
                params={"q": query, "count": max_results},
                headers={"X-Subscription-Token": BRAVE_API_KEY, "Accept": "application/json"},
            )
            resp.raise_for_status()
            data = resp.json()
        return [
            {"title": r.get("title", ""), "href": r.get("url", ""), "body": _strip_tags(r.get("description", ""))}
            for r in (data.get("web") or {}).get("results", [])
            if r.get("url")
        ]
    except Exception as exc:
        logger.warning("Brave search failed: %s", exc)
        return []


def _search_ddg_html(query: str, max_results: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True, headers=BROWSER_HEADERS) as client:
            resp = client.post("https://html.duckduckgo.com/html/", data={"q": query})
            if resp.status_code != 200:
                logger.warning("DDG html status %s", resp.status_code)
                return []
            html = resp.text

        links = re.findall(
            r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        snippets = re.findall(
            r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|td)>',
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        for idx, (href, raw_title) in enumerate(links[:max_results]):
            url = _clean_ddg_href(href)
            title = _strip_tags(raw_title)
            body = _strip_tags(snippets[idx]) if idx < len(snippets) else ""
            if url.startswith("http") and title:
                results.append({"title": title, "href": url, "body": body})
    except Exception as exc:
        logger.warning("DDG html failed: %s", exc)
    return results


def _search_ddg_lite(query: str, max_results: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True, headers=BROWSER_HEADERS) as client:
            resp = client.post("https://lite.duckduckgo.com/lite/", data={"q": query})
            if resp.status_code != 200:
                logger.warning("DDG lite status %s", resp.status_code)
                return []
            html = resp.text

        links = re.findall(
            r"<a[^>]*href=[\"']([^\"']+)[\"'][^>]*class=[\"']result-link[\"'][^>]*>(.*?)</a>"
            r"|<a[^>]*class=[\"']result-link[\"'][^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>",
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        snippets = re.findall(
            r"class=[\"']result-snippet[\"'][^>]*>(.*?)</td>",
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        for idx, m in enumerate(links[:max_results]):
            href = m[0] or m[2]
            raw_title = m[1] or m[3]
            url = _clean_ddg_href(href)
            title = _strip_tags(raw_title)
            body = _strip_tags(snippets[idx]) if idx < len(snippets) else ""
            if url.startswith("http") and title:
                results.append({"title": title, "href": url, "body": body})
    except Exception as exc:
        logger.warning("DDG lite failed: %s", exc)
    return results


def _decode_bing_href(href: str) -> str:
    href = href.replace("&amp;", "&")
    if "bing.com/ck/a" in href:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        u = (qs.get("u") or [""])[0]
        if u.startswith("a1"):
            u = u[2:]
            try:
                u += "=" * (-len(u) % 4)
                return base64.urlsafe_b64decode(u).decode("utf-8", errors="replace")
            except Exception:
                return ""
    return href


def _search_bing(query: str, max_results: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True, headers=BROWSER_HEADERS) as client:
            resp = client.get("https://www.bing.com/search", params={"q": query, "count": max_results * 2})
            if resp.status_code != 200:
                logger.warning("Bing status %s", resp.status_code)
                return []
            html = resp.text

        blocks = re.findall(
            r'<li[^>]*class="[^"]*b_algo[^"]*"[^>]*>(.*?)</li>',
            html,
            flags=re.DOTALL | re.IGNORECASE,
        )
        for block in blocks:
            m = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, flags=re.DOTALL | re.IGNORECASE)
            if not m:
                continue
            url = _decode_bing_href(m.group(1))
            title = _strip_tags(m.group(2))
            p = re.search(r"<p[^>]*>(.*?)</p>", block, flags=re.DOTALL | re.IGNORECASE)
            body = _strip_tags(p.group(1)) if p else ""
            if url.startswith("http") and title:
                results.append({"title": title, "href": url, "body": body})
            if len(results) >= max_results:
                break
    except Exception as exc:
        logger.warning("Bing failed: %s", exc)
    return results


def search_duckduckgo(query: str, max_results: int = 6) -> list[dict[str, str]]:
    """بحث متعدد المصادر: Tavily/Brave (إن توفر مفتاح) ثم DDG ثم Bing."""
    engines = (_search_tavily, _search_brave, _search_ddg_html, _search_ddg_lite, _search_bing)
    for engine in engines:
        try:
            results = engine(query, max_results)
        except BaseException as exc:  # noqa: BLE001
            logger.warning("%s crashed: %s", engine.__name__, exc)
            continue
        if results:
            logger.info("Search '%s' served by %s (%d results)", query, engine.__name__, len(results))
            return results
    logger.warning("All search engines returned nothing for '%s'", query)
    return []


async def generate_search_queries(request_text: str, archive_text: str) -> list[str]:
    if not MISTRAL_API_KEY:
        return [request_text]

    archive_section = (
        f"معلومات من ملف أرشيف السكرتير:\n{archive_text[:4000]}\n\n"
        if archive_text
        else ""
    )
    prompt = (
        "أنت مساعد بحثي ذكي. ادمج معلومات أرشيف السكرتير (إن وُجدت) مع طلب المستخدم "
        "لتوليد 3 استعلامات بحث قصيرة ودقيقة لمحرك البحث (باللغة المناسبة للموضوع، "
        "دون ترقيم زائد أو شرح). أعد النتيجة كقائمة JSON من نصوص فقط.\n\n"
        f"{archive_section}"
        f"طلب المستخدم: {request_text}"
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
    return [request_text]


async def synthesize_organized_response(
    request_text: str,
    archive_text: str,
    sources: list[dict[str, str]],
) -> str:
    if not MISTRAL_API_KEY:
        lines = [f"الطلب: {request_text}\n", "نتائج البحث:\n"]
        for idx, s in enumerate(sources, start=1):
            lines.append(f"{idx}. {s['title']}\n{s['body']}\n{s['href']}\n")
        return "\n".join(lines)

    formatted_sources = "\n".join(
        f"- [{i}] العنوان: {s['title']} | الرابط: {s['href']} | الملخص: {s['body']}"
        for i, s in enumerate(sources, start=1)
    )
    archive_block = (
        f"محتوى ملف أرشيف السكرتير:\n{archive_text[:6000]}\n\n"
        if archive_text
        else "لا يوجد ملف أرشيف سكرتير محمّل حالياً.\n\n"
    )
    prompt = (
        "أنت سكرتير وباحث منظّم للغاية. استخدم معلومات ملف أرشيف السكرتير ونتائج البحث "
        "للإجابة عن طلب المستخدم، ثم رتّب الإجابة والنتائج بدقة حسب التنظيم أو الصيغة "
        "التي طلبها المستخدم. أشر إلى أرقام المصادر [1]، [2]، إلخ عند الاستناد لنتائج البحث، "
        "وميّز بوضوح بين معلومات الأرشيف وما جاء من نتائج البحث دون اختلاق معلومات غير موجودة.\n\n"
        f"{archive_block}"
        f"طلب المستخدم وطريقة التنظيم المطلوبة:\n{request_text}\n\n"
        f"نتائج البحث:\n{formatted_sources}"
    )
    text = await call_mistral(prompt)
    return text or "تعذر إنشاء التقرير المنظّم."


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.message:
        return
    archive_status = (
        f"محمّل ({SECRETARY_ARCHIVE_DATA['name']})"
        if SECRETARY_ARCHIVE_DATA["content"]
        else "غير محمّل بعد (أرسل أو أعد توجيه ملف الأرشيف في القناة الخاصة)"
    )
    await update.message.reply_text(
        "أهلاً بك! أرسل طلبك مع طريقة التنظيم المطلوبة وسأدمجه مع أرشيف السكرتير وأبحث وأرتّب لك الإجابة.\n"
        f"حالة ملف أرشيف السكرتير: {archive_status}\n\n"
        "الأوامر المتاحة:\n"
        "/start - بدء الاستخدام\n"
        "/archive - عرض آخر الأبحاث المحفوظة\n"
        "/secretary - عرض حالة ملف أرشيف السكرتير المحمّل"
    )


async def secretary_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update) or not update.message:
        return
    if not SECRETARY_ARCHIVE_DATA["content"]:
        await update.message.reply_text(
            "لم يتم التقاط ملف أرشيف السكرتير بعد.\n"
            "تأكد من إضافة البوت كمشرف في القناة الخاصة، ثم أرسل الملف أو أعد توجيهه داخل القناة."
        )
        return
    preview = SECRETARY_ARCHIVE_DATA["content"][:500]
    await update.message.reply_text(
        f"📁 ملف الأرشيف النشط: {SECRETARY_ARCHIVE_DATA['name']}\n"
        f"الطول المحفوظ: {len(SECRETARY_ARCHIVE_DATA['content'])} حرف\n\n"
        f"مقتطف:\n{preview}"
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

    request_text = update.message.text.strip()
    if not request_text:
        return

    archive_text = SECRETARY_ARCHIVE_DATA.get("content", "")
    status_msg = await update.message.reply_text("📁 جاري دمج أرشيف السكرتير وتجهيز استعلامات البحث...")

    try:
        queries = await generate_search_queries(request_text, archive_text)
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
            await status_msg.edit_text("لم أجد نتائج بحث كافية لهذا الطلب. جرّب صياغة أخرى.")
            return

        await status_msg.edit_text("🗂️ جاري ترتيب النتائج وصياغة الإجابة حسب طلبك...")
        organized_reply = await synthesize_organized_response(request_text, archive_text, all_results[:8])

        sources_text = "\n".join(
            f"[{i}] {s['title']} - {s['href']}"
            for i, s in enumerate(all_results[:8], start=1)
        )
        full_reply = f"{organized_reply}\n\n🔗 المصادر:\n{sources_text}"

        chat_id = update.effective_chat.id
        RESEARCH_ARCHIVE.setdefault(chat_id, []).append(
            {"topic": request_text, "sources": all_results[:8]}
        )

        await status_msg.delete()

        max_len = 4000
        for i in range(0, len(full_reply), max_len):
            await update.message.reply_text(full_reply[i : i + max_len], disable_web_page_preview=True)

    except Exception as exc:
        logger.exception("Error while processing organized research request: %s", exc)
        await status_msg.edit_text(f"⚠️ حدث خطأ أثناء المعالجة: {exc}")


def main() -> None:
    if not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("المتغير البيئي TELEGRAM_BOT_TOKEN غير مضبوط.")

    start_health_server()

    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("secretary", secretary_command))
    app.add_handler(CommandHandler("archive", archive_command))
    app.add_handler(MessageHandler(filters.ChatType.CHANNEL, handle_channel_archive_update))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_research_message))

    logger.info("Bot is running...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()