"""Score saved predictions against real results (after the matches are played).

usage:
  python scripts/evaluate.py --pred predictions.csv --results data/results.csv
"""
import argparse

import numpy as np
import pandas as pd

KEY = ["league", "date", "home", "away"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pred", default="predictions.csv")
    ap.add_argument("--results", default="data/results.csv")
    a = ap.parse_args()

    p = pd.read_csv(a.pred)
    r = pd.read_csv(a.results).dropna(subset=["hg", "ag"])
    m = p.merge(r[KEY + ["hg", "ag"]], on=KEY, how="inner")
    if m.empty:
        raise SystemExit("no played matches match these predictions yet")
    m["actual"] = np.where(m.hg > m.ag, "H", np.where(m.hg < m.ag, "A", "D"))
    m["hit"] = m["pick"] == m.actual

    y = m.actual.map({"H": 0, "D": 1, "A": 2}).to_numpy()
    P = m[["p_home", "p_draw", "p_away"]].to_numpy(float)
    ll = -np.log(np.clip(P[np.arange(len(y)), y], 1e-12, 1)).mean()
    print(f"played rows: {len(m)}  acc={m.hit.mean():.3f}  log-loss={ll:.4f}")
    for lo, hi in [(0, 0.50), (0.50, 0.56), (0.56, 0.65), (0.65, 1.01)]:
        s = m[(m.p_pick >= lo) & (m.p_pick < hi)]
        if len(s):
            print(f"  pick p {lo:.2f}-{hi:.2f}: n={len(s):3d} acc={s.hit.mean():.3f}")


if __name__ == "__main__":
    main()
