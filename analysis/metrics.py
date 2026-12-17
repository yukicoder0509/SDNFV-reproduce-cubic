"""The plan doc's four metrics (量測方式), loss cuts, and confidence intervals.

All metrics are computed over the window from the last flow's join + warm-up to the
end of the run, so slow start and periods with fewer flows are excluded.
"""
import numpy as np
import pandas as pd
from scipy import stats

from .load import flow_grid, throughput

WARMUP_S = 10.0       # excluded after the last flow joins
CONV_WINDOW_S = 10.0  # convergence: moving average of per-second throughput
CONV_TOL = 0.10       # convergence: every flow within +-10% of the fair share


# ---- pure functions (tested in tests/test_metrics.py) ----------------------
def jain(x):
    """Jain's fairness index: 1 = equal shares, 1/n = one flow has everything."""
    x = np.asarray(x, dtype=float)
    return x.sum() ** 2 / (len(x) * (x ** 2).sum())


def utilization(tput, bw_mbps):
    """Mean total throughput / bottleneck rate. tput: per-second Mbit/s, column per flow."""
    return tput.sum(axis=1, min_count=1).mean() / bw_mbps


def ratio_to_reno(flow_means, algos):
    """Mean throughput of the non-Reno flows / mean of the Reno flows."""
    other = [m for m, a in zip(flow_means, algos) if a != "reno"]
    reno = [m for m, a in zip(flow_means, algos) if a == "reno"]
    if not other or not reno:
        return np.nan
    return np.mean(other) / np.mean(reno)


def convergence_time(tput, join_t, window_s=CONV_WINDOW_S, tol=CONV_TOL):
    """Seconds after join_t until every flow's moving-average throughput is within
    +-tol of the fair share (the flows' mean). NaN if that never happens.

    tput: per-second Mbit/s, index = time (s), column per flow.
    """
    w = int(round(window_s / (tput.index[1] - tput.index[0])))
    avg = tput[tput.index >= join_t].rolling(w).mean().dropna()
    fair = avg.mean(axis=1)
    ok = (avg.sub(fair, axis=0).abs().div(fair, axis=0) <= tol).all(axis=1)
    if not ok.any():
        return np.nan
    # A window ending at t covers [t - window + 1, t]: converged at its start.
    return float(ok.idxmax() - (w - 1) - join_t)


def loss_cuts(ssthresh):
    """Number of ssthresh decreases. Increases are not losses (cwnd validation can
    raise ssthresh to 3/4 cwnd; PLAN.md step 3)."""
    s = np.asarray(ssthresh)
    return int((s[1:] < s[:-1]).sum())


def mean_ci95(values):
    """(mean, half-width of the 95% t confidence interval, n). Half-width NaN if n < 2."""
    v = np.asarray([x for x in values if pd.notna(x)], dtype=float)
    n = len(v)
    if n == 0:
        return np.nan, np.nan, 0
    if n == 1:
        return v[0], np.nan, 1
    return v.mean(), stats.t.ppf(0.975, n - 1) * v.std(ddof=1) / np.sqrt(n), n


# ---- one repetition ---------------------------------------------------------
def rep_metrics(rep, warmup_s=WARMUP_S):
    c = rep.config
    algos = [f["algo"] for f in rep.flows]
    tput = throughput(rep)
    t0 = rep.last_join + warmup_s
    win = tput[tput.index >= t0]
    means = [win[f["flow"]].mean() for f in rep.flows]
    same_algo = len(set(algos)) == 1
    late_join = len({f["start_s"] for f in rep.flows}) > 1
    row = {
        "exp": c["exp"], "setting": rep.dir.split("/")[-2], "rep": c["rep"],
        "profile": c["profile"], "algos": "+".join(algos), "bw_mbps": c["bw_mbps"],
        "rtt_ms": c["rtt_ms"], "buf_bdp": c["buf_bdp"], "dur_s": c["dur_s"],
        "window_start_s": t0,
        "utilization": utilization(win, c["bw_mbps"]),
        # Jain's index is for flows of the same algorithm (plan doc).
        "jain": jain(means) if same_algo and len(means) > 1 else np.nan,
        "ratio_to_reno": ratio_to_reno(means, algos),
        # Convergence: same algorithm, and a flow that joins later.
        "convergence_s": (convergence_time(tput, rep.last_join)
                          if same_algo and late_join else np.nan),
        # Background traffic (Mbit/s over the whole run; 0 if none). utilization above
        # counts only the measured flows.
        "bg_mbps": rep.summary.get("bg_mbps", 0.0),
        "steal_pct_max": rep.summary.get("steal_pct_max"),
        "checks_ok": all(rep.summary["checks"].values()),
    }
    for f, m in zip(rep.flows, means):
        g = flow_grid(rep, f["flow"])
        row[f"flow{f['flow']}_mbps"] = m
        row[f"flow{f['flow']}_loss_cuts"] = loss_cuts(g.ssthresh)
    return row


METRICS = ["utilization", "jain", "ratio_to_reno", "convergence_s"]


def summarize(per_rep):
    """Mean and 95% CI across repetitions of each setting."""
    rows = []
    keys = ["exp", "setting", "profile", "algos", "bw_mbps", "rtt_ms", "buf_bdp"]
    for k, g in per_rep.groupby(keys, sort=False):
        row = dict(zip(keys, k))
        row["reps"] = len(g)
        for m in METRICS:
            mean, hw, n = mean_ci95(g[m])
            row[m] = mean
            row[f"{m}_ci95"] = hw
            if m == "convergence_s":
                row["converged_reps"] = n
        row["all_checks_ok"] = bool(g.checks_ok.all())
        rows.append(row)
    return pd.DataFrame(rows)
