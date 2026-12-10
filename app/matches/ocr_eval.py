"""أدوات تقييم OCR: قراءة المرجع، تقطيع النص إلى حقول، وتجميع النتائج.

المرجع ملف JSONL بجانب الصور:

    {"image": "ticket-01.jpg", "expected": {"date": "2026-12-06",
      "home": "Osasuna", "away": "Elche", "pick": "U3.5", "odds": "1.59"}}

النص المستخرج من الصورة يمرّ عبر نفس محلل التذاكر (``parse_ticket``)، ثم
تُقارن الحقول بنفس قواعد ``app.matches.accuracy``. لا أرقام مفترضة هنا.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.matches.accuracy import FIELDS, score
from app.matches.parse import parse_ticket

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif")


@dataclass
class OCRCase:
    """صورة واحدة مع حقولها الصحيحة."""

    image: Path
    expected: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ModelScore:
    """نتيجة نموذج واحد على كل الصور."""

    model: str
    cases: int = 0
    ok: int = 0
    total: int = 0
    elapsed_ms: int = 0
    neurons: int = 0
    empty: int = 0
    errors: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def accuracy(self) -> float:
        return (self.ok / self.total) if self.total else 0.0

    @property
    def avg_ms(self) -> int:
        return int(self.elapsed_ms / self.cases) if self.cases else 0


def load_reference(path: Path) -> List[OCRCase]:
    """يقرأ ملف المرجع JSONL ويتحقق من وجود الصور."""
    cases: List[OCRCase] = []
    base = path.parent
    with path.open("r", encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                item = json.loads(line)
            except ValueError as exc:
                raise SystemExit(f"سطر {number}: JSON غير صالح ({exc})")
            name = str(item.get("image") or "").strip()
            if not name:
                raise SystemExit(f"سطر {number}: حقل image مطلوب")
            image = (base / name).resolve()
            if not image.exists():
                raise SystemExit(f"سطر {number}: الصورة غير موجودة: {image}")
            cases.append(OCRCase(image=image, expected=item.get("expected") or {}))
    return cases


def discover_images(folder: Path) -> List[Path]:
    """كل الصور في مجلد (بلا مرجع) — للاستخدام اليدوي فقط."""
    if not folder.exists():
        return []
    return sorted(
        path for path in folder.iterdir() if path.suffix.lower() in IMAGE_SUFFIXES
    )


def score_text(text: str, expected: Dict[str, Any], case_id: str = "") -> Tuple[int, int, List[Dict[str, Any]]]:
    """يحوّل نص OCR إلى تذكرة ثم يقارن الحقول."""
    tickets = parse_ticket("", text or "", "ocr-eval", case_id)
    actual = tickets[0].as_row() if tickets else {name: "" for name in FIELDS}
    return score(expected, actual, case_id)


def add_case_result(
    result: ModelScore, text: str, expected: Dict[str, Any], case_id: str, elapsed_ms: int
) -> None:
    """يضيف نتيجة صورة واحدة إلى مجموع النموذج."""
    result.cases += 1
    result.elapsed_ms += max(0, elapsed_ms)
    if not (text or "").strip():
        result.empty += 1
    ok, total, errors = score_text(text, expected, case_id)
    result.ok += ok
    result.total += total
    result.errors.extend(errors)


def percent(ok: int, total: int) -> str:
    """نسبة مئوية منسّقة أو ``n/a``."""
    return f"{(ok / total * 100):5.1f}%" if total else "  n/a"


def report(results: List[ModelScore], title: str) -> str:
    """تقرير نصي بالعربية: دقة كل نموذج والزمن والتكلفة."""
    lines = [
        f"تقييم OCR — {title}",
        "",
        "النموذج                                  صور  دقة الحقول   متوسط الزمن  neurons  صور فارغة",
    ]
    for item in results:
        lines.append(
            f"{item.model[:38]:<38} {item.cases:>4}  {percent(item.ok, item.total):>10}  "
            f"{item.avg_ms:>10}ms  {item.neurons:>7}  {item.empty:>9}"
        )
    lines.append("")
    lines.append("الدقة = الحقول الصحيحة ÷ الحقول المطلوبة في المرجع (كل الصور).")
    lines.append("neurons تقدير ثابت 800 لكل صورة ناجحة، وليس فاتورة Cloudflare الفعلية.")
    return "\n".join(lines)


def as_dict(results: List[ModelScore]) -> List[Dict[str, Any]]:
    """النتيجة كبيانات JSON."""
    return [
        {
            "model": item.model,
            "cases": item.cases,
            "fields_ok": item.ok,
            "fields_total": item.total,
            "accuracy": round(item.accuracy, 4),
            "avg_ms": item.avg_ms,
            "neurons": item.neurons,
            "empty": item.empty,
            "errors": item.errors,
        }
        for item in results
    ]


__all__ = [
    "IMAGE_SUFFIXES",
    "ModelScore",
    "OCRCase",
    "add_case_result",
    "as_dict",
    "discover_images",
    "load_reference",
    "percent",
    "report",
    "score_text",
]
