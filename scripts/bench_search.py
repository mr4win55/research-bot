"""مقياس أداء البحث: المسح الكامل (قبل) مقابل فهرس FTS5 (بعد).

يبني أرشيفاً اصطناعياً، ثم يقيس زمن الاستعلام المتوسط لكل مسار.

    python scripts/bench_search.py --rows 20000 --runs 5
"""

from __future__ import annotations

import argparse
import os
import random
import sqlite3
import statistics
import sys
import tempfile
import time
from typing import Callable, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.archive.reader import ArchiveReader  # noqa: E402
from app.config import load_settings  # noqa: E402

WORDS = [
    "مياه",
    "كهرباء",
    "شبكة",
    "صيانة",
    "فاتورة",
    "اجتماع",
    "تقرير",
    "عقد",
    "مشروع",
    "حي",
    "النرجس",
    "وزارة",
    "ميزانية",
    "طلب",
    "موافقة",
    "زيارة",
    "مكالمة",
    "ملاحظة",
    "خطاب",
    "مرفق",
]


def build_archive(path: str, rows: int) -> None:
    """ينشئ قاعدة أرشيف اصطناعية بعدد صفوف معلوم."""
    rng = random.Random(7)
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL, "
        "category TEXT, created_at INTEGER)"
    )
    conn.execute(
        "CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, body TEXT, "
        "created_at INTEGER)"
    )
    batch = []
    for index in range(rows):
        sentence = " ".join(rng.choice(WORDS) for _ in range(12))
        batch.append((f"سجل {index}: {sentence}", rng.choice(["عام", "إداري", "مالي"]), 1700000000 + index))
    conn.executemany("INSERT INTO messages (content, category, created_at) VALUES (?,?,?)", batch)
    conn.executemany(
        "INSERT INTO notes (title, body, created_at) VALUES (?,?,?)",
        [(f"ملاحظة {i}", " ".join(rng.choice(WORDS) for _ in range(8)), 1700000000 + i) for i in range(rows // 4)],
    )
    conn.commit()
    conn.close()


def measure(label: str, query: str, func: Callable[[], object], runs: int) -> float:
    """يقيس متوسط الزمن بالمللي ثانية ويعيده."""
    func()  # تسخين
    samples: List[float] = []
    for _ in range(runs):
        started = time.perf_counter()
        func()
        samples.append((time.perf_counter() - started) * 1000)
    mean = statistics.mean(samples)
    print(f"  {label:<22} {mean:8.2f} ms   (وسيط {statistics.median(samples):6.2f} ms)")
    return mean


def main() -> int:
    parser = argparse.ArgumentParser(description="مقياس أداء بحث الأرشيف")
    parser.add_argument("--rows", type=int, default=20000, help="عدد صفوف الجدول الرئيسي")
    parser.add_argument("--runs", type=int, default=5, help="عدد التكرارات لكل قياس")
    parser.add_argument("--query", default="مياه الشبكة صيانة", help="استعلام القياس")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "secretary.db")
        print(f"بناء أرشيف اصطناعي: {args.rows} صفاً في messages و{args.rows // 4} في notes …")
        build_archive(db_path, args.rows)
        settings = load_settings({}).replace(
            archive_db_path=db_path,
            archive_txt_path=os.path.join(tmp, "missing.txt"),
            state_db_path=os.path.join(tmp, "bot_state.db"),
            import_dir=os.path.join(tmp, "import"),
            use_cf_format=False,
        )
        reader = ArchiveReader(settings)

        started = time.perf_counter()
        stats = reader.warm_index()
        build_ms = (time.perf_counter() - started) * 1000
        print(
            f"بناء فهرس FTS5 مرة واحدة: {build_ms:.0f} ms "
            f"({stats.indexed_docs} سجلاً من {stats.indexed_sources} مصدر)\n"
        )

        print(f"الاستعلام: «{args.query}»")
        scan_ms = measure("قبل (مسح كامل)", args.query, lambda: reader._search_scan(*_parse(args.query)), args.runs)
        fts_ms = measure("بعد (FTS5)", args.query, lambda: reader._search_index(*_parse(args.query), [db_path]), args.runs)

        highlight = reader.search(args.query)
        print(
            f"\nنتائج FTS: {len(highlight['hits'])} سجل، الوضع={highlight['mode']}, "
            f"عدد السجلات المفهرسة={reader.index.doc_count()}"
        )
        if fts_ms > 0:
            print(f"التسريع: {scan_ms / fts_ms:.1f}× أسرع في البحث")
    return 0


def _parse(query: str):
    """يحضّر وسائط دوال البحث الداخلية للقياس."""
    from app.text import parse_query

    keywords, overview, wants_ai = parse_query(query)
    return keywords, overview, wants_ai, 12


if __name__ == "__main__":
    raise SystemExit(main())
