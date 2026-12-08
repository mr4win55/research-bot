"""مسح أرشيف SQLite وملفات TXT وإنتاج سجلات موحّدة.

هذه الطبقة تُستخدم في مسارين:

* بناء فهرس FTS5 (مرة واحدة أو عند تغيّر الملفات).
* المسار الاحتياطي بالمسح الكامل عندما لا يتوفر FTS5.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from app.archive.introspect import (
    INTERNAL_PREFIXES,
    STATE_TABLES,
    SchemaCache,
    TableInfo,
    quote_ident,
)
from app.text import BACKUP_MARK, norm, stems

logger = logging.getLogger(__name__)


@dataclass
class Doc:
    """سجل واحد قابل للبحث من الأرشيف."""

    path: str
    tbl: str
    msg_key: str
    seq: int
    source: str
    date: str
    category: str
    tags: str
    text: str
    is_backup: bool = False
    raw_norm: str = ""
    terms: str = ""

    def prepare(self) -> "Doc":
        """يحسب النص المطبّع والجذور المفهرسة إن لم تكن محسوبة."""
        if not self.raw_norm:
            self.raw_norm = norm(self.text)
        if not self.terms:
            self.terms = " ".join(stems(self.text))
        return self


@dataclass
class TableStat:
    """إحصاء جدول واحد: عدد الصفوف وتوزيع التصنيفات."""

    path: str
    tbl: str
    total: int
    real: int
    notices: int
    groups: Dict[str, List[Tuple[str, int]]] = field(default_factory=dict)


@dataclass
class ScanResult:
    """نتيجة مسح مصدر واحد (قاعدة أو ملف نصي)."""

    path: str
    docs: List[Doc] = field(default_factory=list)
    stats: List[TableStat] = field(default_factory=list)
    backup: Optional[str] = None
    real: int = 0
    notices: int = 0


def open_readonly(path: str, timeout: int = 10) -> sqlite3.Connection:
    """يفتح قاعدة SQLite للقراءة فقط بشكل آمن (URI + mode=ro)."""
    uri = "file:" + quote(os.path.abspath(path)) + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=timeout)
    conn.row_factory = sqlite3.Row
    return conn


def _fmt_date(value: Any) -> str:
    """ينسّق قيمة تاريخ رقمية أو نصية للعرض."""
    if isinstance(value, (int, float)) and value > 1e9:
        try:
            return datetime.fromtimestamp(
                value if value < 1e11 else value / 1000, timezone.utc
            ).strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            return str(value)
    return str(value) if value is not None else ""


def _row_value(row: sqlite3.Row, name: str) -> Any:
    try:
        return row[name]
    except (IndexError, KeyError):
        return None


def scan_database(
    path: str,
    scan_limit: int,
    cache: SchemaCache,
    include_groups: bool = True,
) -> ScanResult:
    """يمسح قاعدة أرشيف ويعيد سجلاتها وإحصاءاتها.

    يتجاهل جداول حالة البوت وجداول الفهرس، ويتعامل مع القواعد المقفلة أو
    غير الصالحة بإعادة نتيجة فارغة بدل الانهيار.
    """
    result = ScanResult(path=path)
    if not path or not os.path.exists(path):
        return result
    try:
        conn = open_readonly(path)
    except sqlite3.Error as exc:
        logger.warning("تعذر فتح الأرشيف %s: %s", path, exc)
        return result
    try:
        try:
            table_infos = cache.tables(path, conn)
        except sqlite3.Error as exc:
            logger.warning("تعذر قراءة مخطط %s: %s", path, exc)
            return result
        has_ai_records = any(t.name == "ai_records" for t in table_infos)
        for info in table_infos:
            if info.name.startswith(INTERNAL_PREFIXES) or info.name in STATE_TABLES:
                continue
            if has_ai_records and info.name == "messages":
                continue
            try:
                _scan_table(conn, path, info, scan_limit, include_groups, result)
            except sqlite3.Error as exc:
                logger.warning("تعذر مسح الجدول %s في %s: %s", info.name, path, exc)
    finally:
        conn.close()
    return result


def _scan_table(
    conn: sqlite3.Connection,
    path: str,
    info: TableInfo,
    scan_limit: int,
    include_groups: bool,
    result: ScanResult,
) -> None:
    """يمسح جدولاً واحداً ويضيف صفوفه إلى نتيجة المسح."""
    table = quote_ident(info.name)
    total = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    groups: Dict[str, List[Tuple[str, int]]] = {}
    if include_groups:
        for label_col in info.label_cols[:3]:
            quoted = quote_ident(label_col)
            rows = conn.execute(
                f"SELECT {quoted}, COUNT(*) FROM {table} GROUP BY {quoted} ORDER BY 2 DESC LIMIT 13"
            ).fetchall()
            if 0 < len(rows) <= 12:
                groups[label_col] = [(str(r[0]), int(r[1])) for r in rows]

    stat = TableStat(path=path, tbl=info.name, total=int(total), real=0, notices=0, groups=groups)
    has_rowid = True
    try:
        rows = conn.execute(
            f"SELECT rowid AS __seq, * FROM {table} ORDER BY rowid DESC LIMIT ?", (scan_limit,)
        ).fetchall()
    except sqlite3.OperationalError:
        has_rowid = False
        rows = conn.execute(f"SELECT * FROM {table} LIMIT ?", (scan_limit,)).fetchall()

    for position, row in enumerate(rows):
        parts = [
            str(_row_value(row, c)).strip()
            for c in info.body_cols
            if _row_value(row, c) is not None and str(_row_value(row, c)).strip()
        ]
        if not parts:
            continue
        text = " | ".join(parts)
        tags_list = [
            f"{lc}={_row_value(row, lc)}"
            for lc in info.label_cols[:3]
            if _row_value(row, lc) not in (None, "", 0, "0")
        ]
        src_value = info.src_col and _row_value(row, info.src_col)
        date_value = info.date_col and _row_value(row, info.date_col)
        seq = int(_row_value(row, "__seq")) if has_rowid else position
        doc = Doc(
            path=path,
            tbl=info.name,
            msg_key=f"{info.name}:{seq}",
            seq=seq,
            source=str(src_value) if src_value else info.name,
            date=_fmt_date(date_value) if info.date_col else "",
            category="، ".join(tags_list) if tags_list else "عام",
            tags=" ".join(tags_list),
            text=text,
        ).prepare()
        if BACKUP_MARK in doc.raw_norm:
            stat.notices += 1
            result.notices += 1
            result.backup = result.backup or text
            continue
        stat.real += 1
        result.real += 1
        result.docs.append(doc)
    result.stats.append(stat)


def scan_text_file(path: str, max_blocks: int = 2000) -> ScanResult:
    """يمسح ملف أرشيف نصي ويقسمه إلى كتل (آخر 2000 كتلة)."""
    result = ScanResult(path=path)
    if not path or not os.path.exists(path):
        return result
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as handle:
            raw = handle.read()
    except OSError as exc:
        logger.warning("تعذر قراءة الملف النصي %s: %s", path, exc)
        return result
    blocks = [b.strip() for b in re.split(r"\n\s*\n+|---+", raw) if b.strip()]
    if not blocks:
        blocks = [line.strip() for line in raw.splitlines() if line.strip()]
    recent = list(reversed(blocks[-max_blocks:]))
    stat = TableStat(path=path, tbl="", total=len(recent), real=0, notices=0, groups={})
    for index, block in enumerate(recent):
        doc = Doc(
            path=path,
            tbl="",
            msg_key=f"txt:{index}",
            seq=index,
            source=os.path.basename(path),
            date="",
            category="ملف نصي",
            tags="",
            text=block,
        ).prepare()
        if BACKUP_MARK in doc.raw_norm:
            stat.notices += 1
            result.notices += 1
            result.backup = result.backup or block
            continue
        stat.real += 1
        result.real += 1
        result.docs.append(doc)
    result.stats.append(stat)
    return result


def groups_to_json(groups: Dict[str, List[Tuple[str, int]]]) -> str:
    """يسلسل توزيع التصنيفات لجدول الإحصاءات."""
    return json.dumps(groups, ensure_ascii=False)


def groups_from_json(raw: Optional[str]) -> Dict[str, List[Tuple[str, int]]]:
    """يقرأ توزيع التصنيفات المخزّن."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return {str(k): [(str(v[0]), int(v[1])) for v in items] for k, items in data.items()}
