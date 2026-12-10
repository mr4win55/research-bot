#!/usr/bin/env python3
"""تشخيص: يعرض آخر N تذكرة مرتبة + تقرير اكتمال الحقول."""
from __future__ import annotations

import csv
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 4
    csv_path = sys.argv[2] if len(sys.argv) > 2 else "/tmp/out.csv"
    if not os.path.exists(csv_path):
        os.system(f"cd {ROOT} && .venv/bin/python tools/extract_archive.py /tmp/archive.db {csv_path}")
    rows = list(csv.DictReader(open(csv_path, encoding="utf-8-sig")))
    print(f"الإجمالي: {len(rows)} تذكرة\n")
    print(f"--- آخر {n} ---")
    for r in rows[-n:]:
        print(f"{r['date']} {r['time'] or '--:--'} | {r['home']} vs {r['away']}")
        print(f"   pick={r['pick']}  odds={r['odds']}  market={r['market']}")
        print(f"   league={r['league'] or '(فارغ)'}  country={r['country'] or '(فارغ)'}  conf={r['confidence']}")
        print(f"   channels={r['channel'][:60]}")
        print()
    print("--- اكتمال الحقول ---")
    fields = ["date","time","country","league","home","away","market","pick","odds"]
    for f in fields:
        missing = sum(1 for r in rows if not (r.get(f) or "").strip())
        print(f"  {f}: {len(rows)-missing}/{len(rows)} (ناقص {missing})")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
PY