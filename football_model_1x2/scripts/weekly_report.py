"""Weekly report: compare saved predictions with the published results.

Reads every file predictions/daily_<date>.csv, joins it with the played matches
in data/results.csv and reports the real accuracy. Sends the report to Telegram
with --notify.

usage:
  python scripts/weekly_report.py                # matches of the last 7 days
  python scripts/weekly_report.py --days 14      # a longer window
  python scripts/weekly_report.py --notify       # send to Telegram
  python scripts/weekly_report.py --no-refresh   # skip the results update
"""
import argparse
import glob
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import notify  # noqa: E402
from daily import refresh_results  # noqa: E402

PICK_AR = {"H": "فوز الأرض", "D": "تعادل", "A": "فوز الضيف"}
KEY = ["league", "date", "home", "away"]


def load_predictions(preddir):
    """All saved daily files, one row per match (the newest file wins)."""
    files = sorted(glob.glob(os.path.join(preddir, "daily_*.csv")))
    parts = []
    for f in files:
        try:
            df = pd.read_csv(f)
        except Exception as e:
            print(f"  skip {f}: {e}")
            continue
        if not set(KEY + ["pick", "p_pick"]).issubset(df.columns):
            print(f"  skip {f}: missing columns")
            continue
        parts.append(df[KEY + ["p_home", "p_draw", "p_away", "pick", "p_pick"]])
    if not parts:
        return None, files
    out = pd.concat(parts, ignore_index=True).drop_duplicates(subset=KEY, keep="last")
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    return out, files


def score(m):
    """Add the real result and the hit flag."""
    m = m.copy()
    m["actual"] = np.where(m.hg > m.ag, "H", np.where(m.hg < m.ag, "A", "D"))
    m["hit"] = m["pick"] == m["actual"]
    return m


def log_loss(m):
    if m.empty:
        return float("nan")
    y = m.actual.map({"H": 0, "D": 1, "A": 2}).to_numpy()
    P = m[["p_home", "p_draw", "p_away"]].to_numpy(float)
    return float(-np.log(np.clip(P[np.arange(len(y)), y], 1e-12, 1)).mean())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--preddir", default="predictions")
    ap.add_argument("--results", default="data/results.csv")
    ap.add_argument("--days", type=int, default=7, help="window in days, default 7")
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--no-refresh", action="store_true")
    a = ap.parse_args()

    res = refresh_results(a.results) if not a.no_refresh else pd.read_csv(a.results)
    res = res.dropna(subset=["hg", "ag"]).copy()
    res["date"] = pd.to_datetime(res["date"]).dt.strftime("%Y-%m-%d")

    pred, files = load_predictions(a.preddir)
    if pred is None:
        msg = ("تقرير الأسبوع: لا توجد توقعات محفوظة بعد في مجلد predictions، "
               "لذلك لا توجد دقة حقيقية أقيسها.")
        print(msg)
        if a.notify:
            notify.send(msg)
        return

    m = score(pred.merge(res[KEY + ["hg", "ag"]], on=KEY, how="inner"))
    start = (pd.Timestamp.today().normalize() - pd.Timedelta(days=a.days)).strftime("%Y-%m-%d")
    week = m[m.date >= start]

    print(f"prediction files: {len(files)}  |  saved rows: {len(pred)}  |  "
          f"played and matched: {len(m)}  |  in the last {a.days} days: {len(week)}")
    for label, part in (("window", week), ("all matched", m)):
        if len(part):
            print(f"{label}: n={len(part)} acc={part.hit.mean():.3f} log-loss={log_loss(part):.4f}")

    lines = [f"تقرير توقعات 1X2 — آخر {a.days} أيام", ""]
    if len(week):
        lines.append(f"المباريات المنتهية: {len(week)}")
        lines.append(f"التوقعات الصحيحة: {int(week.hit.sum())}")
        lines.append(f"الدقة الحقيقية: {week.hit.mean() * 100:.1f}%")
        lines.append(f"مقياس الخطأ (log-loss): {log_loss(week):.4f}")
        hit = week[week.hit]
        miss = week[~week.hit]
        if len(hit):
            lines.append("")
            lines.append("توقعات صحيحة:")
            for r in hit.head(10).itertuples():
                lines.append(f"  {r.home} ضد {r.away}: {PICK_AR.get(r.pick, r.pick)}")
        if len(miss):
            lines.append("")
            lines.append("توقعات خاطئة:")
            for r in miss.head(10).itertuples():
                lines.append(f"  {r.home} ضد {r.away}: {PICK_AR.get(r.pick, r.pick)} "
                             f"— النتيجة {PICK_AR[r.actual]}")
    else:
        lines.append("لا توجد نتائج منشورة بعد لمباريات هذه الفترة.")
    if len(m):
        lines.append("")
        lines.append("المجموع منذ بداية الحفظ:")
        lines.append(f"المباريات: {len(m)} — الدقة: {m.hit.mean() * 100:.1f}% "
                     f"— log-loss: {log_loss(m):.4f}")
    lines.append("")
    lines.append("الدقة = نسبة المباريات التي طابق فيها أعلى احتمال 1X2 النتيجة النهائية.")

    text = "\n".join(lines)
    print("\n" + text)
    if a.notify:
        notify.send(text)


if __name__ == "__main__":
    main()
