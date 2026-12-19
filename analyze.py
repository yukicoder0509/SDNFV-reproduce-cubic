#!/usr/bin/env python3
"""Rebuild every table and figure from the raw records (PLAN.md step 5).

    analyze.py                     # all finished repetitions under results/
    analyze.py --results DIR --figures R1-P,R2-P,R3-P

Writes <results>/_analysis/:
    metrics.csv    one row per repetition: utilization, Jain, ratio to Reno,
                   convergence time, per-flow Mbit/s and loss cuts, checks
    summary.csv    per setting: mean and 95% CI half-width of each metric
    summary.md     the same, as a readable table
    figures/<exp>/<setting>_rep<n>_{cwnd,tput}.png
Nothing here changes the raw records, so the whole folder can be deleted and rebuilt.
"""
import argparse
import os
import sys

import pandas as pd

from analysis import metrics, plots
from analysis.load import find_reps, load_rep

REPO = os.path.dirname(os.path.abspath(__file__))


def fmt(mean, hw, digits):
    if pd.isna(mean):
        return "–"
    return f"{mean:.{digits}f}" + ("" if pd.isna(hw) else f" ± {hw:.{digits}f}")


def write_markdown(summary, path):
    lines = ["| exp | algos | RTT ms | buf ×BDP | reps | utilization | Jain | Jain (non-Reno) | ratio to Reno "
             "| convergence s | checks |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for _, r in summary.iterrows():
        conv = fmt(r.convergence_s, r.convergence_s_ci95, 0)
        if conv != "–" and r.converged_reps < r.reps:
            conv += f" ({r.converged_reps}/{r.reps} converged)"
        lines.append(
            f"| {r.exp} | {r.algos} | {r.rtt_ms:g} | {r.buf_bdp:g} | {r.reps} "
            f"| {fmt(100 * r.utilization, 100 * r.utilization_ci95, 1)}% "
            f"| {fmt(r.jain, r.jain_ci95, 3)} "
            f"| {fmt(r.jain_non_reno, r.jain_non_reno_ci95, 3)} "
            f"| {fmt(r.ratio_to_reno, r.ratio_to_reno_ci95, 2)} "
            f"| {conv} | {'ok' if r.all_checks_ok else 'FAILED'} |")
    lines.append("\nMean ± 95% CI half-width across repetitions. Window: from the last flow's "
                 f"join + {metrics.WARMUP_S:g} s to the end. Convergence: every flow's "
                 f"{metrics.CONV_WINDOW_S:g} s moving average within ±{100 * metrics.CONV_TOL:g}% "
                 f"of the fair share, held for {metrics.CONV_HOLD_S:g} s.")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", default=os.path.join(REPO, "results"))
    ap.add_argument("--figures", type=lambda s: set(s.split(",")),
                    help="experiment IDs to draw (default: all)")
    a = ap.parse_args()

    reps = find_reps(a.results)
    if not reps:
        sys.exit(f"no finished repetitions under {a.results}")
    out = os.path.join(a.results, "_analysis")
    os.makedirs(out, exist_ok=True)

    rows = []
    for d in reps:
        rep = load_rep(d)
        rows.append(metrics.rep_metrics(rep))
        exp = rep.config["exp"]
        if a.figures is None or exp in a.figures:
            fdir = os.path.join(out, "figures", exp)
            os.makedirs(fdir, exist_ok=True)
            base = os.path.join(fdir, f"{d.split('/')[-2]}_rep{rep.config['rep']}")
            plots.plot_cwnd(rep, base + "_cwnd.png")
            plots.plot_throughput(rep, base + "_tput.png")
        print(f"analyzed {os.path.relpath(d, a.results)}", flush=True)

    per_rep = pd.DataFrame(rows)
    per_rep.to_csv(os.path.join(out, "metrics.csv"), index=False, float_format="%.6g")
    summary = metrics.summarize(per_rep)
    summary.to_csv(os.path.join(out, "summary.csv"), index=False, float_format="%.6g")
    write_markdown(summary, os.path.join(out, "summary.md"))
    print(f"\n{len(per_rep)} repetitions, {len(summary)} settings -> {out}")


if __name__ == "__main__":
    sys.exit(main())
