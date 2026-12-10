"""عرض التذاكر كجدول بسيط داخل تيليجرام."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Sequence

MAX_ROWS_PER_MESSAGE = 30
MAX_LINE = 84


def _cut(text: str, width: int) -> str:
    """يقصّ نصاً إلى عرض ثابت بلا كسر الكلمة إن أمكن."""
    clean = " ".join((text or "").split())
    if len(clean) <= width:
        return clean
    return clean[: width - 1].rstrip() + "…"


def _short_date(value: str) -> str:
    """يعرض التاريخ ``MM-DD`` لربح المساحة."""
    parts = (value or "").split("-")
    if len(parts) == 3:
        return f"{parts[1]}-{parts[2]}"
    return value or "??-??"


def _line(row: Dict[str, Any]) -> str:
    """سطر جدول واحد."""
    date = _short_date(str(row.get("date") or ""))
    time = str(row.get("time") or "")[:5] or "--:--"
    league = _cut(str(row.get("league") or row.get("country") or "?"), 16)
    home = str(row.get("home") or "?")
    away = str(row.get("away") or "?")
    match = _cut(f"{home} - {away}" if away else home, 32)
    pick = _cut(str(row.get("pick") or "?"), 9)
    odds = str(row.get("odds") or "-")
    line = f"{date} {time} {league:<16} {match:<32} {pick:<9} {odds:>5}"
    line = line[:MAX_LINE].rstrip()
    if row.get("confidence") == "low" or row.get("note"):
        line += " ⚠"
    return line


def render_table(
    rows: Sequence[Dict[str, Any]],
    title: str,
    footer: str = "",
) -> List[str]:
    """يبني رسائل الجدول، كل رسالة داخل كتلة ثابتة العرض."""
    if not rows:
        return [title + "\n\nلا توجد تذاكر لعرضها."]
    header = (
        f"{'DATE':<5} {'TIME':<5} {'LEAGUE':<16} {'MATCH':<32} {'PICK':<9} {'ODD':>5}"
    )
    messages: List[str] = []
    for start in range(0, len(rows), MAX_ROWS_PER_MESSAGE):
        chunk = rows[start : start + MAX_ROWS_PER_MESSAGE]
        body = ["```", header, "-" * min(len(header), MAX_LINE)]
        body.extend(_line(row) for row in chunk)
        body.append("```")
        head = title
        if len(rows) > MAX_ROWS_PER_MESSAGE:
            head += f" ({start + 1}–{start + len(chunk)} من {len(rows)})"
        text = head + "\n\n" + "\n".join(body)
        if footer and start + MAX_ROWS_PER_MESSAGE >= len(rows):
            text += "\n\n" + footer
        messages.append(text)
    return messages


def render_missing(rows: Sequence[Dict[str, Any]]) -> str:
    """قائمة التذاكر التي تحتاج إكمالاً."""
    if not rows:
        return "✅ لا توجد تذاكر ناقصة. كل الحقول مكتملة."
    lines = ["📝 **تذاكر تحتاج إكمالاً (%d):**" % len(rows)]
    for row in rows[:25]:
        parts = [
            str(row.get("date") or "بلا تاريخ"),
            str(row.get("home") or "؟"),
            str(row.get("away") or "؟"),
        ]
        if not row.get("pick"):
            parts.append("بلا توقع")
        if row.get("note"):
            parts.append(str(row.get("note")))
        lines.append("• " + " | ".join(parts))
    if len(rows) > 25:
        lines.append(f"… و{len(rows) - 25} أخرى")
    return "\n".join(lines)


def summarize(rows: Sequence[Dict[str, Any]]) -> str:
    """سطر ملخص: العدد، التواريخ، والدوريات."""
    if not rows:
        return ""
    dates = sorted({str(row.get("date") or "") for row in rows if row.get("date")})
    leagues = sorted({str(row.get("league") or "") for row in rows if row.get("league")})
    span = ""
    if dates:
        span = dates[0] if len(dates) == 1 else f"{dates[0]} ← {dates[-1]}"
    with_odds = sum(1 for row in rows if row.get("odds"))
    parts = [f"🎟 {len(rows)} تذكرة"]
    if span:
        parts.append(f"📅 {span}")
    if leagues:
        parts.append(f"🏆 {len(leagues)} دوري")
    parts.append(f"💰 أودد: {with_odds}")
    return " | ".join(parts) + "\n⚠ = اسم فريق أو دوري يحتاج مراجعة (`/fill`)"


__all__ = ["render_table", "render_missing", "summarize"]
