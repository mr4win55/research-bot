"""تنسيق الردود العربية وتقسيمها إلى رسائل تيليجرام.

كل النصوص الديناميكية (من الأرشيف أو من الموديل) تمر عبر :func:`esc` قبل
وضعها داخل Markdown، حتى لا يكسر أي نص غامض إرسال الرسالة.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

MAX_MESSAGE_CHARS = 3900
MAX_REPLY_CHARS = 12000
_FORBIDDEN = re.compile(r"([_*`\[])")


def esc(text: str) -> str:
    """يهرّب رموز Markdown في نص ديناميكي (نفس سلوك النسخة الحالية)."""
    return _FORBIDDEN.sub(r"\\\1", text or "")


def split_telegram_message(text: str, limit: int = MAX_MESSAGE_CHARS) -> List[str]:
    """يقسّم نصاً طويلاً إلى مقاطع لا تتجاوز حد تيليجرام (نفس السلوك الحالي)."""
    clean = (text or "").strip()
    if not clean:
        return ["لا توجد نتيجة لعرضها."]
    chunks: List[str] = []
    current = ""
    for paragraph in clean.split("\n\n"):
        candidate = (current + "\n\n" + paragraph) if current else paragraph
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        while len(paragraph) > limit:
            chunks.append(paragraph[:limit])
            paragraph = paragraph[limit:]
        current = paragraph
    if current:
        chunks.append(current)
    return chunks


def cap_reply(text: str, limit: int = MAX_REPLY_CHARS) -> str:
    """يحدّ الطول الكلي للرد قبل التقسيم، مع إشعار اختصار واضح."""
    clean = (text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 30].rstrip() + "\n\n… (تم اختصار الرد)"


def build_context_bundle_text(res: Dict[str, Any], max_chars: int = 4500) -> str:
    """يبني معطيات الأرشيف المرسلة للموديل بصيغة مضغوطة."""
    lines: List[str] = []
    if res.get("stats"):
        lines.append("إحصاءات الجداول والتصنيفات:")
        for tbl, total, groups in res["stats"]:
            grp_str = " | ".join(
                f"{col}: " + ", ".join(f"{v}={cnt}" for v, cnt in items)
                for col, items in groups.items()
            )
            lines.append(f"- الجدول [{tbl}]: الإجمالي={total}" + (f" ({grp_str})" if grp_str else ""))
    lines.append("\nالسجلات المرتبة (المصدر | التاريخ | التصنيف | النص):")
    used = sum(len(x) + 1 for x in lines)
    for idx, item in enumerate(res.get("context_bundle") or [], 1):
        nb = " [سياق مجاور]" if item.get("context_neighbor") else ""
        row = (
            f"{idx}. المصدر: {item['source']} | التاريخ: {item['date']} | "
            f"التصنيف: {item['category']}{nb}\n   النص: {item['text'][:500]}"
        )
        if used + len(row) + 2 > max_chars:
            break
        lines.append(row)
        used += len(row) + 2
    return "\n".join(lines).strip() or "لا توجد سجلات متاحة في الأرشيف."


def render_archive(res: Dict[str, Any], query: str) -> Tuple[str, bool]:
    """ينسّق نتيجة الأرشيف محلياً بدون أي ذكاء اصطناعي.

    يعيد ``(النص، هل يوجد محتوى مفيد؟)``.
    """
    out = [f"📁 **أولاً — الأرشيف المحلي:** {esc(query[:80])}"]
    if res["keywords"]:
        out.append("🔎 الكلمات الجذرية: " + esc(" ، ".join(res["keywords"])))

    if res["overview"] and res["stats"]:
        out.append("\n📊 **إحصائيات الأرشيف:**")
        for tbl, total, groups in res["stats"]:
            out.append(f"• {esc(tbl)}: {total}")
            for col, items in groups.items():
                out.append(
                    "   - " + esc(col) + ": " + "، ".join(f"{esc(str(v))} ({c})" for v, c in items)
                )
    if res["overview"] and res["backup"]:
        out.append("\n🗄 **آخر نسخة احتياطية مسجلة:**\n" + esc(res["backup"][:350]))

    hits = res["hits"]
    if hits:
        out.append(f"\n📄 **السجلات ({len(hits)}):**")
        for i, hit in enumerate(hits, 1):
            nb = " _(سياق مجاور)_" if hit.get("context_neighbor") else ""
            meta = f" — {esc(hit['source'])}" + (f" ({hit['date']})" if hit["date"] else "") + nb
            tag = f" [{esc(hit['tags'])}]" if hit["tags"] else ""
            text = hit["text"]
            if len(text) > 450:
                text = text[:450].rstrip() + "..."
            out.append(f"**{i}.**{meta}{tag}\n{esc(text)}\n")

    only_backup = bool(res["backup"]) and not hits and res["real"] == 0
    if only_backup:
        out.append(
            "\n⚠️ **المتاح للبوت حالياً هو إشعار النسخة الاحتياطية فقط، وليس البيانات نفسها.**\n"
            "الحل: أرسل ملف النسخة (.db أو .txt) إلى قناة الأرشيف ليستورده البوت تلقائياً، "
            "أو اجعل `ARCHIVE_DB_PATH` يشير إلى نفس ملف قاعدة السكرتير."
        )
    elif not hits and not res["stats"]:
        out.append("\n⚠️ **حالة الأرشيف:** لا توجد سجلات مطابقة لهذا الاستفهام في الأرشيف المحلي.")
    elif not hits and res["stats"]:
        out.append(
            "\n⚠️ **حالة الأرشيف:** الإحصاءات العامة متوفرة، لكن لا توجد سجلات نصية مطابقة للكلمات المحددة."
        )

    found = bool(hits) or only_backup or (res["overview"] and bool(res["stats"]))
    return "\n".join(out).strip(), found


PROVIDER_NAMES = {
    "google-news": "أخبار Google",
    "bing-web": "Bing",
    "bing-news": "أخبار Bing",
    "wikipedia": "ويكيبيديا",
    "gemini": "Gemini + Google Search",
}


def render_ext(ext: Dict[str, Any]) -> str:
    """ينسّق نتيجة البحث الخارجي ومصادره."""
    if not ext.get("ok"):
        return (
            "🌐 **ثانياً — البحث الخارجي:** تعذر إتمام البحث الخارجي ("
            + esc(ext.get("error") or "غير متاح")
            + ")."
        )
    provider = PROVIDER_NAMES.get(str(ext.get("provider") or ""), "")
    title = "🌐 **ثانياً — البحث الخارجي:**"
    if provider:
        title = f"🌐 **ثانياً — البحث الخارجي ({provider}):**"
    out = [title, esc((ext.get("text") or "")[:2600])]
    sources = ext.get("sources") or []
    if sources:
        out.append("\n🔗 **المصادر:**")
        for source in sources[:6]:
            out.append(f"• [{esc(source.get('title', 'مصدر'))}]({source.get('url', '')})")
    return "\n".join(out)


def render_analysis(analysis_text: str) -> str:
    """ينسّق القراءة التحليلية النهائية."""
    return (
        "🧠 **ثالثاً — القراءة التنفيذية والإحصائية والتحليلية:**\n"
        + esc((analysis_text or "")[:3200])
    )
