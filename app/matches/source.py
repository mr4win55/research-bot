"""قراءة رسائل الأرشيف الخام (نص المنشور + نص الصورة) من قواعد الأرشيف.

فهرس FTS يدمج الحقول في نص واحد، لكن استخراج التذاكر يحتاج الحقلين
منفصلين. لذلك نقرأ الجداول الأصلية مباشرة للقراءة فقط.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from typing import Any, Dict, Iterable, List, Optional

from app.archive.scan import open_readonly
from app.config import Settings

logger = logging.getLogger(__name__)

_IMAGE_MARK = re.compile(r"\[نص مستخرج من الصورة:\s*(.*?)\]", re.S)


def _table_names(conn: sqlite3.Connection) -> List[str]:
    """أسماء الجداول في قاعدة أرشيف."""
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
    except sqlite3.Error:
        return []
    return [str(row[0]) for row in rows]


def _columns(conn: sqlite3.Connection, table: str) -> List[str]:
    """أعمدة جدول واحد."""
    try:
        return [str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")')]
    except sqlite3.Error:
        return []


def _posted(value: Any) -> str:
    """يحوّل تاريخ الرسالة إلى نص ``YYYY-MM-DD HH:MM`` إن أمكن."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        try:
            from datetime import datetime, timezone

            return datetime.fromtimestamp(
                value if value < 1e11 else value / 1000, timezone.utc
            ).strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            return ""
    text = str(value).strip()
    return text[:16] if re.match(r"\d{4}-\d{2}-\d{2}", text) else ""


def _from_messages(conn: sqlite3.Connection) -> Iterable[Dict[str, Any]]:
    """يقرأ جدول ``messages`` (نص المنشور ونص الصورة منفصلان)."""
    cols = _columns(conn, "messages")
    if not cols:
        return []
    title = "channel_title" if "channel_title" in cols else "''"
    msg_id = "msg_id" if "msg_id" in cols else "id"
    image = "image_desc" if "image_desc" in cols else "''"
    created = "created_at" if "created_at" in cols else "NULL"
    sql = f'SELECT {title} AS ch, {msg_id} AS mid, raw_text AS raw, {image} AS img, {created} AS ts FROM messages'
    out: List[Dict[str, Any]] = []
    for row in conn.execute(sql):
        out.append(
            {
                "channel": str(row["ch"] or ""),
                "msg_key": str(row["mid"] or ""),
                "raw": str(row["raw"] or ""),
                "image": str(row["img"] or ""),
                "posted": _posted(row["ts"]),
            }
        )
    return out


def _from_ai_records(conn: sqlite3.Connection) -> Iterable[Dict[str, Any]]:
    """يقرأ جدول ``ai_records`` ويفصل نص الصورة عن بقية النص."""
    cols = _columns(conn, "ai_records")
    if not cols:
        return []
    source = "source_name" if "source_name" in cols else "''"
    msg_id = "msg_id" if "msg_id" in cols else "id"
    date = "record_date" if "record_date" in cols else "''"
    sql = f'SELECT {source} AS ch, {msg_id} AS mid, clean_text AS body, {date} AS ts FROM ai_records'
    out: List[Dict[str, Any]] = []
    for row in conn.execute(sql):
        body = str(row["body"] or "")
        images = _IMAGE_MARK.findall(body)
        out.append(
            {
                "channel": str(row["ch"] or ""),
                "msg_key": str(row["mid"] or ""),
                "raw": _IMAGE_MARK.sub(" ", body).strip(),
                "image": "\n".join(images).strip(),
                "posted": _posted(row["ts"]),
            }
        )
    return out


def _from_archive_messages(conn: sqlite3.Connection) -> Iterable[Dict[str, Any]]:
    """يقرأ جدول ``archive_messages`` الذي يكتبه البوت نفسه."""
    cols = _columns(conn, "archive_messages")
    if not cols:
        return []
    sql = (
        "SELECT source_channel AS ch, message_id AS mid, content AS body, "
        "message_date AS ts FROM archive_messages"
    )
    out: List[Dict[str, Any]] = []
    for row in conn.execute(sql):
        body = str(row["body"] or "")
        images = _IMAGE_MARK.findall(body)
        out.append(
            {
                "channel": str(row["ch"] or ""),
                "msg_key": str(row["mid"] or ""),
                "raw": _IMAGE_MARK.sub(" ", body).strip(),
                "image": "\n".join(images).strip(),
                "posted": _posted(row["ts"]),
            }
        )
    return out


def read_archive_messages(settings: Settings) -> List[Dict[str, Any]]:
    """يقرأ كل رسائل الأرشيف من القاعدة الرئيسية والنسخة المستوردة."""
    messages: List[Dict[str, Any]] = []
    seen: set = set()
    for path in (settings.archive_db_path, settings.backup_db_path):
        if not path or not os.path.exists(path):
            continue
        try:
            conn = open_readonly(path)
        except sqlite3.Error as exc:
            logger.warning("تعذر فتح الأرشيف %s: %s", path, exc)
            continue
        try:
            tables = _table_names(conn)
            if "messages" in tables:
                rows = _from_messages(conn)
            elif "ai_records" in tables:
                rows = _from_ai_records(conn)
            elif "archive_messages" in tables:
                rows = _from_archive_messages(conn)
            else:
                rows = []
            for row in rows:
                key = (
                    row["channel"],
                    row["msg_key"] if row["msg_key"] not in ("", "None") else json.dumps(
                        [row["raw"][:80], row["image"][:80]], ensure_ascii=False
                    ),
                )
                if key in seen:
                    continue
                seen.add(key)
                messages.append(row)
        except sqlite3.Error as exc:
            logger.warning("تعذر قراءة رسائل %s: %s", path, exc)
        finally:
            conn.close()
    logger.info("رسائل الأرشيف المقروءة للاستخراج: %d", len(messages))
    return messages


__all__ = ["read_archive_messages"]
