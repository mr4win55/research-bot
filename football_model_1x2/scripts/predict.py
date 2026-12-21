"""Predict 1X2 probabilities for fixtures, from the latest saved model.

usage:
  python scripts/predict.py --results data/results.csv --fixtures data/fixtures.csv

The results file must hold every played match up to today (state is rebuilt
from it), and the fixtures file must have the same league and team names.
"""
import argparse
import os
import pickle
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import model as M  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="artifacts/model.pkl")
    ap.add_argument("--results", default="data/results.csv")
    ap.add_argument("--fixtures", default="data/fixtures.csv")
    ap.add_argument("--out", default="predictions.csv")
    ap.add_argument("--w", type=float, default=None, help="LightGBM weight, default from model")
    a = ap.parse_args()

    with open(a.model, "rb") as f:
        art = pickle.load(f)
    w = art["blend_w_lgbm"] if a.w is None else a.w

    res = M.prepare(pd.read_csv(a.results))
    fix = M.prepare(pd.read_csv(a.fixtures))
    fix["hg"] = np.nan
    fix["ag"] = np.nan
    unknown = sorted(set(fix.league) - set(art["code"]))
    if unknown:
        raise SystemExit(f"unknown league in fixtures: {unknown}\n"
                         f"allowed: {art['leagues']}")

    allrows = pd.concat([res[["league", "date", "home", "away", "hg", "ag"]],
                         fix[["league", "date", "home", "away", "hg", "ag"]]],
                        ignore_index=True)
    allrows = M.prepare(allrows)
    feat = M.build_features(allrows, **art["params"])
    is_fix = allrows.hg.isna().to_numpy()
    f = feat[is_fix].copy()
    if f.empty:
        raise SystemExit("no fixtures found (rows without hg/ag)")

    f["lg_id"] = f.league.map(art["code"])
    P_lgb = art["booster"].predict(f[art["features"] + ["lg_id"]].to_numpy(float))
    P_kal = f[["p_kal_h", "p_kal_d", "p_kal_a"]].to_numpy()
    P = M.blend(P_lgb, P_kal, w)

    names = M.LABELS
    out = f[["league", "date", "home", "away"]].copy()
    out["p_home"], out["p_draw"], out["p_away"] = P[:, 0].round(4), P[:, 1].round(4), P[:, 2].round(4)
    out["pick"] = names[P.argmax(1)]
    out["p_pick"] = P.max(1).round(4)
    out["date"] = out.date.dt.strftime("%Y-%m-%d")
    out = out.sort_values(["date", "league", "home"]).reset_index(drop=True)
    out.to_csv(a.out, index=False)

    fix_keys = set(zip(f.league, f.home, f.away))
    known = set(zip(res.league, res.home, res.away))
    new = fix_keys - known
    if new:
        print(f"note: {len(new)} fixture rows use a team with no match history "
              f"(default rating used)")

    print(out.to_string(index=False))
    print(f"\nwrote {a.out}  |  blend weight LightGBM={w:.2f}, Kalman={1 - w:.2f}  "
          f"|  fixtures={len(out)}")


if __name__ == "__main__":
    main()
