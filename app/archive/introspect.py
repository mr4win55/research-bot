"""استنطاق مخطط قواعد SQLite مع تخزين مؤقت لكل ملف.

الاستنطاق (PRAGMA table_info) كان يجري لكل جدول في كل استعلام. هنا يُحفظ
مرة واحدة لكل ملف ويُبطَل تلقائياً عند تغيّر حجم الملف أو وقت تعديله.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

SKIP_COL_HINTS = ("hash", "token", "session", "password")
LABEL_HINTS = (
    "status",
    "state",
    "type",
    "kind",
    "category",
    "label",
    "class",
    "flag",
    "pending",
    "priority",
)
DATE_HINTS = ("date", "time", "created", "updated")
SOURCE_HINTS = ("channel", "source", "chat")

# جداول لا تُعدّ جزءاً من الأرشيف
STATE_TABLES = {
    "quota_usage",
    "chat_history",
    "pending_searches",
    "ext_cache",
    "analysis_cache",
}
# جداول داخلية خاصة بفهرس FTS أو بSQLite
INTERNAL_PREFIXES = ("sqlite_", "docs", "archive_stats", "meta")

_SAFE_IDENT = re.compile(r"^[^\x00]+$")


def quote_ident(name: str) -> str:
    """يهرّب اسم جدول/عمود لاستخدامه بأمان داخل SQL.

    الأسماء تأتي من ``PRAGMA table_info`` وليست من المستخدم، لكنها تُهرَّب
    دائماً حتى لو كانت تحتوي علامات اقتباس أو مسافات.
    """
    if not _SAFE_IDENT.match(name):
        raise ValueError("اسم غير صالح في قاعدة البيانات")
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True)
class TableInfo:
    """أعمدة جدول بعد تصنيفها: نص، تصنيفات، تاريخ، مصدر."""

    name: str
    body_cols: Tuple[str, ...]
    label_cols: Tuple[str, ...]
    date_col: Optional[str]
    src_col: Optional[str]


class SchemaCache:
    """ذاكرة مخطط لكل ملف قاعدة بيانات، تُبطَل عند تغيّر الملف."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._entries: Dict[str, Tuple[Tuple[int, int], List[TableInfo]]] = {}

    @staticmethod
    def _stamp(path: str) -> Tuple[int, int]:
        try:
            stat = os.stat(path)
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return (0, 0)

    def invalidate(self, path: str) -> None:
        """يحذف المخطط المخزّن لملف واحد."""
        with self._lock:
            self._entries.pop(os.path.abspath(path), None)

    def clear(self) -> None:
        """يحذف كل المخططات المخزّنة."""
        with self._lock:
            self._entries.clear()

    def tables(self, path: str, conn: sqlite3.Connection) -> List[TableInfo]:
        """يعيد أعمدة جداول الملف، من الذاكرة إن لم يتغيّر الملف."""
        key = os.path.abspath(path)
        stamp = self._stamp(key)
        with self._lock:
            cached = self._entries.get(key)
            if cached and cached[0] == stamp:
                return cached[1]
        tables = self._introspect(conn)
        with self._lock:
            self._entries[key] = (stamp, tables)
        return tables

    @staticmethod
    def _introspect(conn: sqlite3.Connection) -> List[TableInfo]:
        """يقرأ أعمدة كل جدول ويصنّفها كما في النسخة الحالية."""
        names = [
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        ]
        out: List[TableInfo] = []
        for name in names:
            body_cols: List[str] = []
            label_cols: List[str] = []
            date_col: Optional[str] = None
            src_col: Optional[str] = None
            for col in conn.execute(f"PRAGMA table_info({quote_ident(name)})").fetchall():
                col_name = col["name"] if not isinstance(col, tuple) else col[1]
                col_type = (col["type"] if not isinstance(col, tuple) else col[2]) or ""
                col_type = col_type.upper()
                low = col_name.lower()
                if any(hint in low for hint in SKIP_COL_HINTS) or low == "id" or low.endswith("_id"):
                    continue
                is_text = (not col_type) or any(t in col_type for t in ("TEXT", "CHAR", "CLOB"))
                if date_col is None and any(hint in low for hint in DATE_HINTS):
                    date_col = col_name
                    continue
                if src_col is None and is_text and any(hint in low for hint in SOURCE_HINTS):
                    src_col = col_name
                    continue
                if any(hint in low for hint in LABEL_HINTS) or low.startswith(("is_", "has_")):
                    label_cols.append(col_name)
                    continue
                if is_text:
                    body_cols.append(col_name)
            if body_cols:
                out.append(
                    TableInfo(
                        name=name,
                        body_cols=tuple(body_cols),
                        label_cols=tuple(label_cols),
                        date_col=date_col,
                        src_col=src_col,
                    )
                )
        return out
