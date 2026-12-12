"""قراءة نص الصور محلياً بمحرك PaddleOCR (PP-OCRv5) عبر onnxruntime.

هذا المحرك لا يحتاج شبكة ولا حصة يومية: النماذج تعمل داخل العملية. لذلك
هو الخيار الأول لصور القنوات (لقطات شاشة ومنشورات مصورة)، ولا يُرسل
نموذج الرؤية إلا إذا رجع النص فارغاً.

الاستدلال متزامن وثقيل، فنُشغّله في خيط منفصل (``asyncio.to_thread``) حتى
لا يتجمد البوت. وقبل التحميل نفحص حرّ الذاكرة في الحاوية: النماذج تحتاج
نحو 470MB، وسيرفر بلا ذاكرة كافية يعيد التشغيل عند التحميل.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
from typing import Any, List, Optional

from app.config import Settings

logger = logging.getLogger(__name__)

# أقل ذاكرة حرة (MB) قبل تحميل المحرك. القياس الفعلي: نحو 470MB في الذروة.
MIN_HEADROOM_MB = 450


def memory_headroom_mb() -> Optional[int]:
    """الذاكرة المتاحة داخل الحاوية (cgroup)، أو ``None`` إن لم تُقرأ."""
    paths = (
        ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
        (
            "/sys/fs/cgroup/memory/memory.limit_in_bytes",
            "/sys/fs/cgroup/memory/memory.usage_in_bytes",
        ),
    )
    for limit_path, used_path in paths:
        try:
            limit = int(open(limit_path, encoding="ascii").read().strip())
            used = int(open(used_path, encoding="ascii").read().strip())
        except (OSError, ValueError):
            continue
        # حد ضخم يعني «بلا حد» (cgroup v1 بلا قيد)
        if limit <= 0 or limit > (1 << 50):
            return None
        return max(0, (limit - used) // (1024 * 1024))
    return None


def _lines(result: Any) -> List[str]:
    """أسطر النص من نتيجة rapidocr بترتيبها مع درجات الثقة."""
    texts = list(getattr(result, "txts", None) or [])
    scores = list(getattr(result, "scores", None) or [])
    lines: List[str] = []
    for index, text in enumerate(texts):
        clean = str(text or "").strip()
        if not clean:
            continue
        try:
            score = float(scores[index])
        except (IndexError, TypeError, ValueError):
            score = 1.0
        if score and score < 0.3:
            continue
        lines.append(clean)
    return lines


class PaddleOCRReader:
    """غلاف صغير حول ``RapidOCR`` بنماذج PP-OCRv5 للعربية واللاتينية."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._engine: Any = None
        self._lock = asyncio.Lock()
        self._warned_memory = False
        self._failed = False

    @property
    def installed(self) -> bool:
        """هل مكتبة المحرك مثبّتة؟"""
        try:
            return importlib.util.find_spec("rapidocr") is not None
        except (ImportError, ValueError):
            return False

    @property
    def available(self) -> bool:
        """هل يمكن القراءة الآن؟ (مثبتة، ولم تفشل، والذاكرة تكفي)"""
        if self._failed or not self.installed:
            return False
        headroom = memory_headroom_mb()
        need = int(getattr(self.settings, "ocr_memory_min_mb", MIN_HEADROOM_MB) or 0)
        if headroom is not None and headroom < need:
            if not self._warned_memory:
                logger.warning(
                    "OCR محلي متوقف: الذاكرة الحرة %dMB أقل من %dMB. "
                    "ارفع خطة السيرفر أو اجعل OCR_ENGINE=vision.",
                    headroom,
                    need,
                )
                self._warned_memory = True
            return False
        return True

    def _build(self) -> Any:
        """ينشئ المحرك مرة واحدة (تحميل النماذج يتم الآن)."""
        from rapidocr import OCRVersion, RapidOCR, ModelType

        lang = str(getattr(self.settings, "ocr_paddle_lang", "arabic") or "arabic")
        threads = int(getattr(self.settings, "ocr_paddle_threads", 1) or 1)
        engine = RapidOCR(
            params={
                "Rec.lang_type": lang,
                "Rec.model_type": ModelType.MOBILE,
                "Rec.ocr_version": OCRVersion.PPOCRV5,
                "Global.use_cls": False,
                "Global.log_level": "WARNING",
                "EngineConfig.onnxruntime.intra_op_num_threads": threads,
            }
        )
        logger.info("OCR محلي جاهز: PP-OCRv5 (%s), %d خيط", lang, threads)
        return engine

    def read(self, image_bytes: bytes) -> str:
        """يقرأ النص من بايتات صورة (متزامن). يعيد نصاً فارغاً عند الفشل."""
        if not image_bytes:
            return ""
        try:
            import cv2
            import numpy as np
        except ImportError:
            logger.warning("OCR محلي غير متاح: cv2/numpy غير مثبتين")
            self._failed = True
            return ""
        buffer = np.frombuffer(image_bytes, dtype=np.uint8)
        image = cv2.imdecode(buffer, cv2.IMREAD_COLOR)
        if image is None:
            logger.info("OCR محلي: تعذر فك الصورة")
            return ""
        if self._engine is None:
            self._engine = self._build()
        result = self._engine(image)
        return "\n".join(_lines(result))

    async def aread(self, image_bytes: bytes) -> str:
        """نسخة غير متزامنة: تعمل في خيط منفصل وبمحاولة واحدة كل مرة."""
        if not self.available:
            return ""
        async with self._lock:
            try:
                return await asyncio.to_thread(self.read, image_bytes)
            except Exception as exc:  # noqa: BLE001 - المحرك لا يُسقط البوت
                logger.warning("OCR محلي فشل: %s: %s", type(exc).__name__, str(exc)[:150])
                self._failed = True
                return ""


__all__ = ["MIN_HEADROOM_MB", "PaddleOCRReader", "memory_headroom_mb"]
