"""Serie A only: predict a range of matches, then score them against results.

State is rebuilt walk-forward from Serie A history, so each match is predicted
with the data known before it. No match uses its own result.

usage:
  python scripts/serie_a.py --from 2026-08-01 --to 2026-12-14
  python scripts/serie_a.py --fixtures data/serie_a_fixtures.csv

Options:
  --from/--to   date range of played matches to predict and score
  --fixtures    extra file (league,date,home,away) of matches not yet played
  --model       model file, default artifacts/model.pkl
  --out         output file, default serie_a_predictions.csv
"""
import argparse
import os
import pickle
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import model as M  # noqa: E402

LEAGUE = "Italy-SA"
KEY = ["league", "date", "home", "away"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="artifacts/model.pkl")
    ap.add_argument("--results", default="data/results.csv")
    ap.add_argument("--from", dest="start", default=None)
    ap.add_argument("--to", dest="end", default=None)
    ap.add_argument("--fixtures", default=None)
    ap.add_argument("--out", default="serie_a_predictions.csv")
    a = ap.parse_args()

    with open(a.model, "rb") as f:
        art = pickle.load(f)
    w = art["blend_w_lgbm"]

    res = M.prepare(pd.read_csv(a.results))
    res = res[res.league == LEAGUE].reset_index(drop=True)
    truth = res.dropna(subset=["hg", "ag"])[KEY + ["hg", "ag"]].copy()

    # Walk the whole Serie A history once. build_features writes features from
    # the state before a match and only then updates it, so a played match never
    # sees its own result. Played rows are kept as they are (no duplicate rows).
    extra = None
    if a.fixtures:
        extra = M.prepare(pd.read_csv(a.fixtures))
        extra = extra[extra.league == LEAGUE][KEY].assign(hg=np.nan, ag=np.nan)
    rows = pd.concat([res[KEY + ["hg", "ag"]], extra] if extra is not None else [res[KEY + ["hg", "ag"]]],
                     ignore_index=True)
    rows = M.prepare(rows)
    feat = M.build_features(rows, **art["params"])

    want = rows.hg.isna().to_numpy().copy()
    if a.start:
        want |= (rows.date >= pd.Timestamp(a.start)).to_numpy()
    if a.end:
        want &= (rows.date <= pd.Timestamp(a.end)).to_numpy() | rows.hg.isna().to_numpy()
    if not (a.start or a.end or a.fixtures):
        raise SystemExit("give --from/--to, or --fixtures")
    f = feat[want].copy()
    if f.empty:
        raise SystemExit("no matches in this range")

    f["lg_id"] = art["code"][LEAGUE]
    P_lgb = art["booster"].predict(f[art["features"] + ["lg_id"]].to_numpy(float))
    P_kal = f[["p_kal_h", "p_kal_d", "p_kal_a"]].to_numpy()
    P = M.blend(P_lgb, P_kal, w)

    names = M.LABELS
    out = f[KEY].copy()
    out["date"] = out.date.dt.strftime("%Y-%m-%d")
    out["p_home"], out["p_draw"], out["p_away"] = (P[:, 0].round(4), P[:, 1].round(4), P[:, 2].round(4))
    out["pick"] = names[P.argmax(1)]
    out["p_pick"] = P.max(1).round(4)
    out["edge"] = (out.p_pick >= 0.54) & (out.p_pick <= 0.56)
    t = truth.copy()
    t["date"] = t.date.dt.strftime("%Y-%m-%d")
    out = out.merge(t[KEY + ["hg", "ag"]], on=KEY, how="left")
    played = out.hg.notna()
    out["actual"] = np.where(played, np.where(out.hg > out.ag, "H", np.where(out.hg < out.ag, "A", "D")), "")
    out["hit"] = np.where(played, out.pick == out.actual, "")
    out = out.sort_values(["date", "home"]).reset_index(drop=True)
    out.to_csv(a.out, index=False)
    print(out.to_string(index=False))

    s = out[played]
    if len(s):
        y = s.actual.map({"H": 0, "D": 1, "A": 2}).to_numpy()
        P = s[["p_home", "p_draw", "p_away"]].to_numpy(float)
        ll = -np.log(np.clip(P[np.arange(len(y)), y], 1e-12, 1)).mean()
        hits = (s.pick == s.actual)
        print(f"\nplayed: {len(s)}  acc={hits.mean():.3f}  log-loss={ll:.4f}")
        e = s[s.edge]
        if len(e):
            print(f"  pick p 0.54-0.56: n={len(e)} acc={(e.pick == e.actual).mean():.3f}")
        print("  by month:")
        s = s.assign(month=s.date.str[:7])
        for mth, g in s.groupby("month"):
            print(f"    {mth}: n={len(g):3d} acc={(g.pick == g.actual).mean():.3f}")
    print(f"\nwrote {a.out}")


if __name__ == "__main__":
    main()
