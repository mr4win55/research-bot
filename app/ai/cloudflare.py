"""عميل Cloudflare Workers AI: التحليل والتنسيق والقراءة التنفيذية.

* الخطة المجانية تعطي 10,000 neuron يومياً — أي مئات الردود القصيرة.
* موديلات التفكير (gpt-oss وglm) ترجع أحياناً ``content=null`` مع حقل
  ``reasoning``؛ لذلك نقرأ الاثنين بدل أن يضيع الرد.
* محاولة واحدة لكل موديل، بلا أي استدعاء مدفوع.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import Any, Dict, Optional

import httpx

from app.ai import http as shared_http
from app.ai.ocr import OCR_NEURONS, OCRRunner
from app.ai.paddle_ocr import PaddleOCRReader
from app.ai.prompts import EXECUTIVE_ANALYST_SYSTEM_PROMPT, analysis_prompt, formatting_prompt
from app.config import Settings
from app.storage.state import StateManager

logger = logging.getLogger(__name__)


def _as_text(value: Any) -> str:
    """يحوّل قيمة الرد إلى نص، حتى لو رجع الموديل قائمة أو كائناً."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts = [_as_text(item) for item in value]
        return "\n".join(part for part in parts if part).strip()
    if isinstance(value, dict):
        for key in ("text", "content", "response", "reasoning"):
            text = _as_text(value.get(key))
            if text:
                return text
        return ""
    return str(value).strip()


def parse_stream_answer(body: str) -> str:
    """يقرأ نص ``answer`` من رد Workers AI المتدفق (SSE).

    موديلات الرؤية ترجع ``result`` فارغاً في الوضع العادي، ولا يظهر النص
    إلا في أحداث ``data:`` داخل ``chunk.answer``. كل حدث يحمل النص التراكمي
    كاملاً، فنأخذ آخر نص غير فارغ بدل لصق القطع (وإلا تكرر النص).
    """
    answer_text = ""
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[len("data:") :].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        chunk = event.get("chunk")
        if not isinstance(chunk, dict):
            continue
        answer = chunk.get("answer")
        if isinstance(answer, str) and answer.strip():
            answer_text = answer
    return answer_text.strip()


def extract_text(result: Dict[str, Any]) -> str:
    """يستخرج نص الرد من أي صيغة يعيدها Workers AI.

    الترتيب: ``response`` ثم ``choices[0].message.content`` ثم ``reasoning``.
    القيم قد ترجع نصاً أو قائمة أو كائناً، وكلها تُحوّل إلى نص.
    """
    if not isinstance(result, dict):
        return _as_text(result)
    text = _as_text(result.get("response"))
    if text:
        return text
    choices = result.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") or {}
        if not isinstance(message, dict):
            return _as_text(message)
        text = _as_text(message.get("content"))
        if text:
            return text
        return _as_text(message.get("reasoning"))
    return _as_text(result.get("reasoning"))


class CloudflareAIClient:
    """واجهة Cloudflare Workers AI مع بدائل موديلات وحصة يومية."""

    def __init__(self, settings: Settings, state: StateManager) -> None:
        self.settings = settings
        self.state = state
        self.account_id = settings.cloudflare_account_id
        self.token = settings.cloudflare_ai_token
        self.models = list(settings.cloudflare_models)
        # يُضبط عند رفض التوكن (401/403) فلا نعيد المحاولة حتى إعادة التشغيل
        self._vision_blocked = False
        # سبب آخر فشل لقراءة الصورة: daily_limit أو blocked أو failed
        self._last_error = ""
        # محرك OCR محلي (PaddleOCR) بلا حصة؛ يُجرَّب قبل نماذج الرؤية
        self.local_ocr = PaddleOCRReader(settings)

    @property
    def configured(self) -> bool:
        """هل الحساب والتوكن والموديلات مضبوطة؟"""
        return bool(self.account_id and self.token and self.models)

    @property
    def vision_blocked(self) -> bool:
        """هل أوقف Cloudflare قراءة الصور (توكن مرفوض أو حصة منتهية)؟"""
        return self._vision_blocked

    @property
    def ocr_ready(self) -> bool:
        """هل توجد وسيلة لقراءة صورة الآن (محلياً أو بنماذج الرؤية)؟"""
        if getattr(self.settings, "ocr_engine", "auto") != "vision" and self.local_ocr.available:
            return True
        return self.configured and not self._vision_blocked

    @property
    def last_error(self) -> str:
        """سبب آخر فشل لقراءة الصورة، ليعرف المجمّع أن الصورة تُؤجَّل."""
        return self._last_error

    def _block_vision(self, status: int, reason: str = "") -> None:
        """يوقف محاولات OCR بعد رفض التوكن أو انتهاء الحصة، بسطر سجل واحد."""
        if self._vision_blocked:
            return
        self._vision_blocked = True
        self._last_error = "blocked"
        if reason:
            logger.error("OCR متوقف: %s (رد %s).", reason, status)
            return
        logger.error(
            "OCR متوقف: Cloudflare رفض التوكن (رد %s). تحقق من "
            "CLOUDFLARE_AI_TOKEN وصلاحية Workers AI.",
            status,
        )

    async def complete(self, prompt: str, max_tokens: int = 1200) -> Optional[str]:
        """يستدعي موديلاً واحداً ناجحاً ويعيد نصه (أو ``None``)."""
        if not self.configured:
            return None
        est_neurons = max(120, len(prompt) // 4 + 250)
        if not await self.state.acan_use_cloudflare(est_neurons):
            return None
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        client = shared_http.get_client()
        for model in self.models:
            url = (
                "https://api.cloudflare.com/client/v4/accounts/"
                f"{self.account_id}/ai/run/{model}"
            )
            try:
                response = await client.post(
                    url,
                    headers=headers,
                    json={
                        "messages": [
                            {"role": "system", "content": EXECUTIVE_ANALYST_SYSTEM_PROMPT},
                            {"role": "user", "content": prompt},
                        ],
                        "max_tokens": max_tokens,
                    },
                )
                if response.status_code != 200:
                    logger.info("CF model %s رد %s", model, response.status_code)
                    continue
                text = extract_text((response.json() or {}).get("result") or {})
                if text:
                    await self.state.arecord_cloudflare_usage(est_neurons)
                    return text
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("CF model %s failed: %s", model, type(exc).__name__)
        return None

    async def synthesize(
        self,
        query: str,
        archive_bundle: str,
        ext: Optional[Dict[str, Any]],
        force_run: bool = False,
    ) -> Optional[str]:
        """ينسّق الرد اعتماداً على الأرشيف والبحث الخارجي فقط."""
        if not self.configured or not (self.settings.use_cf_format or force_run):
            return None
        return await self.complete(formatting_prompt(query, archive_bundle, ext), max_tokens=900)

    async def analyze(
        self,
        query: str,
        archive_bundle: str,
        ext: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """تحليل ثلاثي (سكرتير + إحصائي + محلل) عندما لا يتوفر Gemini."""
        if not self.configured:
            return None
        return await self.complete(
            analysis_prompt(query, archive_bundle, ext), max_tokens=1400
        )

    async def ocr_with_model(
        self, model: str, image_bytes: bytes, mime: str = "image/jpeg"
    ) -> str:
        """يستدعي نموذج رؤية واحداً ويعيد النص (أو نصاً فارغاً عند الفشل)."""
        if self._vision_blocked or not self.configured or not image_bytes or not model:
            return ""
        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_uri = f"data:{mime};base64,{b64}"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        url = (
            "https://api.cloudflare.com/client/v4/accounts/"
            f"{self.account_id}/ai/run/{model}"
        )
        try:
            response = await shared_http.get_client().post(
                url,
                headers=headers,
                json={
                    "task": "query",
                    "image": data_uri,
                    "question": "Extract all text from this image exactly as written, preserving line breaks.",
                    "reasoning": False,
                    "max_tokens": 2048,
                    # بلا stream يرجع الموديل ``result`` فارغاً؛ النص في أحداث SSE فقط
                    "stream": True,
                },
            )
            body = getattr(response, "text", "") or ""
            if response.status_code in (401, 403):
                self._block_vision(response.status_code)
                return ""
            if response.status_code == 429:
                # الحصة المجانية تُستهلك على مستوى الحساب لكل يوم، فلا فائدة من
                # تكرار الطلب لكل صورة؛ نتوقف حتى إعادة التشغيل أو تجديد الحصة.
                self._block_vision(
                    response.status_code,
                    "حصة Cloudflare اليومية انتهت، تعود قراءة الصور بعد تجديدها",
                )
                return ""
            if response.status_code != 200:
                logger.info(
                    "CF vision %s رد %s: %s", model, response.status_code, body[:200]
                )
                return ""
            # الوضع المتدفق يرجع SSE نصياً، و``response.json()`` يفشل عليه؛
            # لذلك نقرأ SSE أولاً ثم نحاول JSON كاحتياط فقط.
            text = parse_stream_answer(body)
            if not text:
                try:
                    payload = (response.json() or {}).get("result") or {}
                except ValueError:
                    payload = {}
                if isinstance(payload, dict):
                    text = str(
                        payload.get("answer") or payload.get("response") or ""
                    ).strip()
            return text
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("CF vision %s failed: %s", model, type(exc).__name__)
            return ""

    async def ocr_image(
        self, image_bytes: bytes, mime: str = "image/jpeg", key: str = ""
    ) -> Optional[str]:
        """يستخرج نصاً من صورة عبر نماذج الرؤية بالترتيب (مع تبديل عند الضعف).

        ``key`` مفتاح ثابت للصورة (قناة + معرّف رسالة، أو رابط): إن قُرئت
        سابقاً يُعاد نصها من الذاكرة بلا استهلاك حصة ولا طلب شبكة.
        """
        if key:
            try:
                cached = await self.state.aget_ocr_text(key)
            except Exception as exc:  # noqa: BLE001 - الذاكرة لا تمنع القراءة
                logger.warning("تعذر قراءة ذاكرة OCR: %s", type(exc).__name__)
                cached = None
            if cached:
                logger.info("OCR من الذاكرة: %s", key[:90])
                self._last_error = ""
                return cached
        if not image_bytes:
            self._last_error = self._last_error or "blocked"
            return None
        # 1) محرك محلي: لا شبكة ولا حصة ولا ذهاب للصورة إلى أي نموذج
        engine = str(getattr(self.settings, "ocr_engine", "auto") or "auto")
        if engine != "vision":
            local = await self.local_ocr.aread(image_bytes)
            if local:
                if key:
                    try:
                        await self.state.asave_ocr_text(key, local)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("تعذر حفظ نص OCR: %s", type(exc).__name__)
                self._last_error = ""
                return local
        if engine == "paddle":
            # طُلب المحلي وحده: لا ننفق حصة نماذج الرؤية
            self._last_error = "failed"
            return None
        # 2) نماذج الرؤية كاحتياط (نص الصورة فارغ أو المحرك غير متاح)
        if self._vision_blocked or not self.configured:
            self._last_error = self._last_error or "blocked"
            return None
        if not await self.state.acan_use_cloudflare(OCR_NEURONS):
            logger.info("تجاوز حد Cloudflare — تخطي OCR")
            self._last_error = "daily_limit"
            return None
        runner = OCRRunner(self.settings, self.state, self.ocr_with_model)
        result = await runner.run(image_bytes, mime)
        if result.ok:
            await self.state.arecord_cloudflare_usage(result.neurons)
            if key:
                try:
                    await self.state.asave_ocr_text(key, result.text)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("تعذر حفظ نص OCR: %s", type(exc).__name__)
            self._last_error = ""
            return result.text
        self._last_error = result.error or "failed"
        return None


__all__ = ["CloudflareAIClient", "extract_text", "parse_stream_answer"]
