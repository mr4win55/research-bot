"""Train the 1X2 model and save one artifact file.

usage:
  python scripts/train.py --results data/results.csv --cutoff 2026-07-01

The last 15% of the training rows (by date) are used for early stopping and
for picking the Kalman/LightGBM blend weight. They are never used for fitting.
"""
import argparse
import os
import pickle
import sys

import lightgbm as lgb
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import model as M  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="data/results.csv")
    ap.add_argument("--cutoff", default=None, help="train only on matches before this date")
    ap.add_argument("--holdout", type=float, default=0.15, help="share of latest rows for early stopping")
    ap.add_argument("--out", default="artifacts/model.pkl")
    a = ap.parse_args()

    df = M.prepare(pd.read_csv(a.results))
    if a.cutoff:
        df = df[df.date < pd.Timestamp(a.cutoff)]
    df = df.dropna(subset=["hg", "ag"]).reset_index(drop=True)
    print(f"played matches for training: {len(df)}  leagues: {df.league.nunique()}")

    feat = M.build_features(df)
    leagues = sorted(df.league.unique())
    code = {lg: i for i, lg in enumerate(leagues)}
    feat["lg_id"] = feat.league.map(code).astype(int)

    ftr = (df["ftr"] if "ftr" in df.columns else
           pd.Series(np.where(df.hg > df.ag, "H", np.where(df.hg < df.ag, "A", "D"))))
    # shots are missing in some old seasons; LightGBM handles NaN, so only
    # require the core features here
    shots = ["sot_h", "sot_a", "sotga_h", "sotga_a", "sh_h", "sh_a"]
    need = [f for f in M.FEATURES if f not in shots]
    ok = feat[need].notna().all(axis=1).to_numpy()
    use = M.FEATURES + ["lg_id"]
    X = feat.loc[ok, use].to_numpy(float)
    y = M.result_codes(ftr[ok])

    n = len(X)
    cut = int(n * (1 - a.holdout))
    Xtr, ytr, Xva, yva = X[:cut], y[:cut], X[cut:], y[cut:]
    print(f"train rows: {len(Xtr)}  holdout rows: {len(Xva)}")

    params = dict(objective="multiclass", num_class=3, learning_rate=0.02, num_leaves=31,
                  min_data_in_leaf=60, feature_fraction=0.6, bagging_fraction=0.8,
                  bagging_freq=1, lambda_l2=5.0, verbose=-1, seed=7, num_threads=2)
    dtr = lgb.Dataset(Xtr, label=ytr)
    booster = lgb.train(params, dtr, num_boost_round=3000,
                        valid_sets=[lgb.Dataset(Xva, label=yva, reference=dtr)],
                        callbacks=[lgb.early_stopping(120, verbose=False)])
    print(f"best_iter: {booster.best_iteration}")

    # blend weight: pick on the holdout
    fva = feat.loc[ok].iloc[cut:]
    Kva = fva[["p_kal_h", "p_kal_d", "p_kal_a"]].to_numpy()
    Pva = booster.predict(Xva)
    best = (9e9, M.BLEND_W_LGBM)
    for w in np.linspace(0, 1, 21):
        s = M.score(M.blend(Pva, Kva, w), yva)["logloss"]
        if s < best[0]:
            best = (s, w)
    w = float(best[1])
    print(f"blend weight LightGBM={w:.2f}  holdout logloss={best[0]:.4f}  "
          f"holdout acc={M.score(M.blend(Pva, Kva, w), yva)['acc']:.3f}")

    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "wb") as f:
        pickle.dump({"booster": booster, "leagues": leagues, "code": code,
                     "features": M.FEATURES,
                     "params": dict(q=M.Q, r=M.R, hadv=M.HADV,
                                    elo_k=M.ELO_K, elo_hadv=M.ELO_HADV),
                     "blend_w_lgbm": w}, f)
    print(f"saved {a.out}")


if __name__ == "__main__":
    main()
