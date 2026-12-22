"""Daily job: refresh results, download next fixtures, predict, save and print.

usage:
  python scripts/daily.py                    # tomorrow's matches
  python scripts/daily.py --date 2026-12-23  # one chosen date
  python scripts/daily.py --days 2           # tomorrow and the day after
  python scripts/daily.py --no-refresh       # skip the results update

Steps:
  1. download the season file of each covered league and add new played
     matches to data/results.csv (state stays current, no duplicates)
  2. download next fixtures from football-data.co.uk fixtures.csv and from
     openfootball (full season schedule, see scripts/openfootball.py), then merge
  3. keep the wanted dates, then predict with artifacts/model.pkl
  4. write predictions/daily_<date>.csv and print a short summary
"""
import argparse
import io
import os
import pickle
import sys
import urllib.request
from datetime import date, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import model as M  # noqa: E402
import notify  # noqa: E402
import openfootball as ob  # noqa: E402

PICK_AR = {"H": "فوز الأرض", "D": "تعادل", "A": "فوز الضيف"}
COUNTRY_AR = {
    "England": "إنجلترا", "Germany": "ألمانيا", "Italy": "إيطاليا", "Spain": "إسبانيا",
    "France": "فرنسا", "Portugal": "البرتغال", "Netherlands": "هولندا",
    "Belgium": "بلجيكا", "Greece": "اليونان", "Turkey": "تركيا", "Scotland": "اسكتلندا",
}

BASE = "https://www.football-data.co.uk"
HEAD = {"User-Agent": "Mozilla/5.0"}
SEASON = "2627"
CODES = {
    "E0": "England-PL", "E1": "England-Champ", "E2": "England-L1", "E3": "England-L2",
    "EC": "England-NL", "D1": "Germany-BL", "D2": "Germany-BL2", "I1": "Italy-SA",
    "I2": "Italy-SB", "SP1": "Spain-LL", "SP2": "Spain-LL2", "F1": "France-L1",
    "F2": "France-L2", "P1": "Portugal-PL", "N1": "Netherlands-ED", "B1": "Belgium-PL",
    "G1": "Greece-SL", "T1": "Turkey-SL", "SC0": "Scotland-PR", "SC1": "Scotland-Champ",
    "SC2": "Scotland-L1", "SC3": "Scotland-L2",
}
COLS = ["league", "date", "home", "away", "hg", "ag", "hst", "ast", "hs", "as_"]
KEY = ["league", "date", "home", "away"]


def fetch(url):
    req = urllib.request.Request(url, headers=HEAD)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def read_csv_bytes(raw):
    return pd.read_csv(io.BytesIO(raw), encoding="utf-8-sig", low_memory=False)


def refresh_results(path):
    """Add new played matches from the season files. Never edits old rows."""
    old = pd.read_csv(path)
    old["date"] = pd.to_datetime(old["date"]).dt.strftime("%Y-%m-%d")
    have = set(zip(old.league, old.date, old.home, old.away))
    new = []
    for code, league in CODES.items():
        try:
            df = read_csv_bytes(fetch(f"{BASE}/mmz4281/{SEASON}/{code}.csv"))
        except Exception as e:  # a league can be missing or offline
            print(f"  skip {league}: {e}")
            continue
        if "FTHG" not in df.columns:
            continue
        df = df[df.FTHG.notna() & df.FTAG.notna()].copy()
        df["date"] = pd.to_datetime(df["Date"], dayfirst=True, errors="coerce").dt.strftime("%Y-%m-%d")
        df["league"] = league
        ren = {"HomeTeam": "home", "AwayTeam": "away", "FTHG": "hg", "FTAG": "ag",
               "HST": "hst", "AST": "ast", "HS": "hs", "AS": "as_"}
        df = df.rename(columns=ren)
        for c in ("hst", "ast", "hs", "as_"):
            if c not in df.columns:
                df[c] = np.nan
        df = df.dropna(subset=["date"])
        rows = df[COLS]
        rows = rows[[k not in have for k in zip(rows.league, rows.date, rows.home, rows.away)]]
        if len(rows):
            new.append(rows)
    if not new:
        print("results: no new matches")
        return old
    add = pd.concat(new, ignore_index=True)
    add = add.drop_duplicates(subset=KEY)
    out = pd.concat([old[COLS], add[COLS]], ignore_index=True)
    out = out.sort_values(["date", "league", "home"]).reset_index(drop=True)
    out.to_csv(path, index=False)
    print(f"results: added {len(add)} matches, total {len(out)}")
    return out


def fetch_fd_fixtures():
    """First source: football-data.co.uk fixtures.csv (can stop updating)."""
    fx = read_csv_bytes(fetch(f"{BASE}/fixtures.csv"))
    fx = fx.rename(columns={"Div": "code", "HomeTeam": "home", "AwayTeam": "away"})
    fx["league"] = fx.code.map(CODES)
    fx["date"] = pd.to_datetime(fx["Date"], dayfirst=True, errors="coerce")
    fx = fx.dropna(subset=["league", "date"])
    return fx[["league", "date", "home", "away"]].drop_duplicates()


def fetch_fixtures(start=None):
    """Both fixture sources, merged. One source down does not stop the job."""
    parts = []
    try:
        fx = fetch_fd_fixtures()
        print(f"source football-data: {len(fx)} matches")
        parts.append(fx)
    except Exception as e:
        print(f"source football-data failed: {e}")
    try:
        of = ob.fixtures(start or date.today(), quiet=True)
        print(f"source openfootball: {len(of)} matches")
        parts.append(of)
    except Exception as e:
        print(f"source openfootball failed: {e}")
    if not parts:
        return pd.DataFrame(columns=["league", "date", "home", "away"])
    fx = pd.concat(parts, ignore_index=True)
    fx["date"] = pd.to_datetime(fx["date"])
    return fx.drop_duplicates(subset=["league", "date", "home", "away"]).reset_index(drop=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="artifacts/model.pkl")
    ap.add_argument("--results", default="data/results.csv")
    ap.add_argument("--date", default="", help="YYYY-MM-DD, default tomorrow")
    ap.add_argument("--notify", action="store_true", help="send the result to Telegram")
    ap.add_argument("--days", type=int, default=1)
    ap.add_argument("--no-refresh", action="store_true")
    ap.add_argument("--outdir", default="predictions")
    a = ap.parse_args()

    start = date.fromisoformat(a.date.strip()) if a.date.strip() else date.today() + timedelta(days=1)
    days = {start + timedelta(days=i) for i in range(a.days)}
    print(f"job for: {', '.join(sorted(d.isoformat() for d in days))}")

    res = refresh_results(a.results) if not a.no_refresh else pd.read_csv(a.results)

    with open(a.model, "rb") as f:
        art = pickle.load(f)
    w = art["blend_w_lgbm"]

    fix = fetch_fixtures(start=start)
    if fix.empty:
        print("fixtures: the download is empty (site offline or no next matches)")
        return
    keep = fix.league.isin(art["leagues"])
    dropped = fix[~keep]
    fix = fix[keep]
    out_rows = fix[fix.date.dt.date.isin(days)]
    if out_rows.empty:
        upcoming = fix[fix.date >= pd.Timestamp(start)]
        if upcoming.empty:
            print("fixtures: no match on the wanted dates and none later in the file")
            if a.notify:
                notify.send("توقعات 1X2: لا مباريات في الجدول للتاريخ المطلوب حتى الآن.")
            return
        nd = upcoming.date.min()
        out_rows = upcoming[upcoming.date == nd]
        print(f"note: nothing on the wanted dates; using the next date in the file: {nd.date()}")
    if len(dropped):
        print(f"note: {len(dropped)} matches ignored (league not in model)")
    fix = out_rows
    print(f"fixtures: {len(fix)} matches")

    rows = M.prepare(pd.concat([res[COLS],
                                fix.assign(hg=np.nan, ag=np.nan, hst=np.nan, ast=np.nan,
                                           hs=np.nan, as_=np.nan)], ignore_index=True))
    feat = M.build_features(rows, **art["params"])
    f = feat[rows.hg.isna().to_numpy().copy()].copy()
    f["lg_id"] = f.league.map(art["code"])
    P_lgb = art["booster"].predict(f[art["features"] + ["lg_id"]].to_numpy(float))
    P_kal = f[["p_kal_h", "p_kal_d", "p_kal_a"]].to_numpy()
    P = M.blend(P_lgb, P_kal, w)

    names = M.LABELS
    out = f[KEY].copy()
    parts = out.league.str.split("-", n=1, expand=True)
    out["country"] = parts[0]
    out["country_ar"] = out.country.map(COUNTRY_AR).fillna(out.country)
    out["competition"] = parts[1].fillna("")
    out["date"] = out.date.dt.strftime("%Y-%m-%d")
    out["p_home"], out["p_draw"], out["p_away"] = (P[:, 0].round(4), P[:, 1].round(4), P[:, 2].round(4))
    out["odds_home"] = (1.0 / np.clip(P[:, 0], 1e-6, None)).round(2)
    out["odds_draw"] = (1.0 / np.clip(P[:, 1], 1e-6, None)).round(2)
    out["odds_away"] = (1.0 / np.clip(P[:, 2], 1e-6, None)).round(2)
    out["pick"] = names[P.argmax(1)]
    out["p_pick"] = P.max(1).round(4)
    out["edge"] = (out.p_pick >= 0.54) & (out.p_pick <= 0.56)
    out = out[["league", "country", "country_ar", "competition", "date", "home", "away",
               "p_home", "p_draw", "p_away", "odds_home", "odds_draw", "odds_away",
               "pick", "p_pick", "edge"]]
    out = out.sort_values(["date", "country", "competition", "home"]).reset_index(drop=True)

    os.makedirs(a.outdir, exist_ok=True)
    tag = "_".join(sorted(d.isoformat() for d in days))
    path = os.path.join(a.outdir, f"daily_{tag}.csv")
    out.to_csv(path, index=False)

    known = set(zip(res.league, res.home)) | set(zip(res.league, res.away))
    fresh = [f"{r.home} / {r.away}" for r in out.itertuples()
             if (r.league, r.home) not in known or (r.league, r.away) not in known]
    if fresh:
        print(f"note: {len(fresh)} matches use a team with no history: {fresh[:5]}")

    print(out.to_string(index=False))
    print(f"\nwrote {path}  |  matches={len(out)}  "
          f"|  in 0.54-0.56 band: {int(out.edge.sum())}")

    if a.notify:
        lines = [f"توقعات 1X2 لمباريات {tag}", f"عدد المباريات: {len(out)}", ""]
        for r in out.itertuples():
            mark = " ⭐" if r.edge else ""
            pick_odds = {"H": r.odds_home, "D": r.odds_draw, "A": r.odds_away}.get(r.pick, "-")
            lines.append(f"• {r.country_ar} · {r.competition}: {r.home} × {r.away}")
            lines.append(
                f"   1 {r.odds_home} · X {r.odds_draw} · 2 {r.odds_away} → "
                f"{PICK_AR.get(r.pick, r.pick)} {pick_odds}{mark}"
            )
        lines.append("")
        lines.append("1 = فوز الأرض · X = تعادل · 2 = فوز الضيف")
        lines.append("الأرقام = الأودز العادل (1 ÷ الاحتمال)")
        lines.append("⭐ = الاحتمال بين 54% و56%")
        notify.send("\n".join(lines))


if __name__ == "__main__":
    main()
