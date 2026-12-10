"""عرض التذاكر كرسائل تيليجرام (صيغة مبسطة)."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
from typing import Any, Dict, List, Sequence

TG_LIMIT = 4096
BODY_LIMIT = 3800
SEP = "━━━━━━━━━━"

LEAGUE_FLAGS = {
    "الدوري الإنجليزي": "🏴󠁧󠁢󠁥󠁮󠁧󠁿",
    "الدوري الإسباني": "🇪🇸",
    "الدوري الإيطالي": "🇮🇹",
    "الدوري الألماني": "🇩🇪",
    "الدوري الفرنسي": "🇫🇷",
    "الدوري السعودي": "🇸🇦",
    "دوري أبطال أوروبا": "🇪🇺",
}


def get_flag(league: str) -> str:
    return LEAGUE_FLAGS.get(league, "🏆")


def _short_date(value: str) -> str:
    parts = (value or "").split("-")
    if len(parts) == 3:
        return f"{parts[2]}_{parts[1]}"
    return value or datetime.now().strftime("%d_%m")


def _date_str(rows: Sequence[Dict[str, Any]]) -> str:
    dates = {str(row.get("date") or "") for row in rows if row.get("date")}
    if len(dates) == 1:
        return _short_date(next(iter(dates)))
    return datetime.now().strftime("%d_%m")


def render_table(
    rows: Sequence[Dict[str, Any]],
    title: str,
    footer: str = "",
) -> List[str]:
    """يبني رسائل التذاكر (صيغة مبسطة)، كل رسالة أقل من 4096 حرف."""
    if not rows:
        return [title + "\n\nلا توجد تذاكر لعرضها."]

    date_str = _date_str(rows)

    groups: "OrderedDict[str, List[Dict[str, Any]]]" = OrderedDict()
    for m in rows:
        league = str(m.get("league") or m.get("country") or "؟")
        groups.setdefault(league, []).append(m)

    bodies: List[str] = []
    cur = ""
    for league, items in groups.items():
        league_line = f"{get_flag(league)} {league}\n"
        first_in_group = True
        for m in items:
            pick = str(m.get("pick") or "؟")
            if m.get("confidence") == "low" or m.get("note"):
                pick = pick + " ⚠"
            line = f"⚽ {m.get('home', '؟')} × {m.get('away', '؟')} ✅ {pick}\n"
            prefix = league_line if first_in_group else ""
            if cur and len(cur) + len(prefix) + len(line) > BODY_LIMIT:
                bodies.append(cur)
                cur = ""
                prefix = league_line
            cur += prefix + line
            first_in_group = False
        cur += "\n"
    if cur.strip():
        bodies.append(cur)

    total = len(rows)
    n = len(bodies)
    messages: List[str] = []
    for i, body in enumerate(bodies, start=1):
        part = f" | الجزء {i}/{n}" if n > 1 else ""
        header = f"🎫 تذاكر {date_str}{part}\n{SEP}\n"
        foot = f"{SEP}\n📊 {total}" if i == n else SEP
        messages.append(header + body.rstrip() + "\n" + foot)
    if footer:
        messages[-1] = messages[-1] + "\n\n" + footer
    return messages


def render_missing(rows: Sequence[Dict[str, Any]]) -> str:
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


__all__ = ["render_table", "render_missing", "summarize", "get_flag"]