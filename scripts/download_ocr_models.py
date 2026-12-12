#!/usr/bin/env python3
"""ينزّل نماذج PaddleOCR/PP-OCRv5 وقت البناء، فلا تُنزَّل عند كل إقلاع.

    python scripts/download_ocr_models.py

Render يمسح القرص عند كل نشر، فالتنزيل وقت البناء يوفّر دقائق الإقلاع
ويمنع فشل أول صورة بسبب الشبكة.
"""

from __future__ import annotations


def main() -> int:
    try:
        from rapidocr import OCRVersion, RapidOCR, ModelType
    except ImportError:
        print("rapidocr غير مثبت — تخطي تنزيل النماذج.")
        return 0
    # أول استدعاء ينزّل نماذج det/rec إلى مجلد الحزمة، فتبقى في الصورة
    engine = RapidOCR(
        params={
            "Rec.lang_type": "arabic",
            "Rec.model_type": ModelType.MOBILE,
            "Rec.ocr_version": OCRVersion.PPOCRV5,
            "Global.use_cls": False,
            "Global.log_level": "WARNING",
        }
    )
    print("نماذج OCR جاهزة:", engine is not None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
