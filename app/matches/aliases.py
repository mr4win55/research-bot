"""جدول الأسماء المستعارة للفرق والدوريات والبلدان.

مصدران بالترتيب:
1. **ملف البذرة** ``app/matches/data/aliases.json`` داخل الحزمة: لكل فريق
   معرّف ثابت (``real-madrid``) واسم إنجليزي وبلد ودوري وكل التهجئات
   العربية واللاتينية والأخطاء الشائعة. تعديل هذا الملف لا يحتاج تغيير كود.
2. **جدول ``aliases`` في ``matches.db``**: طبقة تجاوز وقت التشغيل. أي صف هنا
   يسبق البذرة لنفس المفتاح، فتضيف اسماً جديداً أو تصحّح اسماً قديماً بلا
   إعادة نشر (يبقى محفوظاً لأنه داخل النسخة الاحتياطية).

المفتاح (alias_key) يوحّد التشكيل والرموز والمسافات وكلمات «نادي/FC»،
ويحذف أدوات الوصل مثل «de» و«el». لذلك «Atlético de Madrid» و
«اتلتيكو مدريد» و«Atletico Madrid» تعطي المفتاح نفسه.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from app.text import norm

logger = logging.getLogger(__name__)

KINDS = ("team", "league", "country")
SEED_PATH = Path(__file__).resolve().parent / "data" / "aliases.json"

# كلمات تُزال من بداية الاسم قبل المطابقة
_NOISE = (
    "نادي كرة القدم",
    "نادي كرة football",
    "نادي كره القدم",
    "فريق كرة القدم",
    "فريق",
    "نادي",
    "club",
    "football club",
    "fc",
    "cf",
    "sc",
    "ac",
    "as",
    "ss",
    "cd",
    "rc",
)

_PUNCT = re.compile(r"[^\w\u0600-\u06FF ]+")
_SPACES = re.compile(r"\s+")
_CONNECTORS = {"de", "del", "do", "da", "dos", "das", "el", "la", "the", "of"}


def _fold(text: str) -> str:
    """يزيل الحركات اللاتينية: Atlético ← Atletico."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def alias_key(name: str) -> str:
    """يطبّع اسماً للمقارنة: بلا تشكيل ولا رموز ولا كلمات نادي/FC."""
    text = norm(_fold(name or "")).replace("&", " و ")
    text = _PUNCT.sub(" ", text)
    text = _SPACES.sub(" ", text).strip()
    for noise in _NOISE:
        if text == noise:
            return ""
        if text.startswith(noise + " "):
            text = text[len(noise) + 1 :].strip()
    words = [word for word in text.split() if word not in _CONNECTORS]
    return " ".join(words)


@dataclass(frozen=True)
class AliasRecord:
    """سجل اسم واحد: معرّف ثابت + الاسم المعروض + كل التهجئات."""

    kind: str
    id: str
    name: str
    aliases: Tuple[str, ...] = ()
    country: str = ""
    league: str = ""


@dataclass
class _Layer:
    """طبقة بحث: مفتاح مطبّع ← سجل."""

    index: Dict[Tuple[str, str], AliasRecord] = field(default_factory=dict)
    canonical: Dict[Tuple[str, str], AliasRecord] = field(default_factory=dict)

    def add(self, record: AliasRecord) -> None:
        for alias in (record.name, *record.aliases):
            key = alias_key(alias)
            if key:
                self.index[(record.kind, key)] = record
        name_key = alias_key(record.name)
        if name_key:
            self.canonical[(record.kind, name_key)] = record
        if record.id:
            self.canonical[(record.kind, record.id)] = record

    def get(self, kind: str, key: str) -> Optional[AliasRecord]:
        return self.index.get((kind, key))


class AliasTable:
    """جدول الأسماء: بذرة داخل الحزمة + تجاوزات من قاعدة البيانات."""

    def __init__(self, seed_path: Optional[Path] = None) -> None:
        self._seed_path = seed_path or SEED_PATH
        self._seed = _Layer()
        self._db = _Layer()
        self._lock = threading.RLock()
        self._db_path = ""
        self._loaded = False
        self.seed_missing = False
        self.db_rows = 0

    # ------------------------------------------------------------------ load
    def load_seed(self) -> None:
        """يقرأ ملف البذرة. غيابه لا يوقف البوت (قاموس teams.py يبقى بديلاً)."""
        layer = _Layer()
        try:
            raw = json.loads(self._seed_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("تعذر قراءة ملف الأسماء %s: %s", self._seed_path.name, type(exc).__name__)
            self.seed_missing = True
            self._seed = layer
            return
        for kind, entries in (("team", raw.get("teams", [])), ("league", raw.get("leagues", [])),
                              ("country", raw.get("countries", []))):
            for entry in entries:
                name = str(entry.get("name") or "").strip()
                if not name:
                    continue
                layer.add(
                    AliasRecord(
                        kind=kind,
                        id=str(entry.get("id") or alias_key(name).replace(" ", "-")),
                        name=name,
                        aliases=tuple(str(a) for a in entry.get("aliases", []) if str(a).strip()),
                        country=str(entry.get("country") or ""),
                        league=str(entry.get("league") or ""),
                    )
                )
        self._seed = layer
        self.seed_missing = False

    def load_db(self, db_path: str) -> int:
        """يقرأ جدول ``aliases`` من matches.db إن وُجد. يعيد عدد الصفوف."""
        layer = _Layer()
        rows = 0
        if not db_path:
            self._db = layer
            self.db_rows = 0
            return 0
        try:
            conn = sqlite3.connect(db_path, timeout=10)
        except sqlite3.Error:
            return 0
        try:
            try:
                cursor = conn.execute(
                    "SELECT kind, canonical_id, canonical, alias FROM aliases ORDER BY rowid"
                )
            except sqlite3.Error:
                cursor = []
            grouped: Dict[Tuple[str, str], Dict[str, object]] = {}
            for kind, canonical_id, canonical, alias in cursor:
                kind = str(kind or "").strip().lower()
                canonical = str(canonical or "").strip()
                if kind not in KINDS or not canonical:
                    continue
                item = grouped.setdefault(
                    (kind, canonical_id or canonical),
                    {"id": str(canonical_id or canonical), "name": canonical, "aliases": []},
                )
                item["aliases"].append(str(alias or "").strip())  # type: ignore[index]
                rows += 1
            for (kind, _key), item in grouped.items():
                layer.add(
                    AliasRecord(
                        kind=kind,
                        id=str(item["id"]),
                        name=str(item["name"]),
                        aliases=tuple(a for a in item["aliases"] if a),  # type: ignore[union-attr]
                    )
                )
        finally:
            conn.close()
        self._db = layer
        self.db_rows = rows
        return rows

    def load(self, db_path: str = "") -> None:
        """يحمّل البذرة والتجاوزات (مرة واحدة أو عند تغيّر المسار)."""
        with self._lock:
            if not self._loaded or self.seed_missing:
                self.load_seed()
                self._loaded = True
            if db_path and db_path != self._db_path:
                self._db_path = db_path
                self.load_db(db_path)

    def reload(self) -> None:
        """يعيد قراءة البذرة والتجاوزات (بعد تعديل الملف أو الجدول)."""
        with self._lock:
            self._loaded = False
            self.load_seed()
            self._loaded = True
            self.load_db(self._db_path)

    # ------------------------------------------------------------------- read
    def resolve(self, kind: str, name: str) -> Optional[AliasRecord]:
        """يعيد سجل الاسم بعد التوحيد، أو ``None`` إن لم يُعرف."""
        self.load()
        key = alias_key(name)
        if not key:
            return None
        with self._lock:
            hit = self._db.get(kind, key) or self._seed.get(kind, key)
            if hit is not None:
                return hit
            hit = self._db.canonical.get((kind, key)) or self._seed.canonical.get((kind, key))
            return hit

    def resolve_canonical(self, kind: str, name: str) -> Optional[AliasRecord]:
        """يعيد السجل إن كان ``name`` اسماً معروضاً أو معرّفاً (لا تهجئة بديلة)."""
        self.load()
        key = alias_key(name)
        with self._lock:
            return (
                self._db.canonical.get((kind, key))
                or self._seed.canonical.get((kind, key))
                or self._db.canonical.get((kind, name))
                or self._seed.canonical.get((kind, name))
            )

    def aliases_for(self, kind: str, name: str) -> Tuple[str, ...]:
        """كل تهجئات الاسم المعروض (للطبقة التي تستخدمه)."""
        record = self.resolve_canonical(kind, name) or self.resolve(kind, name)
        if record is None:
            return ()
        return tuple(dict.fromkeys((record.name, *record.aliases)))

    def records(self, kind: str) -> List[AliasRecord]:
        """كل سجلات نوع واحد (البذرة ثم تجاوزات القاعدة)."""
        self.load()
        out: Dict[str, AliasRecord] = {}
        with self._lock:
            for layer in (self._seed, self._db):
                for record in layer.canonical.values():
                    if record.kind == kind and record.id not in out:
                        out[record.id] = record
        return sorted(out.values(), key=lambda item: item.name)


_TABLE = AliasTable()


def table() -> AliasTable:
    """الجدول المشترك للعملية الحالية."""
    return _TABLE


def set_db_path(db_path: str) -> None:
    """يربط الجدول بقاعدة التذاكر (تجاوزات المستخدم). مسار فارغ يمسح التجاوزات."""
    if not db_path:
        _TABLE.load_db("")
        _TABLE._db_path = ""
        return
    _TABLE.load(db_path)


def reload() -> None:
    """يعيد تحميل البذرة والتجاوزات."""
    _TABLE.reload()


def resolve(kind: str, name: str) -> Optional[AliasRecord]:
    return _TABLE.resolve(kind, name)


def aliases_for(kind: str, name: str) -> Tuple[str, ...]:
    return _TABLE.aliases_for(kind, name)


__all__ = [
    "AliasRecord",
    "AliasTable",
    "KINDS",
    "SEED_PATH",
    "alias_key",
    "aliases_for",
    "reload",
    "resolve",
    "set_db_path",
    "table",
]
