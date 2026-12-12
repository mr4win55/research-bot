#!/usr/bin/env python3
"""تقييم نماذج OCR على صور محلية ومقارنتها بالحقول الصحيحة.

    python scripts/eval_ocr.py
    python scripts/eval_ocr.py --images data/ocr --ref data/ocr/reference.jsonl
    python scripts/eval_ocr.py --models @cf/moondream/moondream3.1-9B-A2B,@cf/other/model

المرجع JSONL بجانب الصور:

    {"image": "ticket-01.jpg", "expected": {"date": "2026-12-06",
      "home": "Osasuna", "away": "Elche", "pick": "U3.5", "odds": "1.59"}}

يحتاج `CLOUDFLARE_ACCOUNT_ID` و`CLOUDFLARE_AI_TOKEN`. بلا مفاتيح يطبع
رسالة واضحة ويخرج بالرمز 2 — لا أرقام وهمية.

التقييم يستخدم قاعدة حالة مؤقتة، فلا يستهلك حصة البوت اليومية المسجّلة.
لكنه يستهلك neurons حقيقية من حساب Cloudflare.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.ai.cloudflare import CloudflareAIClient  # noqa: E402
from app.ai.ocr import OCR_NEURONS  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.matches.ocr_eval import (  # noqa: E402
    ModelScore,
    add_case_result,
    as_dict,
    load_reference,
    report,
)
from app.storage.state import StateManager  # noqa: E402

DEFAULT_DIR = ROOT / "tests" / "fixtures" / "ocr"


def _mime(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".png":
        return "image/png"
    if suffix == ".webp":
        return "image/webp"
    if suffix == ".gif":
        return "image/gif"
    return "image/jpeg"


async def evaluate(models: List[str], images_dir: Path, ref: Path, limit: int) -> List[ModelScore]:
    """يشغّل كل نموذج على كل صورة ويعيد النتائج."""
    cases = load_reference(ref)
    if limit > 0:
        cases = cases[:limit]
    settings = load_settings()
    with tempfile.TemporaryDirectory() as work:
        local = settings.replace(state_db_path=str(Path(work) / "eval_state.db"))
        state = StateManager(local)
        client = CloudflareAIClient(local, state)
        results: List[ModelScore] = []
        try:
            for model in models:
                result = ModelScore(model=model)
                for case in cases:
                    data = case.image.read_bytes()
                    started = time.perf_counter()
                    text = await client.ocr_with_model(model, data, _mime(case.image))
                    elapsed = int((time.perf_counter() - started) * 1000)
                    add_case_result(result, text, case.expected, case.image.name, elapsed)
                    if text:
                        result.neurons += OCR_NEURONS
                results.append(result)
        finally:
            state.close()
    return results


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="تقييم نماذج OCR على صور محلية.")
    parser.add_argument("--images", default=str(DEFAULT_DIR), help="مجلد الصور")
    parser.add_argument("--ref", default="", help="ملف المرجع JSONL (افتراضي: <images>/reference.jsonl)")
    parser.add_argument("--models", default="", help="نماذج مفصولة بفواصل (افتراضي: ترتيب الإعدادات)")
    parser.add_argument("--limit", type=int, default=0, help="أقصى عدد صور (0 = الكل)")
    parser.add_argument("--json", action="store_true", help="اطبع النتيجة JSON")
    parser.add_argument("--save", default="", help="احفظ النتيجة JSON في هذا المسار")
    args = parser.parse_args(argv)

    images_dir = Path(args.images)
    ref = Path(args.ref) if args.ref else images_dir / "reference.jsonl"
    if not ref.exists():
        print(f"ملف المرجع غير موجود: {ref}", file=sys.stderr)
        print("أضف صوراً وملف reference.jsonl بنفس الصيغة في README.", file=sys.stderr)
        return 2

    settings = load_settings()
    if not (settings.cloudflare_account_id and settings.cloudflare_ai_token):
        print(
            "CLOUDFLARE_ACCOUNT_ID و CLOUDFLARE_AI_TOKEN غير مضبوطين — لا يمكن تقييم OCR.",
            file=sys.stderr,
        )
        return 2

    models = [item.strip() for item in args.models.split(",") if item.strip()]
    if not models:
        models = list(settings.vision_models)
    if not models:
        print("لا توجد نماذج رؤية مضبوطة.", file=sys.stderr)
        return 2

    results = asyncio.run(evaluate(models, images_dir, ref, args.limit))
    if args.save:
        Path(args.save).write_text(
            json.dumps(as_dict(results), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"حُفظت النتيجة في {args.save}")
    if results and all(item.cases and item.empty == item.cases for item in results):
        print(
            "كل الصور رجعت فارغة: الحصة منتهية أو التوكن مرفوض. لا أرقام دقة.",
            file=sys.stderr,
        )
        return 3
    if args.json:
        print(json.dumps(as_dict(results), ensure_ascii=False, indent=2))
    else:
        print(report(results, ref.name))
        if any(item.errors for item in results):
            print("\nأول 10 أخطاء لكل نموذج:")
            for item in results:
                for error in item.errors[:10]:
                    print(
                        f"  {item.model[:28]} | {error['id']} | {error['field']}: "
                        f"متوقع «{error['expected']}» وجد «{error['actual']}»"
                    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
