#!/usr/bin/env python3
"""قياس دقة استخراج التذاكر مقابل رسائل حقيقية.

الملف المدخل JSONL: سطر JSON واحد لكل رسالة. الصيغة:

    {
      "id": "msg-001",
      "channel": "قناة أ",
      "posted": "2026-12-06 12:00",
      "raw": "وصف المنشور",
      "image": "نص الصورة (OCR)",
      "expected": {
        "date": "2026-12-06", "time": "13:00", "league": "La Liga",
        "home": "Osasuna", "away": "Elche", "pick": "U3.5", "odds": "1.59"
      }
    }

كل الحقول في ``expected`` اختيارية: الحقل الغائب لا يُحسب في الدقة.
``expected`` الفارغ ``{}`` يعني رسالة إعلانية بلا توقع: أي تذكرة تُستخرج منها
تُحسب خطأً إيجابياً (false positive).

أرقام التقرير:

* دقة كل حقل على حدة (الحقل الغائب من المرجع لا يُحسب).
* الدقة الكلية على مستوى الحقول.
* الدقة الكلية لكل رسالة: الرسالة صحيحة فقط إذا صحّت كل حقولها المتوقعة.
* عدد الرسائل التي استخرج النظام منها توقعاً وهي إعلان بلا توقع.

الاستخدام:

    python scripts/eval_extraction.py                       # العينة داخل المستودع
    python scripts/eval_extraction.py --path data/real/messages.jsonl
    python scripts/eval_extraction.py --path data/real/messages.jsonl --show-errors --json

الناتج أرقام حقيقية فقط. لا توجد دقة مفترضة ولا تقديرات.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.matches.accuracy import FIELDS, same_field as _same  # noqa: E402
from app.matches.parse import parse_ticket  # noqa: E402

DEFAULT_PATH = ROOT / "tests" / "fixtures" / "messages.jsonl"

LABELS = {
    "date": "التاريخ", "time": "الوقت", "league": "الدوري",
    "home": "الفريق 1", "away": "الفريق 2", "pick": "التوقع", "odds": "الأودد",
}


def load_cases(path: Path) -> List[Dict[str, Any]]:
    """يقرأ ملف JSONL ويتحقق من صحة كل سطر."""
    cases: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                item = json.loads(line)
            except ValueError as exc:
                raise SystemExit(f"سطر {number}: JSON غير صالح ({exc})")
            if not isinstance(item, dict) or "expected" not in item:
                raise SystemExit(f"سطر {number}: يحتاج كائن expected")
            cases.append(item)
    return cases


def evaluate(cases: List[Dict[str, Any]]) -> Dict[str, Any]:
    """يحسب دقة كل حقل، ودقة كل رسالة، والأخطاء الإيجابية. يعيد تفاصيل الأخطاء."""
    per_field: Dict[str, Dict[str, int]] = {name: {"ok": 0, "total": 0} for name in FIELDS}
    errors: List[Dict[str, Any]] = []
    false_positives: List[str] = []
    generated = 0
    message_ok = 0
    message_total = 0
    for case in cases:
        expected = case.get("expected") or {}
        case_id = str(case.get("id") or case.get("msg_key") or "")
        tickets = parse_ticket(
            str(case.get("raw") or ""),
            str(case.get("image") or ""),
            str(case.get("channel") or ""),
            case_id,
            str(case.get("posted") or ""),
        )
        actual: Dict[str, Any] = {}
        if tickets:
            generated += 1
            actual = tickets[0].as_row()
        if not expected:
            # إعلان بلا توقع: أي تذكرة هنا خطأ إيجابي
            if tickets:
                false_positives.append(case_id)
            continue
        message_total += 1
        message_ok_all = True
        for field in FIELDS:
            if field not in expected or expected[field] in ("", None):
                continue
            per_field[field]["total"] += 1
            if _same(field, expected[field], actual.get(field, "")):
                per_field[field]["ok"] += 1
            else:
                message_ok_all = False
                errors.append(
                    {
                        "id": case_id,
                        "field": field,
                        "expected": expected[field],
                        "actual": actual.get(field, ""),
                    }
                )
        if message_ok_all and tickets:
            message_ok += 1
        elif not tickets:
            errors.append({"id": case_id, "field": "ticket", "expected": "تذكرة", "actual": "لا شيء"})
    total_ok = sum(item["ok"] for item in per_field.values())
    total_all = sum(item["total"] for item in per_field.values())
    return {
        "cases": len(cases),
        "with_expected": message_total,
        "without_expected": len(cases) - message_total,
        "parsed": generated,
        "fields": per_field,
        "overall": {
            "ok": total_ok,
            "total": total_all,
            "accuracy": (total_ok / total_all) if total_all else 0.0,
        },
        "messages": {
            "ok": message_ok,
            "total": message_total,
            "accuracy": (message_ok / message_total) if message_total else 0.0,
        },
        "false_positives": {
            "count": len(false_positives),
            "ids": false_positives,
        },
        "errors": errors,
    }


def _percent(ok: int, total: int) -> str:
    return f"{(ok / total * 100):5.1f}%" if total else "  n/a"


def report(result: Dict[str, Any], title: str) -> str:
    """تقرير نصي قصير بالعربية."""
    overall = result["overall"]
    messages = result["messages"]
    lines = [
        f"تقييم الاستخراج — {title}",
        f"الرسائل: {result['cases']} | فيها توقع: {result['with_expected']} | "
        f"إعلان بلا توقع: {result['without_expected']} | أُنتجت تذكرة: {result['parsed']}",
        "",
        "الحقل      صحيح/المجموع    الدقة",
    ]
    for field in FIELDS:
        item = result["fields"][field]
        lines.append(
            f"{LABELS[field]:<10} {item['ok']:>3}/{item['total']:<8} {_percent(item['ok'], item['total'])}"
        )
    lines.append("")
    lines.append(
        f"دقة الحقول كلها: {overall['ok']}/{overall['total']} — {_percent(overall['ok'], overall['total'])}"
    )
    lines.append(
        f"دقة الرسائل كاملة: {messages['ok']}/{messages['total']} — "
        f"{_percent(messages['ok'], messages['total'])}"
    )
    lines.append(
        f"أخطاء إيجابية (توقع من إعلان بلا توقع): {result['false_positives']['count']}"
    )
    lines.append("")
    lines.append("هذه أرقام قياس فعلية لهذه المجموعة فقط، ليست تقديراً لدقة البوت على قنوات بن.")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    """نقطة التشغيل: يقرأ الملف ويطبع التقرير."""
    parser = argparse.ArgumentParser(description="قياس دقة استخراج التذاكر من رسائل JSONL.")
    parser.add_argument("--path", default=str(DEFAULT_PATH), help="ملف JSONL (افتراضي: عينة المستودع)")
    parser.add_argument("--json", action="store_true", help="اطبع النتيجة JSON")
    parser.add_argument("--show-errors", action="store_true", help="اطبع كل خطأ حقل بحقل")
    args = parser.parse_args(argv)

    path = Path(args.path)
    if not path.exists():
        print(f"الملف غير موجود: {path}", file=sys.stderr)
        return 2
    cases = load_cases(path)
    if not cases:
        print(f"لا توجد رسائل في {path}", file=sys.stderr)
        return 2
    result = evaluate(cases)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(report(result, path.name))
    if args.show_errors and result["errors"]:
        print("\nالأخطاء:")
        for item in result["errors"]:
            print(
                f"  {item['id']} | {item['field']}: متوقع «{item['expected']}» "
                f"وجد «{item['actual']}»"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
