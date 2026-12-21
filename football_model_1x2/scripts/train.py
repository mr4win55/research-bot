"""Train the 1X2 model and save one artifact file.

usage:
  python scripts/train.py --results data/results.csv --cutoff 2026-07-01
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
    ap.add_argument("--rounds", type=int, default=100)
    ap.add_argument("--out", default="artifacts/model.pkl")
    a = ap.parse_args()

    df = M.prepare(pd.read_csv(a.results))
    if a.cutoff:
        df = df[df.date < pd.Timestamp(a.cutoff)]
    df = df.dropna(subset=["hg", "ag"]).reset_index(drop=True)
    print(f"played matches for training: {len(df)}")

    feat = M.build_features(df)
    leagues = sorted(df.league.unique())
    code = {lg: i for i, lg in enumerate(leagues)}
    feat["lg_id"] = feat.league.map(code).astype(int)

    ftr = (df["ftr"] if "ftr" in df.columns else
           pd.Series(np.where(df.hg > df.ag, "H", np.where(df.hg < df.ag, "A", "D"))))
    ok = feat[M.FEATURES].notna().all(axis=1).to_numpy()
    X = feat.loc[ok, M.FEATURES + ["lg_id"]].to_numpy(float)
    y = M.result_codes(ftr[ok])
    print(f"training rows: {len(X)}, leagues: {len(leagues)}")

    params = dict(objective="multiclass", num_class=3, learning_rate=0.03,
                  num_leaves=16, min_data_in_leaf=100, feature_fraction=0.8,
                  bagging_fraction=0.8, bagging_freq=1, lambda_l2=5.0,
                  verbose=-1, seed=7, num_threads=2)
    booster = lgb.train(params, lgb.Dataset(X, label=y), num_boost_round=a.rounds)

    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "wb") as f:
        pickle.dump({"booster": booster, "leagues": leagues, "code": code,
                     "features": M.FEATURES, "params": dict(q=M.Q, r=M.R, hadv=M.HADV,
                                                            elo_k=M.ELO_K, elo_hadv=M.ELO_HADV),
                     "blend_w_lgbm": M.BLEND_W_LGBM}, f)
    print(f"saved {a.out}  (rounds={a.rounds})")


if __name__ == "__main__":
    main()
