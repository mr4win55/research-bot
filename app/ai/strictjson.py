"""JSON صارم لردود الموديل: استخراج + تحقق + إعادة محاولة محدودة.

الموديلات الحرة ترجع أحياناً نصاً حول JSON أو JSON مقطوعاً أو حقولاً زائدة.
هنا:
- نستخرج أول مصفوفة/كائن JSON من النص (مع أو بدون ```).
- نتحقق من كل عنصر: ``id`` صحيح، والحقول من قائمة مسموحة فقط، والقيم نصية.
- نعيد المحاولة بعدد محدود، ثم نرفض بلا استثناء (المسار بلا AI يكمل).
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)
_ARRAY = re.compile(r"\[.*\]", re.S)
_OBJECT = re.compile(r"\{.*\}", re.S)

# الحقول التي يُسمح للموديل بإرجاعها في الإثراء
ALLOWED_FIELDS = (
    "id",
    "date",
    "time",
    "league",
    "country",
    "home",
    "away",
    "pick",
    "market",
)

RETRY_SUFFIX = "\n\nأعد الإجابة الآن: مصفوفة JSON صالحة فقط، بلا أي نص حولها."


def extract_json(text: str) -> Any:
    """يستخرج أول JSON صالح من نص الموديل، أو ``None``."""
    raw = (text or "").strip()
    if not raw:
        return None
    fenced = _FENCE.search(raw)
    candidates: List[str] = []
    if fenced:
        candidates.append(fenced.group(1).strip())
    candidates.append(raw)
    for pattern in (_ARRAY, _OBJECT):
        match = pattern.search(raw)
        if match:
            candidates.append(match.group(0))
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except ValueError:
            continue
    return None


def validate_fixes(
    data: Any, allowed_ids: Optional[Iterable[int]] = None
) -> List[Dict[str, Any]]:
    """يتحقق من مصفوفة تصحيحات ويعيد العناصر الصالحة فقط.

    يرفض: ما ليس قائمة، وما ليس كائناً، وما بلا ``id`` رقمي، والحقول غير
    المسموحة، والقيم غير النصية. ``allowed_ids`` يقيّد المعرّفات المسموحة.
    """
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    ids = {int(item) for item in allowed_ids} if allowed_ids is not None else None
    out: List[Dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            item_id = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        if ids is not None and item_id not in ids:
            continue
        clean: Dict[str, Any] = {"id": item_id}
        for name in ALLOWED_FIELDS:
            if name == "id" or name not in item:
                continue
            value = item[name]
            if value is None:
                continue
            if not isinstance(value, (str, int, float)):
                continue
            text = str(value).strip()
            if text:
                clean[name] = text
        if len(clean) > 1:
            out.append(clean)
    return out


async def request_json(
    call: Callable[[str], Awaitable[Optional[str]]],
    prompt: str,
    retries: int = 1,
    allowed_ids: Optional[Sequence[int]] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    """يطلب JSON من الموديل، يتحقق منه، ويعيد المحاولة عند التلف.

    يعيد ``(العناصر الصالحة، رسالة الخطأ)``. لا يرفع استثناء أبداً.
    """
    last_error = "empty"
    for attempt in range(max(0, retries) + 1):
        text = prompt if attempt == 0 else prompt + RETRY_SUFFIX
        try:
            answer = await call(text)
        except Exception as exc:  # noqa: BLE001 - فشل الموديل لا يُسقط الإثراء
            last_error = type(exc).__name__
            logger.warning("طلب JSON فشل: %s", type(exc).__name__)
            continue
        if not answer:
            last_error = "empty"
            continue
        data = extract_json(answer)
        if data is None:
            last_error = "invalid_json"
            logger.info("رد الموديل ليس JSON صالحاً (محاولة %d)", attempt + 1)
            continue
        items = validate_fixes(data, allowed_ids)
        if items:
            return items, ""
        last_error = "invalid_schema"
        logger.info("JSON صالح لكن المخطط مرفوض (محاولة %d)", attempt + 1)
    return [], last_error


__all__ = [
    "ALLOWED_FIELDS",
    "RETRY_SUFFIX",
    "extract_json",
    "request_json",
    "validate_fixes",
]
