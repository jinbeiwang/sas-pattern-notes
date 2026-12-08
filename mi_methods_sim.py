"""Repeated-sampling comparison of imputation strategies on the same DGP
as sim_mi.py (two arms, four visits, MAR dropout driven by the previous
observed change plus a small MNAR component).

Methods compared, all analysed with the same model
(change at W12 ~ arm + baseline):

  cc      complete case
  locf    last observation carried forward (single, deterministic)
  mean    fill each visit with its observed mean (single, deterministic)
  single  single stochastic regression imputation (one proper draw)
  mi      sequential-regression MI, m draws, Rubin's rules

Two experiments:
  A  one scenario at the missingness used in section 13, full method set
  B  coverage as the W12 missingness grows, cc / single / mi

Writes methods.json.  No number in the report is transcribed by hand.
"""
import json, math
import numpy as np

SEED = 20261211
TRUE_EFF = -3.20


def plogis(x):
    return 1.0 / (1.0 + np.exp(-x))


def ols(X, y):
    XtX = X.T @ X
    inv = np.linalg.inv(XtX)
    b = inv @ X.T @ y
    resid = y - X @ b
    n, p = X.shape
    return b, float(resid @ resid), inv, n, p


def betainc(a, b, x):
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbeta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    front = math.exp(lbeta + a * math.log(x) + b * math.log(1 - x)) / a
    f, c, d = 1.0, 1.0, 0.0
    for i in range(300):
        m = i // 2
        if i == 0:
            num = 1.0
        elif i % 2 == 0:
            num = (m * (b - m) * x) / ((a + 2 * m - 1) * (a + 2 * m))
        else:
            num = -((a + m) * (a + b + m) * x) / ((a + 2 * m) * (a + 2 * m + 1))
        d = 1.0 + num * d
        if abs(d) < 1e-30:
            d = 1e-30
        d = 1.0 / d
        c = 1.0 + num / c
        if abs(c) < 1e-30:
            c = 1e-30
        f *= c * d
        if abs(1.0 - c * d) < 1e-12:
            break
    out = front * (f - 1.0)
    return out if x < (a + 1) / (a + b + 2) else 1.0 - betainc(b, a, 1 - x)


def t_sf(t, df):
    return 0.5 * betainc(df / 2.0, 0.5, df / (df + t * t))


def t_quant(p, df):
    lo, hi = 0.0, 20.0
    for _ in range(120):
        mid = (lo + hi) / 2
        if 2 * t_sf(mid, df) > p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def simulate(rng, drop_shift=0.0):
    """One trial.  drop_shift>0 raises the W12 dropout hazard."""
    N = 240
    arm = np.repeat([0, 1], N // 2)
    rng.shuffle(arm)
    base = rng.normal(24.0, 4.0, N)
    u = rng.normal(0.0, 1.4, N)
    trend = np.array([0.0, 0.55, 0.85, 1.05])
    eff = np.array([0.0, -0.90, -2.05, TRUE_EFF])
    Y = np.zeros((N, 4))
    for j in range(1, 4):
        Y[:, j] = trend[j] + eff[j] * arm - 0.18 * (base - 24.0) + u + rng.normal(0.0, 2.30, N)

    alive = np.ones(N, dtype=bool)
    last = np.full(N, 3, dtype=int)
    for j in range(1, 4):
        prev = Y[:, j - 1] - Y[:, j - 1].mean()
        lin = -2.15 + drop_shift + 0.22 * prev + 0.25 * arm - 0.10 * (Y[:, j] - Y[:, j].mean())
        drop = (rng.random(N) < plogis(lin)) & alive
        alive &= ~drop
        last[drop] = j - 1

    Yobs = Y.copy()
    for i in range(N):
        for j in range(1, 4):
            if j > last[i] or rng.random() < 0.02:
                Yobs[i, j] = np.nan
    return arm, base, Yobs


def analyze(arm, base, y):
    X = np.column_stack([np.ones(len(y)), arm.astype(float), base - 24.0])
    b, rss, inv, n, p = ols(X, y)
    se = math.sqrt(rss / (n - p) * inv[1, 1])
    df = n - p
    return b[1], se, df


def impute_once(arm, base, Yobs, rng):
    """One proper sequential-regression imputation (visits in order)."""
    Z = np.column_stack([base, arm.astype(float), Yobs[:, 1], Yobs[:, 2], Yobs[:, 3]])
    for j in range(2, 5):
        pred = [0, 1] + list(range(2, j))
        obs = ~np.isnan(Z[:, j])
        X = np.column_stack([np.ones(obs.sum())] + [Z[obs, k] for k in pred])
        b, rss, inv, n, p = ols(X, Z[obs, j])
        z = rng.standard_normal(n - p)
        s2 = rss / float(z @ z)
        bd = b + rng.multivariate_normal(np.zeros(p), s2 * inv)
        mis = np.isnan(Z[:, j])
        Xm = np.column_stack([np.ones(mis.sum())] + [Z[mis, k] for k in pred])
        Z[mis, j] = Xm @ bd + rng.normal(0.0, math.sqrt(s2), mis.sum())
    return Z


def rubin(qs, us, df_com):
    m = len(qs)
    qbar = float(np.mean(qs))
    ubar = float(np.mean(us))
    b = float(np.var(qs, ddof=1))
    T = ubar + (1 + 1 / m) * b
    df_old = (m - 1) * (ubar / ((1 + 1 / m) * b)) ** 2 if b > 0 else 1e9
    df_adj = df_com * (df_old + 1) / (df_com + 3)
    return qbar, math.sqrt(T), min(df_old, df_adj)


def run_reps(n_rep, drop_shift, rng, m=50):
    """Returns {method: dict(est[], lo[], hi[], se[], n_used[])}."""
    acc = {k: {"est": [], "lo": [], "hi": [], "se": []} for k in ("cc", "locf", "mean", "single", "mi")}
    miss_rates = []
    for _ in range(n_rep):
        arm, base, Yobs = simulate(rng, drop_shift)
        miss_rates.append(float(np.isnan(Yobs[:, 3]).mean()))

        # --- complete case
        ok = ~np.isnan(Yobs[:, 3])
        if ok.sum() > 10:
            q, se, df = analyze(arm[ok], base[ok], Yobs[ok, 3])
            h = t_quant(0.05, df) * se
            acc["cc"]["est"].append(q); acc["cc"]["se"].append(se)
            acc["cc"]["lo"].append(q - h); acc["cc"]["hi"].append(q + h)

        # --- LOCF: carry the last observed visit forward
        yl = Yobs.copy()
        for i in range(len(yl)):
            lastv = 0.0
            for j in range(1, 4):
                if np.isnan(yl[i, j]):
                    yl[i, j] = lastv
                else:
                    lastv = yl[i, j]
        q, se, df = analyze(arm, base, yl[:, 3])
        h = t_quant(0.05, df) * se
        acc["locf"]["est"].append(q); acc["locf"]["se"].append(se)
        acc["locf"]["lo"].append(q - h); acc["locf"]["hi"].append(q + h)

        # --- mean imputation (visit mean of the observed)
        ym = Yobs.copy()
        for j in range(1, 4):
            v = ym[:, j]
            v[np.isnan(v)] = np.nanmean(v)
            ym[:, j] = v
        q, se, df = analyze(arm, base, ym[:, 3])
        h = t_quant(0.05, df) * se
        acc["mean"]["est"].append(q); acc["mean"]["se"].append(se)
        acc["mean"]["lo"].append(q - h); acc["mean"]["hi"].append(q + h)

        # --- single stochastic regression imputation
        Z1 = impute_once(arm, base, Yobs, rng)
        q, se, df = analyze(arm, base, Z1[:, 4])
        h = t_quant(0.05, df) * se
        acc["single"]["est"].append(q); acc["single"]["se"].append(se)
        acc["single"]["lo"].append(q - h); acc["single"]["hi"].append(q + h)

        # --- multiple imputation + Rubin
        qs, us = [], []
        for _ in range(m):
            Z = impute_once(arm, base, Yobs, rng)
            qq, ss, dd = analyze(arm, base, Z[:, 4])
            qs.append(qq); us.append(ss * ss)
        q, se, df = rubin(qs, us, df)
        h = t_quant(0.05, df) * se
        acc["mi"]["est"].append(q); acc["mi"]["se"].append(se)
        acc["mi"]["lo"].append(q - h); acc["mi"]["hi"].append(q + h)
    return acc, float(np.mean(miss_rates))


def summarise(acc, miss_rate):
    out = {"miss_rate": round(100 * miss_rate, 1), "methods": {}}
    for k, v in acc.items():
        est = np.array(v["est"]); lo = np.array(v["lo"]); hi = np.array(v["hi"]); se = np.array(v["se"])
        out["methods"][k] = {
            "m": int(len(est)),
            "est": float(est.mean()),
            "bias": float(est.mean() - TRUE_EFF),
            "emp_sd": float(est.std(ddof=1)),
            "mean_se": float(se.mean()),
            "se_ratio": float(se.mean() / est.std(ddof=1)),
            "coverage": float(((lo <= TRUE_EFF) & (TRUE_EFF <= hi)).mean()),
            "ci_width": float((hi - lo).mean()),
        }
    return out


rng = np.random.default_rng(SEED)

REP_A = 400
acc_a, mr_a = run_reps(REP_A, 0.0, rng, m=50)
A = summarise(acc_a, mr_a)
A["reps"] = REP_A
A["m"] = 50
A["true_eff"] = TRUE_EFF

REP_B = 250
M_B = 20
levels = [(-0.55, "约 12%"), (0.0, "约 21%"), (0.55, "约 31%")]
B = {"reps": REP_B, "m": M_B, "points": []}
for shift, label in levels:
    acc_b, mr_b = run_reps(REP_B, shift, rng, m=M_B)
    s = summarise(acc_b, mr_b)
    B["points"].append({
        "shift": shift, "label": label, "miss_rate": s["miss_rate"],
        "cc": s["methods"]["cc"], "single": s["methods"]["single"], "mi": s["methods"]["mi"],
    })

out = {"seed": SEED, "A": A, "B": B}
open("methods.json", "w", encoding="utf-8").write(json.dumps(out, indent=1, ensure_ascii=False))

# ---------------------------------------------------------------------------
# Self-check: the note prints these numbers, so the run has to reproduce them.
# Tolerance is one unit in the last printed digit of each column
# (coverage 0.1 point, bias and the SE ratio 0.01).  A wider window would let a
# real drift hide inside it.
# ---------------------------------------------------------------------------
EXPECT = {
    #            coverage %   bias (points)   SE / empirical SD
    "cc":     (94.8,          0.04,           1.01),
    "locf":   (30.5,          0.87,           1.00),
    "mean":   ( 4.5,          1.16,           1.00),
    "single": (84.8,          0.05,           0.74),
    "mi":     (94.5,          0.05,           1.01),
}

fails = 0
print("\n--- self-check against the note -----------------------------------")
for key, (cov, bias, ratio) in EXPECT.items():
    s = A["methods"][key]
    for name, got, want in (
        ("coverage", round(s["coverage"] * 100, 1), cov),
        ("bias", round(s["bias"], 2), bias),
        ("se_ratio", round(s["se_ratio"], 2), ratio),
    ):
        ok = abs(got - want) < 1e-9 + 0.005
        fails += 0 if ok else 1
        print("%-6s %-8s got %7.2f   note %7.2f   %s"
              % (key, name, got, want, "ok" if ok else "MISMATCH"))

# The curve in the note makes two claims about B, both cheap to assert.
single_cov = [p["single"]["coverage"] for p in B["points"]]
mi_cov = [p["mi"]["coverage"] for p in B["points"]]
mono = single_cov[0] > single_cov[1] > single_cov[2]
holds = min(mi_cov) >= 0.90
print("B single coverage falls as missingness grows: %s  %s"
      % (mono, [round(x, 3) for x in single_cov]))
print("B MI coverage stays above 0.90:               %s  %s"
      % (holds, [round(x, 3) for x in mi_cov]))
fails += (0 if mono else 1) + (0 if holds else 1)

print("VERDICT:", "ok" if fails == 0 else "%d mismatch(es)" % fails)
raise SystemExit(0 if fails == 0 else 1)
