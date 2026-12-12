"""سحب منشورات قنوات تيليجرام العامة عبر t.me/s (بدون اشراف).

يعيد قائمة رسائل بالشكل نفسه الذي تنتجه app.matches.source، لتُدمج
في خط الاستخراج (parse_messages). الصور تُعاد كروابط (سيتم OCR لاحقاً).
"""

from __future__ import annotations

import html as _html
import logging
import re
from typing import Any, Dict, List

from app.ai import http as shared_http
from app.archive.reader import ArchiveReader
from app.config import Settings

logger = logging.getLogger(__name__)

_POST_RE = re.compile(r'data-post="([^"]+)"')
_TEXT_RE = re.compile(r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>', re.S)
_IMG_RE = re.compile(r'background-image:url\(&#39;([^&#]+)&#39;\)')
_IMG_RE2 = re.compile(r"background-image:url\('([^']+)'\)")
_TIME_RE = re.compile(r'<time[^>]*datetime="([^"]+)"')


def image_mime(data: bytes) -> str:
    """يحدد نوع الصورة من بايتاتها حتى لا نرسل نوعاً خاطئاً للنموذج."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _strip_tags(s: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return _html.unescape(s).strip()


async def fetch_channel_posts(username: str, limit: int = 30) -> List[Dict[str, Any]]:
    """يجلب آخر منشورات قناة عامة. username بدون @."""
    name = (username or "").strip().lstrip("@")
    if not name:
        return []
    url = f"https://t.me/s/{name}"
    try:
        client = shared_http.get_client()
        resp = await client.get(url)
        if resp.status_code != 200:
            logger.warning("scrape %s status %s", name, resp.status_code)
            return []
        page = resp.text
    except Exception as exc:  # noqa: BLE001
        logger.warning("scrape %s failed: %s", name, type(exc).__name__)
        return []

    # split into post blocks by data-post markers
    markers = list(_POST_RE.finditer(page))
    out: List[Dict[str, Any]] = []
    for i, m in enumerate(markers):
        key = m.group(1)
        start = m.start()
        end = markers[i + 1].start() if i + 1 < len(markers) else len(page)
        block = page[start:end]
        text_m = _TEXT_RE.search(block)
        text = _strip_tags(text_m.group(1)) if text_m else ""
        img_m = _IMG_RE.search(block) or _IMG_RE2.search(block)
        img_url = img_m.group(1) if img_m else ""
        time_m = _TIME_RE.search(block)
        posted = ""
        if time_m:
            posted = time_m.group(1)[:16].replace("T", " ")
        body = text
        if img_url:
            body = (body + "\n[صورة: " + img_url + "]").strip()
        if not body:
            continue
        out.append(
            {
                "channel": name,
                "msg_key": key,
                "raw": text,
                "image": img_url,
                "posted": posted,
            }
        )
        if len(out) >= limit:
            break
    # newest last in page; keep as is (source order)
    return out[-limit:] if len(out) > limit else out


async def pull_channels(
    settings: "Settings",
    archive: Any,
    cloudflare: Any,
    usernames: Any = None,
) -> int:
    """يجلب منشورات القنوات العامة ويحفظها (مع OCR للصور). يعيد عدد المحفوظة.

    ``usernames`` تسمح بتمرير القائمة المدمجة (بيئة + مكتشفة). الافتراضي
    هو ``CHANNEL_USERNAMES`` وحدها.
    """
    from app.concurrency import run_db

    if usernames is None:
        usernames = getattr(settings, "channel_usernames", ()) or ()
    usernames = [
        str(name) for name in usernames if not str(name).lstrip("-").isdigit()
    ]
    total = 0
    for username in usernames:
        posts = await fetch_channel_posts(username)
        for p in posts:
            body = (p.get("raw") or "").strip()
            img_url = (p.get("image") or "").strip()
            image_text = ""
            image_key = f"url:{img_url}" if img_url else ""
            if img_url and cloudflare is not None and getattr(cloudflare, "configured", False):
                try:
                    client = shared_http.get_client()
                    resp = await client.get(img_url)
                    if resp.status_code == 200:
                        image_bytes = resp.content
                        image_text = await cloudflare.ocr_image(
                            image_bytes, image_mime(image_bytes), key=image_key
                        ) or ""
                    else:
                        logger.info(
                            "تنزيل صورة %s رد %s", p.get("msg_key"), resp.status_code
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "تعذر تنزيل/OCR صورة: %s: %s",
                        type(exc).__name__,
                        str(exc)[:200],
                    )
                if not image_text and getattr(cloudflare, "last_error", "") in (
                    "daily_limit",
                    "blocked",
                ):
                    from app.collector.ocr_queue import enqueue

                    await enqueue(
                        getattr(cloudflare, "state", None), image_key, "url", img_url
                    )
            if image_text:
                body = (body + "\n[نص مستخرج من الصورة: " + image_text + "]").strip()
            if not body:
                continue
            from app.text import BACKUP_MARK, norm
            if BACKUP_MARK in norm(body):
                continue
            ok = await run_db(
                archive.ingest_channel_message,
                p.get("channel") or username,
                None,
                p.get("posted") or "",
                body,
            )
            if ok:
                total += 1
    logger.info("سحب القنوات: %d منشور محفوظ", total)
    return total


__all__ = ["fetch_channel_posts", "image_mime", "pull_channels"]