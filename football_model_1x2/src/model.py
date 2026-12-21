"""Kalman (state space) + LightGBM blend for 1X2 football probabilities.

Two Kalman states per (league, team):
  - goals difference   -> strength
  - shots on target    -> less noisy form
Plus: Elo rating, lagged form (goals, points, shots), rest days, congestion
(matches in the last 21 days, a proxy for midweek European games),
and league-level context.
"""
import numpy as np
import pandas as pd
from scipy.stats import poisson

SIX = ["England-PL", "France-L1", "Germany-BL",
       "Italy-SA", "Spain-LL", "Portugal-PL"]
LABELS = np.array(["H", "D", "A"])
FEATURES = ["kal_h", "kal_a", "elo_h", "elo_a", "rest_h", "rest_a", "n_h", "n_a",
            "gf_h", "ga_h", "gf_a", "ga_a", "pts_h", "pts_a", "lg_goals",
            "sot_h", "sot_a", "sotga_h", "sotga_a", "sh_h", "sh_a",
            "cong_h", "cong_a", "sot_kal_h", "sot_kal_a"]

Q, R, HADV = 0.002, 5.0, 0.30
ELO_K, ELO_HADV = 20.0, 65.0
BLEND_W_LGBM = 0.90


def poisson_1x2(lam_h, lam_a, n=10):
    k = np.arange(n)
    m = np.outer(poisson.pmf(k, lam_h), poisson.pmf(k, lam_a))
    p = np.array([np.tril(m, -1).sum(), np.trace(m), np.triu(m, 1).sum()])
    return p / p.sum()


def prepare(df):
    """Normalise a results/fixtures frame: league, date, home, away, hg, ag, hst, ast."""
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    for c in ("hg", "ag", "hst", "ast"):
        if c not in df.columns:
            df[c] = np.nan
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.sort_values(["date"], kind="mergesort").reset_index(drop=True)


def build_features(rows, q=Q, r=R, hadv=HADV, elo_k=ELO_K, elo_hadv=ELO_HADV,
                   cong_days=21):
    """Walk rows in date order. Unplayed rows get a prediction and no state update."""
    mu, P, smu, sP = {}, {}, {}, {}
    elo, last_dt, dates = {}, {}, {}
    gf, ga, pts, cnt, lg_tot = {}, {}, {}, {}, {}
    sot, sotga, sh = {}, {}, {}
    out = []
    lg_a = rows.league.to_numpy()
    dt_a = rows.date.to_numpy()
    h_a, a_a = rows.home.to_numpy(), rows.away.to_numpy()
    hg_a, ag_a = rows.hg.to_numpy(float), rows.ag.to_numpy(float)
    hst_a, ast_a = rows.hst.to_numpy(float), rows.ast.to_numpy(float)

    for i in range(len(rows)):
        lg, dt, h, a = lg_a[i], dt_a[i], h_a[i], a_a[i]
        mh, ph = mu.get((lg, h), 0.0), P.get((lg, h), 1.0)
        ma, pa = mu.get((lg, a), 0.0), P.get((lg, a), 1.0)
        smh, sph = smu.get((lg, h), 0.0), sP.get((lg, h), 1.0)
        sma, spa = smu.get((lg, a), 0.0), sP.get((lg, a), 1.0)
        eh, ea = elo.get((lg, h), 1500.0), elo.get((lg, a), 1500.0)
        T = lg_tot.get(lg, 2.60)

        m = (mh - ma) + hadv
        kal = poisson_1x2(max(0.05, (T + m) / 2.0), max(0.05, (T - m) / 2.0))
        me = 1.6 * (eh + elo_hadv - ea) / 400.0 * 2.0
        elo_p = poisson_1x2(max(0.05, (T + me) / 2.0), max(0.05, (T - me) / 2.0))

        rd_h = int((dt - last_dt[(lg, h)]) / np.timedelta64(1, "D")) if (lg, h) in last_dt else 30
        rd_a = int((dt - last_dt[(lg, a)]) / np.timedelta64(1, "D")) if (lg, a) in last_dt else 30
        win = np.timedelta64(cong_days, "D")
        cong_h = sum(1 for x in dates.get((lg, h), []) if dt - x <= win)
        cong_a = sum(1 for x in dates.get((lg, a), []) if dt - x <= win)

        rec = {"league": lg, "date": dt, "home": h, "away": a,
               "kal_h": mh, "kal_a": ma, "elo_h": eh, "elo_a": ea,
               "rest_h": min(rd_h, 60), "rest_a": min(rd_a, 60),
               "n_h": cnt.get((lg, h), 0), "n_a": cnt.get((lg, a), 0),
               "lg_goals": T,
               "sot_h": sot.get((lg, h), np.nan), "sot_a": sot.get((lg, a), np.nan),
               "sotga_h": sotga.get((lg, h), np.nan), "sotga_a": sotga.get((lg, a), np.nan),
               "sh_h": sh.get((lg, h), np.nan), "sh_a": sh.get((lg, a), np.nan),
               "cong_h": cong_h, "cong_a": cong_a,
               "sot_kal_h": smh, "sot_kal_a": sma,
               "p_kal_h": kal[0], "p_kal_d": kal[1], "p_kal_a": kal[2],
               "p_elo_h": elo_p[0], "p_elo_d": elo_p[1], "p_elo_a": elo_p[2]}
        for side, team in (("h", h), ("a", a)):
            key = (lg, team)
            rec[f"gf_{side}"] = gf.get(key, np.nan)
            rec[f"ga_{side}"] = ga.get(key, np.nan)
            rec[f"pts_{side}"] = pts.get(key, np.nan)
        out.append(rec)

        hg, ag = hg_a[i], ag_a[i]
        if not (np.isfinite(hg) and np.isfinite(ag)):
            continue  # unplayed: keep state

        diff = hg - ag
        S = ph + pa + r
        innov = diff - ((mh - ma) + hadv)
        mu[(lg, h)] = mh + ph / S * innov
        mu[(lg, a)] = ma - pa / S * innov
        P[(lg, h)] = ph * (1 - ph / S) + q
        P[(lg, a)] = pa * (1 - pa / S) + q

        hst_, ast_ = hst_a[i], ast_a[i]
        if np.isfinite(hst_) and np.isfinite(ast_):
            Ss = sph + spa + r * 4.0
            innov_s = (hst_ - ast_) - ((smh - sma) + 0.6)
            smu[(lg, h)] = smh + sph / Ss * innov_s
            smu[(lg, a)] = sma - spa / Ss * innov_s
            sP[(lg, h)] = sph * (1 - sph / Ss) + q * 4.0
            sP[(lg, a)] = spa * (1 - spa / Ss) + q * 4.0

        res = "H" if hg > ag else ("A" if hg < ag else "D")
        sh_ = {"H": 1.0, "D": 0.5, "A": 0.0}[res]
        ehr = 1 / (1 + 10 ** (-((eh + elo_hadv) - ea) / 400))
        elo[(lg, h)] = eh + elo_k * (sh_ - ehr)
        elo[(lg, a)] = ea + elo_k * (ehr - sh_)

        gained_h = 3 if res == "H" else (1 if res == "D" else 0)
        for key, f, agn, p, st, stg, s in (
                ((lg, h), hg, ag, gained_h, hst_, ast_, 0.0),
                ((lg, a), ag, hg, 3 - gained_h if res != "D" else 1, ast_, hst_, 0.0)):
            gf[key] = f if key not in gf else 0.8 * gf[key] + 0.2 * f
            ga[key] = agn if key not in ga else 0.8 * ga[key] + 0.2 * agn
            pts[key] = p if key not in pts else 0.85 * pts[key] + 0.15 * p
            if np.isfinite(st):
                sot[key] = st if key not in sot else 0.8 * sot[key] + 0.2 * st
            if np.isfinite(stg):
                sotga[key] = stg if key not in sotga else 0.8 * sotga[key] + 0.2 * stg
            cnt[key] = cnt.get(key, 0) + 1
            dates.setdefault(key, []).append(dt)
        lg_tot[lg] = T * 0.98 + (hg + ag) * 0.02
        last_dt[(lg, h)] = dt
        last_dt[(lg, a)] = dt

    return pd.DataFrame(out)


def logit(p):
    return np.log(np.clip(p, 1e-6, 1 - 1e-6))


def blend(P_a, P_b, w=BLEND_W_LGBM):
    """w = weight of P_a (LightGBM), rest goes to P_b (Kalman)."""
    p = np.exp(w * logit(P_a) + (1 - w) * logit(P_b))
    return (p.T / p.sum(1)).T


def result_codes(ftr):
    return np.array([{"H": 0, "D": 1, "A": 2}[v] for v in ftr])


def score(P, y):
    P = np.clip(np.asarray(P, float), 1e-12, 1)
    y = np.asarray(y, int)
    ll = np.mean(-np.log(P[np.arange(len(y)), y]))
    return {"n": int(len(y)), "acc": float(np.mean(P.argmax(1) == y)),
            "logloss": float(ll),
            "brier": float(np.mean(np.sum((P - np.eye(3)[y]) ** 2, 1)))}
