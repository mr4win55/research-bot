"""تشغيل OCR عبر عدة نماذج بترتيب، مع تبديل تلقائي عند الضعف.

الترتيب من ``CLOUDFLARE_VISION_MODELS`` (أو النموذج الأساسي وحده). لكل
محاولة نسجّل نجاحها/فشلها في ``bot_state.db``. إن تجاوز فشل نموذج النسبة
المحددة بعد 4 محاولات على الأقل، يُنقل إلى آخر الترتيب لبقية اليوم، ويُكتب
سطر سجل واضح. الحد اليومي لعدد الصور من ``OCR_DAILY_LIMIT``.

لا يلمس هذا الملف الشبكة: يستدعي ``caller`` الذي يوفره عميل Cloudflare،
فيبقى قابلاً للاختبار بلا إنترنت.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, List, Optional

from app.config import Settings
from app.storage.state import StateManager

logger = logging.getLogger(__name__)

# تقدير استهلاك صورة واحدة. القياس الفعلي من Cloudflare نحو 40 neuron،
# والتقدير القديم (800) كان يوقف OCR بعد 12 صورة من حصة الـ10,000.
OCR_NEURONS = 50
# أقل عدد محاولات قبل الحكم على نموذج بالضعف
MIN_ATTEMPTS = 4

Caller = Callable[[str, bytes, str], Awaitable[str]]


@dataclass
class OCRResult:
    """نتيجة محاولة OCR واحدة."""

    text: str = ""
    model: str = ""
    neurons: int = 0
    elapsed_ms: int = 0
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.text)


class OCRRunner:
    """يجرّب نماذج الرؤية بالترتيب حتى ينجح واحد."""

    def __init__(self, settings: Settings, state: StateManager, caller: Caller) -> None:
        self.settings = settings
        self.state = state
        self._caller = caller

    def models(self) -> List[str]:
        """قائمة النماذج المطلوبة بترتيبها الأصلي."""
        return list(self.settings.vision_models)

    async def order(self) -> List[str]:
        """الترتيب الفعلي بعد إنزال النماذج الضعيفة إلى الآخر."""
        models = self.models()
        try:
            stats = await self.state.aocr_stats()
        except Exception as exc:  # noqa: BLE001 - الإحصاء لا يمنع OCR
            logger.warning("تعذر قراءة إحصاءات OCR: %s", type(exc).__name__)
            return models
        threshold = self.settings.ocr_failure_threshold
        weak: List[str] = []
        for model in models:
            item = stats.get(model) or {}
            attempts = int(item.get("attempts") or 0)
            failures = int(item.get("failures") or 0)
            if attempts >= MIN_ATTEMPTS and failures / attempts >= threshold:
                weak.append(model)
        if weak:
            logger.warning(
                "OCR: إنزال نماذج ضعيفة إلى آخر الترتيب اليوم: %s", ", ".join(weak)
            )
        return [model for model in models if model not in weak] + weak

    async def run(self, image_bytes: bytes, mime: str = "image/jpeg") -> OCRResult:
        """يشغّل النماذج بالترتيب ويعيد أول نص ناجح."""
        if not image_bytes:
            return OCRResult(error="empty_image")
        limit = self.settings.ocr_daily_limit
        try:
            allowed = await self.state.acan_use_ocr(limit)
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر فحص حد OCR: %s", type(exc).__name__)
            allowed = True
        if not allowed:
            logger.info("تجاوز حد OCR اليومي (%d) — تخطي الصورة", limit)
            return OCRResult(error="daily_limit")

        for model in await self.order():
            started = time.perf_counter()
            text = ""
            try:
                text = (await self._caller(model, image_bytes, mime) or "").strip()
            except Exception as exc:  # noqa: BLE001 - نموذج فاشل لا يوقف الباقي
                logger.warning("OCR model %s فشل: %s", model, type(exc).__name__)
            elapsed = int((time.perf_counter() - started) * 1000)
            ok = bool(text)
            try:
                await self.state.arecord_ocr_attempt(model, ok, OCR_NEURONS if ok else 0)
            except Exception as exc:  # noqa: BLE001
                logger.debug("تعذر تسجيل محاولة OCR: %s", type(exc).__name__)
            if ok:
                logger.info("OCR نجح: %s في %dms", model, elapsed)
                return OCRResult(
                    text=text, model=model, neurons=OCR_NEURONS, elapsed_ms=elapsed
                )
            logger.info("OCR: لا نص من %s (%dms)", model, elapsed)
        return OCRResult(error="all_failed")


__all__ = ["MIN_ATTEMPTS", "OCR_NEURONS", "OCRResult", "OCRRunner"]
