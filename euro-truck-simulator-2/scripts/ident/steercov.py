"""E1 input coverage (architecture.md §2.3.1 L4, §2.3.3, §4.1, §5 E1, E1x): per speed band the delta-rate residual
half-band h95, its |u| slope h1, the coverage u_cov (`u_valid`) and the input bound u_lim, and the bin test
(median rule) that E1x and OnlineE1 use. Used by fit_steering.py and live_experiment.py (E1x).

Effective samples (architecture.md §4.1, rd7): the residuals of consecutive ticks are autocorrelated, and the
order-statistic tests below assume independent samples. Per speed band, tau_int = the integrated
autocorrelation time of the band's input-signed residual (Geyer's initial positive sequence estimator,
`geyer_tau`), and the tests use every ceil(tau_int)-th tick of a run (`thin`). A bin's n_eff is the count of
its thinned samples (<= n / tau_int)."""
from __future__ import annotations

import math

import numpy as np

ALPHA_95 = 0.05      # contracts.ALPHA_95 (checked in steer_coverage against ets2bot.contracts)
# Which bin test defines the published coverage u_valid (u_cov): "median" = the bin's median residual is
# verified inside the band (no gain error), "spread" = the count of the bin's residuals outside the band is
# not significantly above alpha. The decision (architecture.md §2.3.1 L4): the median rule;
# the spread rule's values stay recorded (`u_valid_spread_rule`).
PUBLISHED_RULE = "median"


def n_min_band(alpha: float = ALPHA_95) -> int:
    """Samples a 2.5-97.5 % quantile band needs: one expected sample beyond each alpha/2 tail,
    n alpha/2 >= 1, so n >= 2/alpha = 40 (= ident.n_min_band). Used for the band's h95 and its bin_band
    (quantiles of all the band's samples) and the spread rule (recorded only)."""
    return int(round(1.0 / (alpha / 2.0)))


def n_min_median(alpha: float = ALPHA_95) -> int:
    """Effective samples the median rule needs (architecture.md §4.1, rd7; = ident.n_min_median): the smallest n at
    which the distribution-free 1 - alpha interval of the median exists, 2 * 0.5^n <= alpha (the interval
    [X_(1), X_(n)] then covers the median with probability 1 - 2 * 0.5^n): n = ceil(log2(2/alpha)) = 6 at
    alpha = 0.05. A larger minimum adds no validity: the interval's position decides pass, fail or undecided
    (`median_verdict`), and the false-failure probability is <= alpha at every n >= 6."""
    n = 1
    while 2.0 * 0.5 ** n > alpha * (1.0 + 1e-12):
        n += 1
    return n


def median_ci(r_sorted: np.ndarray, alpha: float = ALPHA_95) -> tuple[float, float] | None:
    """Distribution-free 1 - alpha interval of the median from sorted samples: [X_(j), X_(n+1-j)], j = the
    largest rank with P(Binomial(n, 1/2) <= j - 1) <= alpha/2. None below n_min_median(alpha)."""
    from scipy.stats import binom
    n = int(len(r_sorted))
    if n < n_min_median(alpha):
        return None
    j = max(int(binom.ppf(alpha / 2.0, n, 0.5)), 1)
    return float(r_sorted[j - 1]), float(r_sorted[n - j])


def median_verdict(ci, band_lo: float, band_hi: float) -> str:
    """The median rule's verdict from the median interval (architecture.md §2.3.1 L4, §4.1, rd8): 'pass' = the
    interval lies inside the band (the median is verified inside: no gain error); 'fail' = the interval lies
    entirely outside the band (the median is verified outside: P <= alpha when the true median is inside);
    'undecided' = anything else: the interval across a band edge, or no interval (fewer than n_min_median
    effective samples). Only 'fail' lowers u_lim."""
    if ci is None:
        return "undecided"
    lo, hi = ci
    if band_lo <= lo and hi <= band_hi:
        return "pass"
    if lo > band_hi or hi < band_lo:
        return "fail"
    return "undecided"


def geyer_tau(x: np.ndarray, seg: np.ndarray, tick: np.ndarray, max_lag: int = 4000) -> dict:
    """Integrated autocorrelation time tau_int = 1 + 2 sum_k rho_k of a residual series observed on runs
    (Geyer, "Practical Markov chain Monte Carlo", Statistical Science 7(4), 1992, §3.3: the initial positive
    sequence estimator). x[i] is observed at tick `tick[i]` of run `seg[i]`; ticks missing from x (other speed
    bands, filtered samples) are gaps. rho_k = the mean of (x_i - mean)(x_i+k - mean) over all pairs k ticks
    apart within one run, / the variance (pair-normalised, so gaps do not bias rho_k towards 0); Gamma_m =
    rho_2m + rho_2m+1 (rho_0 = 1); tau_int = -1 + 2 sum_{m <= M} Gamma_m, M the last m before the first
    Gamma_m <= 0 (or a lag without pairs). Returns {"tau", "rho1", "lags", "n", "pairs_lag1", "converged"}."""
    x = np.asarray(x, float)
    n = int(len(x))
    out = {"tau": 1.0, "rho1": None, "lags": 0, "n": n, "pairs_lag1": 0, "converged": False}
    if n < 3:
        return out
    seg = np.asarray(seg)
    tick = np.asarray(tick, np.int64)
    xc = x - float(np.mean(x))
    g0 = float(np.mean(xc * xc))
    if g0 <= 0.0:
        return out
    order = np.lexsort((tick, seg))
    xs, ss, ts = xc[order], seg[order], tick[order]
    cuts = np.flatnonzero(ss[1:] != ss[:-1]) + 1
    spans = []
    for a, b in zip(np.r_[0, cuts], np.r_[cuts, n]):
        spans.append((a, b, int(ts[a]), int(ts[b - 1] - ts[a] + 1)))
    longest = max(sp[3] for sp in spans)
    K = int(min(max_lag, longest - 1))
    pad = K + 1
    y = np.full(sum(sp[3] for sp in spans) + pad * len(spans), np.nan)
    off = 0
    for a, b, t0, L_ in spans:
        y[off + (ts[a:b] - t0)] = xs[a:b]
        off += L_ + pad
    fin = np.isfinite(y)
    y0 = np.where(fin, y, 0.0)

    def rho(k: int) -> tuple[float | None, int]:
        if k == 0:
            return 1.0, n
        v = fin[:-k] & fin[k:]
        c = int(v.sum())
        if c == 0:
            return None, 0
        return float(np.sum(y0[:-k] * y0[k:]) / c) / g0, c

    tot, m = 0.0, 0
    while True:
        k0, k1 = 2 * m, 2 * m + 1
        if k1 > K:
            break
        r0, _ = rho(k0)
        r1, c1 = rho(k1)
        if m == 0:
            out["rho1"], out["pairs_lag1"] = r1, c1
        if r0 is None or r1 is None:
            out["converged"] = True                # no pairs at this lag: the runs end before it
            break
        G = r0 + r1
        if G <= 0.0:
            out["converged"] = True
            break
        tot += G
        m += 1
    out["lags"] = 2 * m
    out["tau"] = float(-1.0 + 2.0 * tot) if m else 1.0
    return out


def stride_of(tau: float) -> int:
    """Thinning stride: every ceil(tau_int)-th tick of a run (architecture.md §4.1); 1 for tau_int <= 1."""
    return max(1, int(math.ceil(float(tau) - 1e-9)))


def thin(tick: np.ndarray, stride: int) -> np.ndarray:
    """The ticks a test uses: tick index within its run a multiple of the stride (phase 0 at the run's first
    tick pair; OnlineE1 counts the same way)."""
    return (np.asarray(tick, np.int64) % int(stride)) == 0


def run_ticks(t: np.ndarray, gap_factor: float = 3.0) -> tuple[np.ndarray, np.ndarray]:
    """(run index, tick index within the run) of each forward-difference sample i (ticks i, i+1) of one log:
    a run ends where the tick interval exceeds 3x the median interval or is not positive
    (identlib.load_logs' segment rule). The pair across a break gets run -1."""
    t = np.asarray(t, float)
    dt = np.diff(t)
    if not len(dt):
        return np.zeros(0, int), np.zeros(0, int)
    gap = gap_factor * float(np.median(dt))
    brk = (dt > gap) | (dt <= 0)
    run = np.cumsum(np.r_[0, brk[:-1].astype(int)])
    start = np.r_[0, np.flatnonzero(brk) + 1]           # first pair index of each run (after a break pair)
    tick = np.arange(len(dt)) - start[np.clip(run, 0, len(start) - 1)]
    run = np.where(brk, -1, run)
    return run, tick


def kendall_lower_crit(m: int, alpha: float = ALPHA_95) -> tuple[int | None, float]:
    """Exact lower-tail critical value of Kendall's S for m points with distinct x and continuous y under
    independence: (the largest s with P(S <= s) <= alpha, that probability), or (None, P(S = -N)) when even
    the extreme S = -N has probability 1/m! > alpha. S = N - 2 I, N = m(m-1)/2, I the number of discordant
    pairs, whose null distribution is the Mahonian (inversion-count) distribution of a random permutation:
    the coefficients of prod_{j=1..m} (1 + q + ... + q^(j-1))."""
    c = [1]
    for j in range(2, m + 1):
        nc = [0] * (len(c) + j - 1)
        for i, x in enumerate(c):
            for t in range(j):
                nc[i + t] += x
        c = nc
    total = math.factorial(m)
    N = m * (m - 1) // 2
    cum, s_c, p_c = 0, None, float(c[N]) / total if m >= 1 else 1.0
    for inv in range(N, -1, -1):          # S = N - 2 inv, from S = -N upward
        cum += c[inv]
        if cum <= alpha * total * (1.0 + 1e-12):
            s_c, p_c = N - 2 * inv, cum / total
        else:
            break
    return s_c, p_c


def m_min_theil_sen(alpha: float = ALPHA_95) -> int:
    """Points the one-sided 1 - alpha Kendall (Sen) bound needs: the smallest m with 1/m! <= alpha (the
    extreme S = -N must be rejectable): 4 at alpha = 0.05 (1/24 = 0.042)."""
    m = 2
    while 1.0 / math.factorial(m) > alpha * (1.0 + 1e-12):
        m += 1
    return m


def theil_sen_upper(x: np.ndarray, y: np.ndarray, alpha: float = ALPHA_95) -> dict:
    """Theil-Sen slope of y on x (the median of the pairwise slopes) and Sen's one-sided 1 - alpha upper
    confidence bound (Sen, JASA 63, 1968: the set of slopes b whose residuals y - b x show no Kendall
    association with x at level alpha). With the N pairwise slopes sorted, S(b) = #{slopes > b} - #{slopes <
    b} = N - 2k between the k-th and (k+1)-th slope, and b is rejected (true slope below b) when S(b) <= s_c
    (`kendall_lower_crit`); the bound is the k_u-th slope, k_u = ceil((N - s_c)/2). x must be distinct (bin
    centres of disjoint |u| bins are). upper = None below m_min_theil_sen points."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    m = int(len(x))
    i, j = np.triu_indices(m, 1)
    dx = x[j] - x[i]
    if m >= 2 and np.any(dx == 0.0):
        raise ValueError("theil_sen_upper: tied x")
    sl = np.sort((y[j] - y[i]) / dx) if m >= 2 else np.zeros(0)
    N = int(len(sl))
    s_c, p_c = kendall_lower_crit(m, alpha) if m >= 2 else (None, 1.0)
    out = {"m": m, "n_slopes": N, "slope": float(np.median(sl)) if N else None, "upper": None,
           "s_crit": s_c, "p_tail": p_c, "k_upper": None}
    if s_c is not None:
        k_u = int(math.ceil((N - s_c) / 2.0))
        out.update(upper=float(sl[k_u - 1]), k_upper=k_u)
    return out


def bin_test(r: np.ndarray, band_lo: float, band_hi: float, alpha: float = ALPHA_95) -> dict:
    """Does a bin's delta-rate residual stay inside a speed band's 95 % band [band_lo, band_hi]? r: the bin's
    effective (thinned) samples. Two tests:
      median rule (n >= n_min_median = 6): the distribution-free 1 - alpha interval of the bin's median
        residual (`median_ci`); verdict (`median_verdict`) pass = inside the band, fail = wholly outside,
        undecided = anything else (across an edge, or n < 6). It fails on a systematic error (a gain error, i.e. a non-linearity in u,
        moves the median), not on spread alone. inside_median = pass, fail_median = fail.
      spread rule (recorded only; n >= n_min_band): the count k of residuals outside the band is not
        significantly above the fraction alpha the band leaves outside by construction (exact binomial
        P(X >= k | n, alpha) >= alpha).
    inside = the test PUBLISHED_RULE names."""
    from scipy.stats import binom
    r = np.sort(np.asarray(r, float))
    n = int(len(r))
    k = int(np.sum((r < band_lo) | (r > band_hi)))
    ci = median_ci(r, alpha)
    verdict = median_verdict(ci, band_lo, band_hi)
    out = {"n": n, "n_outside": k, "median": float(np.median(r)) if n else float("nan"),
           "median_ci": list(ci) if ci is not None else [float("nan"), float("nan")], "verdict": verdict,
           "tested": ci is not None,
           "p_outside": float("nan"), "inside": False, "inside_spread": False,
           "inside_median": verdict == "pass", "fail_median": verdict == "fail"}
    if n >= n_min_band(alpha):
        p = float(binom.sf(k - 1, n, alpha))
        out.update(p_outside=p, inside_spread=bool(p >= alpha))
    out["inside"] = out["inside_spread"] if PUBLISHED_RULE == "spread" else out["inside_median"]
    return out


def u_edges(u_abs: np.ndarray) -> list[float]:
    """|u| bin edges of a band: 0, the deciles of |u|, its 95 / 99 / 99.9 % quantiles (the E3 `ay_bins`
    rule), the largest |u|; equal edges merged."""
    qs = list(np.percentile(u_abs, np.arange(10, 100, 10))) + [float(np.percentile(u_abs, q)) for q in (95, 99, 99.9)]
    edges = [0.0]
    for q in qs + [float(np.max(u_abs))]:
        if q > edges[-1] + 1e-9:
            edges.append(float(q))
    return edges


def u_bins(u_abs: np.ndarray, r: np.ndarray, band_lo: float, band_hi: float, alpha: float = ALPHA_95,
           keep: np.ndarray | None = None, r_tol: np.ndarray | None = None):
    """E1 input-coverage bins of one speed band (architecture.md §2.3.3, §4.1, §5 E1).

    |u| bins: `u_edges` of all the band's samples; each bin tested by `bin_test` on its effective samples
    (`keep`, the thinned ticks; all when None) of the input-signed residual r. Per bin also, on the same
    samples, the half-band H_b = (q97.5 - q2.5)/2 of r_tol (the signed residual whose half-band h95 is;
    default r), the estimator of h95, when n_eff >= n_min_band = 40, and their median |u| (`abs_u_median_eff`,
    where H_b is placed for the h1 fit). u_valid = the upper edge of the highest bin whose median rule
    passes, 0 when none does. Returns (rows, u_valid, {"spread": .., "median": ..}), the last with the value
    under each test."""
    u_abs, r = np.asarray(u_abs, float), np.asarray(r, float)
    if not len(u_abs):
        return [], 0.0, {"spread": 0.0, "median": 0.0}
    keep = np.ones(len(u_abs), bool) if keep is None else np.asarray(keep, bool)
    r_tol = r if r_tol is None else np.asarray(r_tol, float)
    edges = u_edges(u_abs)
    rows, u_valid, alt = [], 0.0, {"spread": 0.0, "median": 0.0}
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (u_abs >= lo) & (u_abs <= hi if hi == edges[-1] else u_abs < hi)
        if not m.any():
            continue
        mk = m & keep
        bt = bin_test(r[mk], band_lo, band_hi, alpha)
        hb = None
        if int(mk.sum()) >= n_min_band(alpha):
            q0, q1 = np.percentile(r_tol[mk], [100 * alpha / 2, 100 * (1 - alpha / 2)])
            hb = float((q1 - q0) / 2.0)
        rows.append({"abs_u": [round(lo, 4), round(hi, 4)], "abs_u_exact": [float(lo), float(hi)],
                     "abs_u_median": float(np.median(u_abs[m])),
                     "abs_u_median_eff": float(np.median(u_abs[mk])) if mk.any() else None,
                     "n_raw": int(m.sum()), "n_eff": int(mk.sum()), "half_band": hb, **bt})
        if bt["inside"]:
            u_valid = hi
        for rule in alt:
            if bt["inside_" + rule]:
                alt[rule] = float(hi)
    return rows, float(u_valid), alt


def input_signed(r: np.ndarray, u: np.ndarray) -> np.ndarray:
    """The delta-rate residual signed by the input, r * sign(u) (sign(0) = +1). A gain error g gives
    r = -g k u, i.e. r * sign(u) = -g k |u| on inputs of either sign, so it moves this residual's median;
    the signed residual r of a bin with inputs of both signs keeps a median near 0 and hides it. The bin
    tests (`bin_test` in `u_bins`, E1x, OnlineE1) use it, against the band of the same quantity."""
    return np.asarray(r, float) * np.where(np.asarray(u, float) >= 0.0, 1.0, -1.0)


def h1_theil_sen(bins: list, alpha: float = ALPHA_95) -> dict:
    """|u| slope h1 of a band's half-band (architecture.md §2.3.1 L4, decision): the bins with
    n_eff >= n_min_band = 40 give H_b (`half_band`) at their effective samples' median |u|; h1 = Sen's
    one-sided 1 - alpha upper bound of the Theil-Sen slope of H_b on that |u| (`theil_sen_upper`), 0 if
    negative; None with fewer than m_min_theil_sen = 4 such bins (the band then takes k(v) max h1/k in
    SteeringModel.h1_at)."""
    pts = sorted((float(b["abs_u_median_eff"]), float(b["half_band"]), b["abs_u"]) for b in bins
                 if b.get("half_band") is not None and b.get("abs_u_median_eff") is not None)
    ts = theil_sen_upper(np.array([p_[0] for p_ in pts]), np.array([p_[1] for p_ in pts]), alpha) \
        if len(pts) >= 2 else {"m": len(pts), "slope": None, "upper": None}
    h1 = None if ts.get("upper") is None else max(0.0, float(ts["upper"]))
    return {"h1": h1, "n_bins": len(pts), "m_min": m_min_theil_sen(alpha), **ts,
            "points": [[round(p_[0], 5), p_[1]] for p_ in pts], "bins": [p_[2] for p_ in pts],
            "abs_u_support": max((p_[0] for p_ in pts), default=None)}


def u_lim_rule(bins: list, u_cov: float, alpha: float = ALPHA_95) -> tuple[float, list | None]:
    """u_lim of a band (architecture.md §2.3.1 L4): 1 (the actuator range) unless a bin above the coverage u_cov
    (lower edge >= u_cov) fails the median rule (verdict 'fail': its median interval wholly outside the band;
    'undecided' does not lower it); then the lowest such bin's lower edge. Returns (u_lim, the failing bin's
    [lo, hi] or None)."""
    for b in bins:
        lo, hi = b.get("abs_u_exact") or b["abs_u"]
        if lo >= u_cov - 1e-12 and b.get("verdict") == "fail":
            return float(lo), [float(lo), float(hi)]
    return 1.0, None


def steer_coverage(v: np.ndarray, u: np.ndarray, r: np.ndarray, knots: np.ndarray, seg: np.ndarray | None = None,
                   tick: np.ndarray | None = None, alpha: float = ALPHA_95) -> dict:
    """h95(v), h1(v), u_valid(v) (= u_cov) and u_lim(v) of the published steering model (architecture.md §2.3.1
    L4, §2.3.3, §4.1, §5 E1), per speed band = the fit's knot intervals (speed quantiles of the data; the
    last one closed). seg, tick: each sample's run and tick index within the run (fit_steering.assemble);
    None = every sample independent (tau_int = 1, for synthetic tests). h95 = half the width of the band's
    2.5-97.5 % residual interval (all its samples, >= n_min_band). Per band: tau_int of the input-signed
    residual (`geyer_tau`) and its stride; the |u| bins are tested on the thinned input-signed residual
    against its own 2.5-97.5 % band (`bin_band`); u_valid by `u_bins`, h1 by `h1_theil_sen`, u_lim by
    `u_lim_rule`. All held above the top band by the loader; bands without h1 take k(v) max h1/k there."""
    v, u, r = (np.asarray(a, float) for a in (v, u, r))
    if seg is None or tick is None:
        seg, tick = np.zeros(len(v), int), np.arange(len(v))
        indep = True
    else:
        seg, tick = np.asarray(seg), np.asarray(tick, np.int64)
        indep = False
    n_min = n_min_band(alpha)
    bands = []
    for j in range(len(knots) - 1):
        lo, hi = float(knots[j]), float(knots[j + 1])
        m = (v >= lo) & ((v <= hi) if j == len(knots) - 2 else (v < hi))
        n = int(m.sum())
        row = {"v": [lo, hi], "n": n, "q025": None, "q975": None, "h95": None, "u_valid": None, "bins": []}
        if n >= n_min:
            q0, q1 = (float(x) for x in np.percentile(r[m], [100 * alpha / 2, 100 * (1 - alpha / 2)]))
            rs = input_signed(r[m], u[m])
            s0, s1 = (float(x) for x in np.percentile(rs, [100 * alpha / 2, 100 * (1 - alpha / 2)]))
            tau = {"tau": 1.0, "rho1": None, "lags": 0, "n": n, "pairs_lag1": 0, "converged": True,
                   "independent_by_assumption": True} if indep else geyer_tau(rs, seg[m], tick[m])
            stride = stride_of(tau["tau"])
            keep = thin(tick[m], stride)
            h95 = (q1 - q0) / 2.0
            bins, uv, alt = u_bins(np.abs(u[m]), rs, s0, s1, alpha, keep=keep, r_tol=r[m])
            he = h1_theil_sen(bins, alpha)
            ul, ub = u_lim_rule(bins, alt["median"], alpha)
            row.update({"q025": q0, "q975": q1, "h95": h95, "bin_band": [s0, s1], "u_valid": uv,
                        "u_valid_spread_rule": alt["spread"], "u_valid_median_rule": alt["median"],
                        "tau_int": float(tau["tau"]), "tau_detail": tau, "stride": stride, "n_eff": int(keep.sum()),
                        "h1": he["h1"], "h1_fit": he, "u_lim": ul, "u_lim_failing_bin": ub,
                        "edges": [b_["abs_u_exact"][0] for b_ in bins] + ([bins[-1]["abs_u_exact"][1]] if bins else []),
                        "bins": bins,
                        "abs_u_q95": float(np.percentile(np.abs(u[m]), 95)),
                        "abs_u_q99": float(np.percentile(np.abs(u[m]), 99)), "abs_u_max": float(np.max(np.abs(u[m])))})
        bands.append(row)
    return {"bands": bands, "n_min_band": n_min, "n_min_median": n_min_median(alpha),
            "m_min_theil_sen": m_min_theil_sen(alpha),
            "alpha": alpha, "published_rule": PUBLISHED_RULE,
            "rule": ("architecture.md §2.3.1 L4, §4.1 (rd7). bands = the fit's speed knot intervals; h95 = (q97.5 - q2.5)/2 "
                     "of the delta-rate residual of the published model (|delta| <= max_delta), all the band's "
                     "samples; effective samples: tau_int = Geyer's initial positive sequence estimate of the "
                     "integrated autocorrelation time of the band's input-signed residual r sign(u) (runs = log "
                     "segments, pair-normalised autocovariances), stride = ceil(tau_int), the tests use the ticks "
                     "whose index within the run is a multiple of the stride (n_eff = their count); bins (|u| "
                     "deciles, 95/99/99.9 %, top = the largest logged |u|) are tested on the thinned input-signed "
                     "residual against its 2.5-97.5 % band bin_band by the median rule (steercov.bin_test: "
                     "the median's distribution-free 1 - alpha interval, n_eff >= n_min_median = ceil(log2(2/alpha)); "
                     "pass = inside bin_band, fail = entirely outside, undecided = anything else incl. n_eff < n_min_median; only fail lowers u_lim); u_valid (the "
                     "coverage u_cov) = upper edge of the highest passing bin; the spread rule (count outside not "
                     "significantly above alpha, n_eff >= n_min_band) recorded only; h1 = steercov.h1_theil_sen "
                     "(decision): per bin with n_eff >= n_min_band = 40 the half-band H_b = (q97.5 - "
                     "q2.5)/2 of the signed residual r at the bin's median |u|; h1 = max(0, Sen's one-sided 1 - "
                     "alpha upper bound of the Theil-Sen slope of H_b on |u|, exact Kendall S), from >= "
                     "m_min_theil_sen = 4 bins, else none (SteeringModel.h1_at: k(v) max h1/k of the rig's "
                     "bands, else of the identified rigs); u_lim = "
                     "steercov.u_lim_rule (1 unless a bin above u_cov fails: its lower edge); all held above the "
                     "top band; E1x (attended, after acceptance) admits bins above u_cov or lowers u_lim "
                     "(data/ident/e1x.json); online: ident.OnlineE1 (tests at n_eff = 7 2^i, level alpha 2^-(i+1))")}
