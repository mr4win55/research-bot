"""اختبارات البحث المجاني في الويب واستخراج نص Cloudflare.

كل الاختبارات بلا شبكة: نغذي XML/JSON ثابتاً أو نستبدل دالة الشبكة.
"""

from __future__ import annotations

import asyncio

from app.ai.cloudflare import extract_text
from app.ai.gemini import GeminiClient
from app.ai.websearch import WebSearch, build_digest, clean_text, parse_rss, parse_wikipedia
from app.config import Settings
from app.storage.state import StateManager

SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>أسعار الذهب</title>
<item>
  <title>الذهب يسجل ارتفاعاً جديداً</title>
  <link>https://example.com/gold-1</link>
  <description>&lt;a href="https://example.com"&gt;الذهب&lt;/a&gt; يرتفع &lt;b&gt;1.2%&lt;/b&gt;</description>
  <pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate>
  <source url="https://example.com">مصدر تجريبي</source>
</item>
<item>
  <title>بلا رابط</title>
  <description>هذا العنصر بلا رابط ويجب تجاهله</description>
</item>
<item>
  <title>خبر ثانٍ</title>
  <link>https://example.com/gold-2</link>
  <description>تفاصيل الخبر الثاني</description>
</item>
</channel></rss>"""


def test_clean_text_strips_html_and_spaces() -> None:
    assert clean_text("<b> مرحباً </b>\n  بالعالم ") == "مرحباً بالعالم"


def test_parse_rss_skips_items_without_link() -> None:
    results = parse_rss(SAMPLE_RSS)
    assert len(results) == 2
    assert results[0]["title"] == "الذهب يسجل ارتفاعاً جديداً"
    assert results[0]["url"] == "https://example.com/gold-1"
    assert "<" not in results[0]["snippet"]
    assert results[0]["source"] == "مصدر تجريبي"


def test_parse_rss_handles_broken_xml() -> None:
    assert parse_rss("<rss><channel><item>") == []


def test_build_digest_numbers_results_with_sources() -> None:
    digest = build_digest(
        [
            {"title": "خبر", "url": "https://example.com/a", "snippet": "مقتطف", "source": "مصدر"},
        ]
    )
    assert digest.startswith("1. خبر")
    assert "https://example.com/a" in digest
    assert "مقتطف" in digest


def test_parse_wikipedia_builds_url() -> None:
    data = {
        "query": {
            "pages": {
                "1": {"title": "ذهب", "extract": "الذهب عنصر كيميائي رمزه Au."},
            }
        }
    }
    results = parse_wikipedia(data, "ar")
    assert results[0]["url"].startswith("https://ar.wikipedia.org/wiki/")
    assert results[0]["source"] == "ويكيبيديا"


def test_extract_text_reads_reasoning_when_content_is_null() -> None:
    thinking = {"choices": [{"message": {"content": None, "reasoning": "تفكير الموديل"}}]}
    assert extract_text(thinking) == "تفكير الموديل"
    assert extract_text({"response": "نص مباشر"}) == "نص مباشر"
    assert extract_text({"choices": [{"message": {"content": "نص"}}]}) == "نص"
    assert extract_text({}) == ""


def test_extract_text_reads_list_response() -> None:
    """بعض الموديلات ترجع ``response`` قائمة كائنات، لا نصاً."""
    assert extract_text({"response": [{"text": "جزء أول"}, {"text": "جزء ثاني"}]}) == (
        "جزء أول\nجزء ثاني"
    )
    assert extract_text({"response": ["نص"], "choices": []}) == "نص"
    assert extract_text({"choices": [{"message": {"content": [{"text": "نص"}]}}]}) == "نص"


def _fake_search(results: list) -> WebSearch:
    """بحث وهمي يعيد نتائج ثابتة ويعدّ الاستدعاءات."""

    class _Fake(WebSearch):
        calls = 0

        async def search(self, query: str):  # type: ignore[override]
            type(self).calls += 1
            if not results:
                return {"ok": False, "provider": "", "results": [], "error": "لا نتائج"}
            return {"ok": True, "provider": "google-news", "results": results, "error": ""}

    return _Fake(Settings())


def test_search_external_uses_free_web_results(settings: Settings) -> None:
    state = StateManager(settings)
    client = GeminiClient(settings, state)
    client.web = _fake_search(
        [
            {"title": "خبر", "url": "https://example.com/x", "snippet": "مقتطف", "source": "مصدر"},
        ]
    )

    ext = asyncio.run(client.search_external("أسعار الذهب"))

    assert ext["ok"] is True
    assert ext["provider"] == "google-news"
    assert "https://example.com/x" in ext["text"]
    assert ext["sources"][0]["url"] == "https://example.com/x"


def test_search_external_is_cached(settings: Settings) -> None:
    state = StateManager(settings)
    client = GeminiClient(settings, state)
    client.web = _fake_search(
        [{"title": "خبر", "url": "https://example.com/y", "snippet": "مقتطف", "source": "مصدر"}]
    )

    asyncio.run(client.search_external("موضوع مخزّن"))
    fake_cls = type(client.web)
    before = fake_cls.calls
    asyncio.run(client.search_external("موضوع مخزّن"))

    assert fake_cls.calls == before, "النتيجة المخزّنة يجب ألا تستدعي البحث مجدداً"


def test_quota_defaults_match_free_tier(settings: Settings) -> None:
    assert settings.gemini_daily_req_limit == 20
    assert settings.web_search_enabled is True
