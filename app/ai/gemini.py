"""عميل Gemini: البحث الخارجي (google_search) والتحليل المتقدم.

* يستخدم العميل المشترك في :mod:`app.ai.http`.
* يجرّب الموديلات بالترتيب (الأساسي ثم البدائل).
* يحترم عدّادات الحصة اليومية والشهرية.
* يخزّن نتائج البحث والتحليل في كاش الحالة بمفاتيح ثابتة بين التشغيلات.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.ai import http as shared_http
from app.ai.prompts import (
    EXECUTIVE_ANALYST_SYSTEM_PROMPT,
    analysis_prompt,
    external_search_prompt,
)
from app.ai.websearch import WebSearch, build_digest
from app.config import Settings
from app.storage.state import StateManager
from app.text import norm

logger = logging.getLogger(__name__)

_NO_KEY = "مفتاح Gemini غير مضبوط."
_QUOTA = "انتهت حصة Gemini المجانية (‎20 طلباً لكل موديل يومياً)."
_GENERIC_FAILURE = "تعذر الحصول على استجابة من Gemini."
_GROUNDING = (
    "Google Search غير متاح في الخطة المجانية لموديلات Gemini 3 و4، "
    "ولا توجد نتائج من موفري البحث المجانيين."
)


def stable_digest(text: str) -> str:
    """بصمة ثابتة بين التشغيلات (بدل ``hash`` المتغيّر لكل عملية)."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


class GeminiClient:
    """واجهة Gemini مع كاش وحصص وبدائل موديلات."""

    def __init__(self, settings: Settings, state: StateManager) -> None:
        self.settings = settings
        self.state = state
        self.api_key = settings.gemini_api_key
        self.models = list(settings.gemini_models)
        self.web = WebSearch(settings)

    @property
    def configured(self) -> bool:
        """هل المفتاح والموديلات مضبوطة؟"""
        return bool(self.api_key and self.models)

    async def _call(
        self,
        prompt: str,
        use_search: bool = False,
        temperature: float = 0.2,
    ) -> Tuple[Optional[str], List[Dict[str, str]], str]:
        """يستدعي ``generateContent`` مع تجربة الموديلات البديلة.

        يعيد ``(النص، المصادر، رسالة الخطأ)``.
        """
        if not self.configured:
            return None, [], _NO_KEY
        if not await self.state.acan_use_gemini():
            return None, [], _QUOTA

        last_error = _GENERIC_FAILURE
        client = shared_http.get_client()
        for model in self.models:
            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent"
            )
            payload: Dict[str, Any] = {
                "systemInstruction": {
                    "parts": [{"text": EXECUTIVE_ANALYST_SYSTEM_PROMPT}]
                },
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": temperature, "maxOutputTokens": 1400},
            }
            if use_search:
                payload["tools"] = [{"google_search": {}}]
            try:
                response = await client.post(url, params={"key": self.api_key}, json=payload)
                if response.status_code == 429:
                    last_error = _QUOTA
                    logger.info("حصة Gemini منتهية على الموديل %s", model)
                    continue
                if response.status_code != 200:
                    last_error = f"خطأ من Gemini ({response.status_code})."
                    continue
                data = response.json() or {}
                candidates = data.get("candidates") or []
                if not candidates:
                    continue
                candidate = candidates[0]
                parts = ((candidate.get("content") or {}).get("parts")) or []
                text = "\n".join(
                    part.get("text", "")
                    for part in parts
                    if isinstance(part, dict) and part.get("text")
                ).strip()
                sources: List[Dict[str, str]] = []
                seen_urls: set = set()
                chunks = ((candidate.get("groundingMetadata") or {}).get("groundingChunks")) or []
                for chunk in chunks:
                    web = (chunk or {}).get("web") or {}
                    uri = (web.get("uri") or "").strip()
                    title = (web.get("title") or "مصدر ويب").strip()
                    if uri and uri not in seen_urls:
                        seen_urls.add(uri)
                        sources.append({"title": title, "url": uri})
                if text:
                    await self.state.arecord_gemini_usage()
                    return text, sources, ""
            except (httpx.HTTPError, ValueError) as exc:
                last_error = f"تعذر الاتصال بـ Gemini: {exc}"
                logger.warning("Gemini model %s error: %s", model, type(exc).__name__)
        return None, [], last_error

    async def complete(self, prompt: str, temperature: float = 0.2) -> Optional[str]:
        """نص خام من Gemini (بديل الإثراء عند فشل Cloudflare)."""
        text, _sources, _error = await self._call(
            prompt, use_search=False, temperature=temperature
        )
        return text

    async def search_external(self, query: str) -> Dict[str, Any]:
        """بحث خارجي مجاني موثّق مع كاش 6 ساعات (افتراضياً).

        1. بحث RSS بلا مفاتيح (Google News ثم Bing ثم ويكيبيديا).
        2. إن لم توجد نتائج، نحاول Google Search داخل Gemini.
        """
        cache_key = f"ext:{norm(query)}"
        cached = await self.state.aget_ext_cache(cache_key)
        if cached:
            return cached

        web = await self.web.search(query)
        if web.get("results"):
            results = web.get("results") or []
            text = build_digest(results, self.settings.web_result_limit)
            sources = [
                {"title": item.get("title", "مصدر"), "url": item.get("url", "")}
                for item in results
                if item.get("url")
            ]
            await self.state.asave_ext_cache(cache_key, text, sources)
            return {
                "ok": True,
                "error": "",
                "text": text,
                "sources": sources,
                "provider": web.get("provider", ""),
            }

        if not self.configured:
            return {"ok": False, "error": _NO_KEY, "text": "", "sources": []}
        text, sources, error = await self._call(
            external_search_prompt(query), use_search=True, temperature=0.2
        )
        if not text:
            return {"ok": False, "error": error or _GROUNDING, "text": "", "sources": []}
        await self.state.asave_ext_cache(cache_key, text, sources)
        return {"ok": True, "error": "", "text": text, "sources": sources, "provider": "gemini"}

    async def analyze_archive_and_web(
        self,
        query: str,
        archive_bundle: str,
        ext: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Optional[str], str]:
        """تحليل ثلاثي للأرشيف والويب مع كاش قصير العمر."""
        ext_text = (ext or {}).get("text") or "لا يوجد بحث خارجي مرفق."
        cache_key = (
            f"ana:{norm(query)}:{stable_digest(archive_bundle)}:{stable_digest(ext_text)}"
        )
        cached = await self.state.aget_analysis_cache(cache_key)
        if cached:
            return cached, ""
        text, _sources, error = await self._call(
            analysis_prompt(query, archive_bundle, ext), use_search=False, temperature=0.2
        )
        if text:
            await self.state.asave_analysis_cache(cache_key, text)
            return text, ""
        return None, error


__all__ = ["GeminiClient", "stable_digest"]
