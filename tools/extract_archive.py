#!/usr/bin/env python3
"""استخراج التذاكر من أرشيف SQLite إلى CSV مرتب.

الاستخدام:
    python tools/extract_archive.py /path/to/archive.db [output.csv]

يقرأ رسائل الأرشيف، يستخرج التذاكر، يدمج المكرّرات، ويكتب CSV
مرتّباً بالتاريخ/الوقت. يطبع تقريراً (عدد، غير معروفة، ناقصة).
"""
from __future__ import annotations

import csv
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.config import Settings
from app.matches.service import TicketService
from app.matches.store import MatchStore


def main() -> int:
    if len(sys.argv) < 2:
        print("الاستخدام: extract_archive.py ARCHIVE.db [OUTPUT.csv]", file=sys.stderr)
        return 2
    archive = sys.argv[1]
    output = sys.argv[2] if len(sys.argv) > 2 else "tickets.csv"

    os.environ.setdefault("ARCHIVE_DB_PATH", archive)
    os.environ.setdefault("BACKUP_DB_PATH", "")
    os.environ.setdefault("BOT_STATE_DB", os.path.join(tempfile.gettempdir(), "extract_state.db"))

    from app.config import load_settings
    settings = load_settings()

    store = MatchStore(settings)
    try:
        service = TicketService(settings, store)
        result = service.refresh()
        rows = store.rows("", include_shown=True)
        # write CSV
        columns = ["date", "time", "country", "league", "home", "away",
                   "market", "pick", "odds", "confidence", "channel"]
        with open(output, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow(r)
        # report
        unknown = set()
        from app.matches.teams import canonical_team
        for r in rows:
            if not canonical_team(r.get("home", ""))[1]:
                unknown.add(r.get("home", ""))
            if not canonical_team(r.get("away", ""))[1]:
                unknown.add(r.get("away", ""))
        missing = sum(1 for r in rows if not (r.get("pick") or "").strip() or not (r.get("odds") or "").strip())
        print(f"رسائل: {result.get('messages', 0)}")
        print(f"مستخرجة: {result.get('parsed', 0)}")
        print(f"جديدة: {result.get('new', 0)}")
        print(f"مدمجة: {result.get('merged', 0)}")
        print(f"مجمّعة: {result.get('collapsed', 0)}")
        print(f"صفوف نهائية: {len(rows)}")
        print(f"صفوف ناقصة (pick/odds): {missing}")
        print(f"فرق غير معروفة ({len(unknown)}): {sorted(unknown)}")
        print(f"CSV: {output}")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PY