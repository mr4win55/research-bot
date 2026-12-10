"""بحث ويب مجاني بالكامل بلا مفاتيح ولا اشتراكات.

المشكلة: ``google_search`` في Gemini غير متاح في الخطة المجانية لموديلات
Gemini 3 و4، ومحركات البحث العادية تحجب عناوين مراكز البيانات. الحل هنا:
موجزات RSS العامة من Google News وBing، ثم ملخصات ويكيبيديا كخط أخير.

كل الاستدعاءات بلا مفتاح ولا تسجيل، والحد اليومي يفرضه المزود نفسه.
"""

from __future__ import annotations

import html
import logging
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import quote_plus

import httpx

from app.ai import http as shared_http
from app.config import Settings

logger = logging.getLogger(__name__)

GOOGLE_NEWS_URL = "https://news.google.com/rss/search"
BING_NEWS_URL = "https://www.bing.com/news/search"
BING_WEB_URL = "https://www.bing.com/search"
WIKI_API_URL = "https://{lang}.wikipedia.org/w/api.php"

_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")


def clean_text(raw: Optional[str], limit: int = 320) -> str:
    """يزيل وسوم HTML ويوحّد الفراغات ويقصّ النص."""
    text = html.unescape(_TAG.sub(" ", raw or ""))
    text = _SPACES.sub(" ", text).strip()
    return text[:limit]


def parse_rss(xml_text: str, limit: int = 8) -> List[Dict[str, str]]:
    """يقرأ نتيجة RSS ويعيد عناوين وروابط ومقتطفات.

    يتجاهل أي عنصر ناقص الرابط أو العنوان بدل أن يفشل بالكامل.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    results: List[Dict[str, str]] = []
    for item in root.iter("item"):
        title = clean_text(item.findtext("title"), 200)
        url = (item.findtext("link") or "").strip()
        if not title or not url.startswith("http"):
            continue
        results.append(
            {
                "title": title,
                "url": url,
                "snippet": clean_text(item.findtext("description")),
                "source": clean_text(item.findtext("source"), 80),
                "date": clean_text(item.findtext("pubDate"), 40),
            }
        )
        if len(results) >= limit:
            break
    return results


def parse_wikipedia(data: Dict[str, Any], lang: str, limit: int = 4) -> List[Dict[str, str]]:
    """يحوّل نتيجة ``generator=search`` في ويكيبيديا إلى نتائج موحّدة."""
    pages = ((data.get("query") or {}).get("pages")) or {}
    results: List[Dict[str, str]] = []
    for page in pages.values():
        title = (page.get("title") or "").strip()
        extract = clean_text(page.get("extract"), 400)
        if not title or not extract:
            continue
        results.append(
            {
                "title": title,
                "url": f"https://{lang}.wikipedia.org/wiki/{quote_plus(title.replace(' ', '_'))}",
                "snippet": extract,
                "source": "ويكيبيديا",
                "date": "",
            }
        )
        if len(results) >= limit:
            break
    return results


def build_digest(results: Sequence[Dict[str, str]], limit: int = 6) -> str:
    """يبني تقريراً نصياً مرتباً من نتائج البحث لعرضه أو تحليله."""
    lines: List[str] = []
    for index, item in enumerate(results[:limit], 1):
        head = f"{index}. {item.get('title', '')}"
        meta = " — ".join(
            part
            for part in (item.get("source", ""), item.get("date", ""))
            if part
        )
        lines.append(head)
        if meta:
            lines.append(f"   {meta}")
        lines.append(f"   {item.get('url', '')}")
        if item.get("snippet"):
            lines.append(f"   {item['snippet']}")
        lines.append("")
    return "\n".join(lines).strip()


class WebSearch:
    """بحث ويب مجاني عبر RSS وويكيبيديا مع بدائل متتابعة."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.limit = max(1, settings.web_result_limit)

    # ------------------------------------------------------------- providers
    async def _get(self, url: str, params: Optional[Dict[str, str]] = None) -> str:
        client = shared_http.get_client()
        response = await client.get(url, params=params)
        if response.status_code != 200:
            logger.info("بحث %s رد %s", url.split("/")[2], response.status_code)
            return ""
        return response.text

    async def _google_news(self, query: str) -> List[Dict[str, str]]:
        xml_text = await self._get(
            GOOGLE_NEWS_URL,
            {"q": query, "hl": "ar", "gl": "SA", "ceid": "SA:ar"},
        )
        return parse_rss(xml_text, self.limit) if xml_text else []

    async def _bing_news(self, query: str) -> List[Dict[str, str]]:
        xml_text = await self._get(
            BING_NEWS_URL, {"q": query, "format": "RSS", "setlang": "ar"}
        )
        return parse_rss(xml_text, self.limit) if xml_text else []

    async def _bing_web(self, query: str) -> List[Dict[str, str]]:
        xml_text = await self._get(BING_WEB_URL, {"q": query, "format": "RSS"})
        return parse_rss(xml_text, self.limit) if xml_text else []

    async def _wikipedia(self, query: str) -> List[Dict[str, str]]:
        for lang in ("ar", "en"):
            try:
                text = await self._get(
                    WIKI_API_URL.format(lang=lang),
                    {
                        "action": "query",
                        "format": "json",
                        "generator": "search",
                        "gsrsearch": query,
                        "gsrlimit": str(self.limit),
                        "prop": "extracts",
                        "exintro": "1",
                        "explaintext": "1",
                    },
                )
                if not text:
                    continue
                import json

                results = parse_wikipedia(json.loads(text), lang, self.limit)
            except (httpx.HTTPError, ValueError):
                continue
            if results:
                return results
        return []

    # ---------------------------------------------------------------- public
    async def search(self, query: str) -> Dict[str, Any]:
        """يبحث في الويب بلا مفاتيح ويعيد ``{ok, provider, results, error}``."""
        cleaned = (query or "").strip()
        if not cleaned:
            return {"ok": False, "provider": "", "results": [], "error": "استعلام فارغ."}
        if not self.settings.web_search_enabled:
            return {
                "ok": False,
                "provider": "",
                "results": [],
                "error": "البحث الخارجي مغلق (WEB_SEARCH=0).",
            }

        providers = (
            ("google-news", self._google_news),
            ("bing-web", self._bing_web),
            ("bing-news", self._bing_news),
        )
        for name, provider in providers:
            try:
                results = await provider(cleaned)
            except (httpx.HTTPError, ValueError) as exc:
                logger.info("فشل مزود البحث %s: %s", name, type(exc).__name__)
                continue
            if results:
                return {"ok": True, "provider": name, "results": results, "error": ""}

        try:
            wiki = await self._wikipedia(cleaned)
        except (httpx.HTTPError, ValueError):
            wiki = []
        if wiki:
            return {"ok": True, "provider": "wikipedia", "results": wiki, "error": ""}
        return {
            "ok": False,
            "provider": "",
            "results": [],
            "error": "لم أجد نتائج ويب لهذا الاستعلام.",
        }


__all__ = [
    "WebSearch",
    "build_digest",
    "clean_text",
    "parse_rss",
    "parse_wikipedia",
]
