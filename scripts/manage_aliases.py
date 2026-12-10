#!/usr/bin/env python3
"""إدارة جدول الأسماء المستعارة (فرق/دوريات/بلدان) بلا تعديل كود.

المصدر الدائم هو ``app/matches/data/aliases.json`` (يُحرَّر ويُنشر مع الكود).
هذا السكربت يكتب تجاوزات في جدول ``aliases`` داخل ``matches.db``، وهي تسبق
البذرة وتُحفظ مع النسخة الاحتياطية.

    python scripts/manage_aliases.py list
    python scripts/manage_aliases.py add --kind team --alias "ريال" --canonical "Real Madrid"
    python scripts/manage_aliases.py check "ريال مدريد"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import load_settings  # noqa: E402
from app.matches import aliases as alias_table  # noqa: E402
from app.matches.store import MatchStore  # noqa: E402
from app.matches.teams import canonical_league, canonical_team  # noqa: E402


def _store(db_path: str) -> MatchStore:
    """يفتح قاعدة التذاكر في مسار صريح."""
    base = load_settings({})
    settings = base.replace(state_db_path=db_path or base.state_db_path)
    return MatchStore(settings)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="إدارة أسماء الفرق والدوريات المستعارة.")
    parser.add_argument("--db", default="matches.db", help="مسار matches.db")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="اعرض تجاوزات القاعدة")

    add = sub.add_parser("add", help="أضف أو عدّل اسماً")
    add.add_argument("--kind", default="team", choices=list(alias_table.KINDS))
    add.add_argument("--alias", required=True, help="الاسم كما يظهر في القنوات")
    add.add_argument("--canonical", required=True, help="الاسم المعروض الموحّد")
    add.add_argument("--id", default="", help="معرّف ثابت (اختياري)")

    check = sub.add_parser("check", help="اختبر توحيد اسم")
    check.add_argument("name")

    args = parser.parse_args(argv)
    store = _store(args.db)
    try:
        if args.command == "add":
            key = store.set_alias(args.kind, args.alias, args.canonical, args.id)
            print(f"محفوظ: {args.kind} «{args.alias}» ← «{args.canonical}» (key={key})")
            return 0
        if args.command == "check":
            print("فريق:", canonical_team(args.name))
            print("دوري:", canonical_league(args.name))
            return 0
        rows = store.alias_rows()
        if not rows:
            print("لا توجد تجاوزات في القاعدة. البذرة في app/matches/data/aliases.json.")
            return 0
        for row in rows:
            print(f"{row['kind']:<8} {row['alias']:<28} ← {row['canonical']} ({row['canonical_id']})")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
