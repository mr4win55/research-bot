"""إكمال حقول التذاكر الناقصة بالبحث والذكاء الاصطناعي.

القاعدة: لا نخمّن. نرسل للسجل الناقص فقط، مع نتائج بحث حقيقية من الويب،
ونطلب JSON صارماً. أي حقل بلا دليل يبقى فارغاً.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Dict, List, Optional, Sequence

from app.ai.cloudflare import CloudflareAIClient
from app.ai.gemini import GeminiClient
from app.ai.strictjson import extract_json, request_json, validate_fixes
from app.config import Settings
from app.matches.store import MatchStore
from app.matches.teams import (
    _COUNTRIES,
    _LEAGUES,
    canonical_country,
    canonical_league,
    canonical_team,
)

logger = logging.getLogger(__name__)

BATCH = 6
_MAX_SEARCHES = 8
_JSON_ARRAY = re.compile(r"\[.*\]", re.S)


_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _date_variants(value: str) -> List[str]:
    """صيغ التاريخ التي قد تظهر في نص البحث."""
    parts = (value or "").split("-")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return []
    year, month, day = parts
    day_i, month_i = int(day), int(month)
    month_name = next(
        (name for name, number in _MONTHS.items() if number == month_i), ""
    )
    out = [
        f"{year}-{month}-{day}",
        f"{day}/{month}/{year}",
        f"{day}-{month}-{year}",
        f"{day}.{month}.{year}",
        f"{str(day_i)}/{month_i}/{year}",
        f"{str(day_i)} {month_i} {year}",
    ]
    if month_name:
        out.append(f"{day} {month_name}")
        out.append(f"{str(day_i)} {month_name}")
        out.append(f"{month_name} {day}")
        out.append(f"{month_name} {str(day_i)}")
    return out


def _date_in_evidence(value: str, evidence: str) -> bool:
    """هل التاريخ موجود فعلاً في دليل البحث بأي صيغة معقولة؟"""
    if not value or not evidence:
        return False
    low = evidence.lower()
    return any(variant and variant in low for variant in _date_variants(value))

_SYSTEM_RULES = """أنت مدقق بيانات مباريات. تعيد JSON فقط بلا أي شرح.
قواعد صارمة:
- أكمل فقط الحقول الفارغة أو الناقصة في كل سجل.
- أسماء الفرق بالإنجليزية الرسمية وبصيغة مرتبة.
- التاريخ YYYY-MM-DD والوقت HH:MM بتوقيت المغرب إن وُجد دليل.
- التوقع بصيغة موحّدة: 1 أو X أو 2 أو 1X أو X2 أو 12 أو O2.5 أو U2.5 أو AH1 -1 أو BTTS.
- اعتمد على الأدلة المرفقة فقط. لا دليل = أعد الحقل فارغاً.
- أعد مصفوفة بنفس ترتيب السجلات وبنفس id."""


def _prompt(rows: Sequence[Dict[str, Any]], evidence: Dict[int, str]) -> str:
    """يبني طلب الإكمال مع الأدلة."""
    payload = []
    for row in rows:
        payload.append(
            {
                "id": row["id"],
                "date": row.get("date", ""),
                "time": row.get("time", ""),
                "league": row.get("league", ""),
                "home": row.get("home", ""),
                "away": row.get("away", ""),
                "pick": row.get("pick", ""),
                "odds": row.get("odds", ""),
                "raw": (row.get("raw") or "")[:300],
                "evidence": evidence.get(row["id"], "")[:900],
            }
        )
    return (
        "السجلات:\n"
        + json.dumps(payload, ensure_ascii=False)
        + "\n\nأعد مصفوفة JSON فقط. لكل سجل: "
        '{"id":..,"date":"..","time":"..","league":"..","country":"..",'
        '"home":"..","away":"..","pick":"..","market":".."}'
    )


def _parse_array(text: str) -> List[Dict[str, Any]]:
    """يقرأ مصفوفة JSON من رد الموديل."""
    match = _JSON_ARRAY.search(text or "")
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return []
    return [item for item in data if isinstance(item, dict)]


class Enricher:
    """يكمل التذاكر الناقصة دفعات صغيرة."""

    def __init__(
        self,
        settings: Settings,
        store: MatchStore,
        cloudflare: CloudflareAIClient,
        gemini: Optional[GeminiClient] = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.cloudflare = cloudflare
        self.gemini = gemini

    def _cache_key(self, prompt: str) -> str:
        """مفتاح ثابت sha256 للنص + ترتيب النماذج."""
        models = ",".join(getattr(self.cloudflare, "models", []) or [])
        return "enrich:" + hashlib.sha256(f"{models}\n{prompt}".encode("utf-8")).hexdigest()

    async def _ask(self, prompt: str) -> Optional[str]:
        """يسأل Cloudflare أولاً، ثم Gemini، ثم يعيد ``None`` (مسار بلا AI)."""
        text = await self.cloudflare.complete(prompt, max_tokens=900)
        if text:
            return text
        if self.gemini is not None and getattr(self.gemini, "configured", False):
            logger.info("إثراء: تحويل إلى Gemini بعد فشل Cloudflare")
            try:
                return await self.gemini.complete(prompt)
            except Exception as exc:  # noqa: BLE001 - البديل لا يُسقط الإثراء
                logger.warning("فشل بديل Gemini في الإثراء: %s", type(exc).__name__)
        return None

    async def _evidence(self, rows: Sequence[Dict[str, Any]]) -> Dict[int, str]:
        """بحث ويب مجاني لكل سجل في الدفعة، لا أول أربعة فقط."""
        out: Dict[int, str] = {}
        if not self.gemini:
            return out
        searches = 0
        for row in rows:
            if searches >= _MAX_SEARCHES:
                break
            home = row.get("home") or ""
            away = row.get("away") or ""
            if not (home or away):
                continue
            queries = [
                " ".join(part for part in (home, "vs", away, row.get("date", "")) if part),
                " ".join(part for part in (home, away, "match", "result") if part),
            ]
            texts: List[str] = []
            for query in queries:
                query = query.strip()
                if not query or searches >= _MAX_SEARCHES:
                    continue
                searches += 1
                try:
                    result = await self.gemini.search_external(query)
                except Exception as exc:  # noqa: BLE001 - البحث لا يُسقط الإكمال
                    logger.warning("تعذر بحث الإكمال: %s", type(exc).__name__)
                    continue
                if result.get("ok") and result.get("text"):
                    texts.append(str(result["text"]))
                if texts:
                    break
            if texts:
                out[int(row["id"])] = "\n".join(texts)
        return out

    async def state_can_enrich(self) -> bool:
        """هل ما زال ضمن حد الإثراء اليومي؟ (بلا حالة = نعم)"""
        state = getattr(self.cloudflare, "state", None)
        if state is None:
            return True
        try:
            return await state.acan_use_enrich(self.settings.enrich_daily_limit)
        except Exception as exc:  # noqa: BLE001
            logger.warning("تعذر فحص حد الإثراء: %s", type(exc).__name__)
            return True

    async def _record_call(self) -> None:
        """يسجّل استدعاء إثراء واحداً."""
        state = getattr(self.cloudflare, "state", None)
        if state is None:
            return
        try:
            await state.arecord_enrich_call()
        except Exception as exc:  # noqa: BLE001
            logger.debug("تعذر تسجيل استدعاء الإثراء: %s", type(exc).__name__)

    async def _cache_get(self, key: str) -> Optional[str]:
        """إجابة إثراء مخزّنة إن وُجدت."""
        state = getattr(self.cloudflare, "state", None)
        if state is None:
            return None
        try:
            return await state.aget_enrich_cache(key, self.settings.enrich_cache_ttl)
        except Exception as exc:  # noqa: BLE001
            logger.debug("تعذر قراءة كاش الإثراء: %s", type(exc).__name__)
            return None

    async def _cache_put(self, key: str, text: str) -> None:
        """يخزّن إجابة إثراء صالحة."""
        state = getattr(self.cloudflare, "state", None)
        if state is None:
            return
        try:
            await state.asave_enrich_cache(key, text, self.settings.enrich_cache_ttl)
        except Exception as exc:  # noqa: BLE001
            logger.debug("تعذر حفظ كاش الإثراء: %s", type(exc).__name__)

    async def fill(self, limit: int = 18) -> Dict[str, int]:
        """يكمل حتى ``limit`` سجلاً ويعيد عدد ما تم إصلاحه."""
        pending = self.store.needs_work(limit=limit)
        result = {"checked": len(pending), "fixed": 0, "partial": 0, "skipped": 0}
        if not pending:
            return result
        # إكمال سريع من خريطة الفرق (بلا بحث ولا AI)
        from app.matches.teams import infer_country_league
        remaining: List[Dict[str, Any]] = []
        for row in pending:
            country, league = infer_country_league(
                str(row.get("home") or ""), str(row.get("away") or "")
            )
            fields: Dict[str, str] = {}
            if country and not str(row.get("country") or "").strip():
                fields["country"] = country
            if league and not str(row.get("league") or "").strip():
                fields["league"] = league
            if fields:
                complete = all(
                    str(row.get(name) or "").strip() or fields.get(name)
                    for name in ("date", "home", "away", "pick")
                ) and not any(
                    not (str(row.get(n) or "").strip() or fields.get(n))
                    for n in ("country", "league")
                    if n in fields
                )
                # country/league alone لا تجعل صف "broken"، لذا partial مقبول
                self.store.apply_fix(int(row["id"]), fields, complete=bool(complete))
                result["fixed" if complete else "partial"] += 1
            else:
                remaining.append(row)
        pending = remaining
        if not pending:
            return result
        if not self.cloudflare.configured:
            result["skipped"] += len(pending)
            return result

        for start in range(0, len(pending), BATCH):
            batch = pending[start : start + BATCH]
            # حد يومي للإثراء: الباقي يبقى ناقصاً بدل استهلاك الحصة كلها
            if not await self.state_can_enrich():
                result["skipped"] += len(pending) - start
                logger.info("تجاوز حد الإثراء اليومي — إكمال بلا AI")
                break
            evidence = await self._evidence(batch)
            prompt = _prompt(batch, evidence)
            allowed = [int(row["id"]) for row in batch]
            cache_key = self._cache_key(prompt)
            items: List[Dict[str, Any]] = []
            cached = await self._cache_get(cache_key)
            if cached:
                items = validate_fixes(extract_json(cached), allowed)
                logger.info("إثراء: إجابة من الكاش (%d سجل)", len(items))
            if not items:
                items, error = await request_json(
                    self._ask,
                    prompt,
                    retries=self.settings.enrich_retries,
                    allowed_ids=allowed,
                )
                await self._record_call()
                if items:
                    await self._cache_put(
                        cache_key, json.dumps(items, ensure_ascii=False)
                    )
                elif error:
                    logger.info("إثراء: لا JSON صالح (%s) — تخطي الدفعة", error)
            if not items:
                result["skipped"] += len(batch)
                continue
            fixes = {int(item["id"]): item for item in items}
            for row in batch:
                fix = fixes.get(int(row["id"]))
                if not fix:
                    result["skipped"] += 1
                    continue
                fields = self._accept(row, fix, evidence.get(int(row["id"]), ""))
                if not fields:
                    result["skipped"] += 1
                    continue
                complete = all(
                    str(row.get(name) or "").strip() or fields.get(name)
                    for name in ("date", "home", "away", "pick")
                )
                self.store.apply_fix(int(row["id"]), fields, complete=bool(complete))
                result["fixed" if complete else "partial"] += 1
        return result

    @staticmethod
    def _accept(
        row: Dict[str, Any], fix: Dict[str, Any], evidence: str = ""
    ) -> Dict[str, str]:
        """يقبل التصحيح فقط إن كان اسماً إنجليزياً غير فارغ.

        التاريخ والوقت يُقبلان فقط إذا ظهر التاريخ في دليل البحث، لأن
        الموديل قد يخترع موعداً بلا مصدر.
        """
        out: Dict[str, str] = {}
        _MARKETS = {"1", "X", "2", "1X", "X2", "12", "BTTS", "TOTAL", "AH", "DC", "CS"}
        for name in ("date", "time", "pick", "market"):
            value = str(fix.get(name) or "").strip()
            if value and not str(row.get(name) or "").strip():
                if name == "market":
                    if value.upper() not in _MARKETS:
                        continue
                    value = value.upper()
                if name == "date":
                    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                        continue
                    if not _date_in_evidence(value, evidence):
                        continue
                if name == "time" and not re.fullmatch(r"\d{1,2}:\d{2}", value):
                    continue
                out[name] = value
        league = str(fix.get("league") or "").strip()
        if league and not str(row.get("league") or "").strip():
            canon = canonical_league(league)
            if canon in _LEAGUES or (league.isascii() and len(league) >= 3):
                out["league"] = canon
        country = str(fix.get("country") or "").strip()
        if country and not str(row.get("country") or "").strip():
            canon = canonical_country(country)
            if canon in _COUNTRIES:
                out["country"] = canon
        for name in ("home", "away"):
            value = str(fix.get(name) or "").strip()
            current = str(row.get(name) or "").strip()
            if not value or value == current:
                continue
            if not re.search(r"[A-Za-z]", value):
                continue
            canonical, _known = canonical_team(value)
            if canonical:
                out[name] = canonical
        out.pop("note", None)
        return out


__all__ = ["Enricher"]
