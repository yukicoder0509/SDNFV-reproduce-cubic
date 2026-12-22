"""Fixed vs adaptive beta (E1-E4): comparison table and figures.

    .venv/bin/python analyze.py                    # first: builds metrics.csv
    .venv/bin/python -m analysis.beta_compare [--results results] [--out docs/figures]

Reads <results>/_analysis/metrics.csv and every adaptive repetition's bloss.csv.
Writes <results>/_analysis/beta_compare.md: per setting, fixed and adaptive means with
95% CIs and Welch's t-test p-value. Writes to --out:
    beta_E1_util.png   utilization vs buffer, per RTT and profile (H1)
    beta_E2_ratio.png  bandwidth ratio to Reno per setting (H2)
    beta_E3_conv.png   convergence time per setting (H2)
    beta_E3_share.png  late flow's throughput / first flow's (1 = fair), per setting
    beta_E1_beta.png   beta used at each loss, per buffer size (what the rule did)
"""
import argparse
import glob
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from scipy import stats  # noqa: E402

from .metrics import mean_ci95  # noqa: E402
from .plots import SAVE  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXED = {"P": "fixed β 0.2", "M": "fixed β 0.3"}
ADAPT = "adaptive β"
COLORS = {"fixed": "#4C72B0", "adapt": "#DD8452"}


def welch_p(a, b):
    a, b = [np.asarray(x.dropna(), dtype=float) for x in (a, b)]
    if len(a) < 2 or len(b) < 2 or (a.std() == 0 and b.std() == 0):
        return np.nan
    return stats.ttest_ind(a, b, equal_var=False).pvalue


def fmt(v, digits, scale=1.0):
    mean, hw, n = mean_ci95(v * scale)
    if n == 0:
        return "–"
    return f"{mean:.{digits}f}" + ("" if np.isnan(hw) else f" ± {hw:.{digits}f}")


def compare(m, exp, fixed_algos, adapt_algos, metric, digits, scale=1.0, other_exp=None):
    """One row per (rtt, buf) of exp: fixed vs adaptive for metric."""
    rows = []
    a_exp = other_exp or exp
    for (rtt, buf), g in m[m.exp == exp].groupby(["rtt_ms", "buf_bdp"]):
        f = g[g.algos == fixed_algos][metric]
        a = m[(m.exp == a_exp) & (m.rtt_ms == rtt) & (m.buf_bdp == buf)
              & (m.algos == adapt_algos)][metric]
        if f.empty and a.empty:
            continue
        diff = (a.mean() - f.mean()) * scale if len(a) and len(f) else np.nan
        rows.append([exp if not other_exp else f"{exp} vs {other_exp}", f"{rtt:g}", f"{buf:g}",
                     fmt(f, digits, scale) + f" (n={f.notna().sum()}/{len(f)})",
                     fmt(a, digits, scale) + f" (n={a.notna().sum()}/{len(a)})",
                     "–" if np.isnan(diff) else f"{diff:+.{digits}f}",
                     "–" if np.isnan(p := welch_p(f, a)) else f"{p:.3f}"])
    return rows


def table(title, rows, first="fixed", second="adaptive"):
    out = [f"\n### {title}\n", f"| exp | RTT ms | buf ×BDP | {first} | {second} | difference | p |",
           "|---|---|---|---|---|---|---|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return out


def bar_figure(m, exps, fixed_of, metric, ylabel, path, scale=1.0, adapt_of=None, ref=None):
    """Grouped bars, one group per (profile, rtt, buf), fixed vs adaptive, with 95% CI."""
    fig, axes = plt.subplots(1, len(exps), figsize=(5.5 * len(exps), 3.6), squeeze=False)
    for ax, exp in zip(axes[0], exps):
        g = m[m.exp == exp]
        keys = sorted({(r, b) for r, b in zip(g.rtt_ms, g.buf_bdp)})
        x = np.arange(len(keys))
        prof = g.profile.iloc[0] if len(g) else "P"
        for i, (algos, kind, label) in enumerate([(fixed_of[exp], "fixed", FIXED[prof]),
                                                   ((adapt_of or {}).get(exp, fixed_of[exp]
                                                    .replace("cubic", "adapt")), "adapt", ADAPT)]):
            vals = [mean_ci95(g[(g.rtt_ms == r) & (g.buf_bdp == b) & (g.algos == algos)][metric]
                              * scale) for r, b in keys]
            means = [v[0] for v in vals]
            err = [0 if np.isnan(v[1]) else v[1] for v in vals]
            ax.bar(x + (i - 0.5) * 0.38, means, 0.38, yerr=err, capsize=3, label=label,
                   color=COLORS[kind])
        if ref is not None:
            ax.axhline(ref, color="grey", ls="--", lw=0.8)
        ax.set_xticks(x, [f"{r:g} ms\n{b:g}×BDP" for r, b in keys], fontsize=8)
        ax.set_title(exp, fontsize=10)
        ax.set_ylabel(ylabel)
        ax.grid(axis="y", alpha=0.3)
        ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(path, **SAVE)
    plt.close(fig)


def util_figure(m, path):
    """H1: utilization vs buffer size, one panel per (profile, RTT)."""
    rtts = sorted(m[m.exp.isin(["E1-P", "E1-M"])].rtt_ms.unique())
    fig, axes = plt.subplots(2, len(rtts), figsize=(4 * len(rtts), 6), sharey=True,
                             squeeze=False)
    for row, exp in enumerate(["E1-P", "E1-M"]):
        prof = exp[-1]
        for col, rtt in enumerate(rtts):
            ax = axes[row][col]
            g = m[(m.exp == exp) & (m.rtt_ms == rtt)]
            for algos, kind, label in [("cubic+cubic", "fixed", FIXED[prof]),
                                       ("adapt+adapt", "adapt", ADAPT)]:
                bufs = sorted(g.buf_bdp.unique())
                vals = [mean_ci95(100 * g[(g.buf_bdp == b) & (g.algos == algos)].utilization)
                        for b in bufs]
                keep = [(b, v) for b, v in zip(bufs, vals) if v[2]]
                if not keep:
                    continue
                ax.errorbar([b for b, _ in keep], [v[0] for _, v in keep],
                            yerr=[0 if np.isnan(v[1]) else v[1] for _, v in keep],
                            marker="o", capsize=3, label=label, color=COLORS[kind])
            ax.set_xscale("log")
            ax.set_xticks([0.1, 0.25, 0.5, 1.0], ["0.1", "0.25", "0.5", "1"])
            ax.set_title(f"{exp}, RTT {rtt:g} ms", fontsize=10)
            ax.set_xlabel("buffer (×BDP)")
            if col == 0:
                ax.set_ylabel("link utilization (%)")
            ax.grid(alpha=0.3)
            ax.legend(fontsize=8, loc="lower right")
    fig.tight_layout()
    fig.savefig(path, **SAVE)
    plt.close(fig)


def beta_losses(results, exp):
    """Every loss of every adaptive repetition of exp, with the setting's buffer and RTT."""
    frames = []
    for d in glob.glob(os.path.join(results, exp, "adapt+*", "rep*")):
        f = os.path.join(d, "bloss.csv")
        if not os.path.exists(f) or not os.path.exists(os.path.join(d, "DONE")):
            continue
        b = pd.read_csv(f)
        setting = d.split("/")[-2]
        b["buf_bdp"] = float(setting.split("_buf")[1].split("_")[0])
        b["rtt_ms"] = float(setting.split("_rtt")[1].split("_")[0])
        b["exp"] = exp
        frames.append(b)
    return pd.concat(frames) if frames else pd.DataFrame()


def beta_figure(results, path):
    """The beta each loss used, per buffer size and profile (E1, all RTTs pooled)."""
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.6), sharey=True)
    out = []
    for ax, exp in zip(axes, ["E1-P", "E1-M"]):
        b = beta_losses(results, exp)
        if b.empty:
            continue
        bufs = sorted(b.buf_bdp.unique())
        ax.boxplot([b[b.buf_bdp == x].beta for x in bufs], showfliers=False)
        ax.set_xticks(range(1, len(bufs) + 1), [f"{x:g}" for x in bufs])
        ax.axhline({"E1-P": 0.2, "E1-M": 0.3}[exp], color="grey", ls="--", lw=0.8,
                   label=FIXED[exp[-1]])
        ax.set_title(f"{exp}: β at each loss (all RTTs)", fontsize=10)
        ax.set_xlabel("buffer (×BDP)")
        ax.set_ylabel("β (window cut fraction)")
        ax.grid(axis="y", alpha=0.3)
        ax.legend(fontsize=8)
        for x in bufs:
            s = b[b.buf_bdp == x]
            out.append([exp, f"{x:g}", f"{len(s)}", f"{s.q.median():.2f}",
                        f"{s.beta.median():.3f}", f"{s.beta.min():.3f}–{s.beta.max():.3f}"])
    fig.tight_layout()
    fig.savefig(path, **SAVE)
    plt.close(fig)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", default=os.path.join(REPO, "results"))
    ap.add_argument("--out", default=os.path.join(REPO, "docs", "figures"))
    a = ap.parse_args()
    m = pd.read_csv(os.path.join(a.results, "_analysis", "metrics.csv"))
    # Flow 1 joins 30 s after flow 0 in E3/E4: their long-run ratio shows a lasting
    # first-comer (< 1) or latecomer (> 1) advantage that convergence_s can miss.
    m["late_over_first"] = m.flow1_mbps / m.flow0_mbps
    os.makedirs(a.out, exist_ok=True)

    md = ["# Fixed vs adaptive β", "",
          "Mean ± 95% CI half-width; n = repetitions with a value / repetitions. "
          "p: Welch's t-test (with 3 repetitions only large differences reach p < 0.05)."]
    for title, exps, fixed, adapt, metric, digits, scale in [
            ("E1 (H1): link utilization (%)", ["E1-P", "E1-M"], "cubic+cubic", "adapt+adapt",
             "utilization", 1, 100),
            ("E1: Jain's index", ["E1-P", "E1-M"], "cubic+cubic", "adapt+adapt", "jain", 3, 1),
            ("E2 (H2): bandwidth ratio to Reno", ["E2-P", "E2-M"], "cubic+reno", "adapt+reno",
             "ratio_to_reno", 2, 1),
            ("E2: link utilization (%)", ["E2-P", "E2-M"], "cubic+reno", "adapt+reno",
             "utilization", 1, 100),
            ("E3 (H2): convergence time (s)", ["E3-P", "E3-M"], "cubic+cubic", "adapt+adapt",
             "convergence_s", 0, 1),
            ("E3: late flow / first flow throughput (1 = fair)", ["E3-P", "E3-M"],
             "cubic+cubic", "adapt+adapt", "late_over_first", 2, 1),
            ("E3: Jain's index", ["E3-P", "E3-M"], "cubic+cubic", "adapt+adapt", "jain", 3, 1),
            ("E3: link utilization (%)", ["E3-P", "E3-M"], "cubic+cubic", "adapt+adapt",
             "utilization", 1, 100)]:
        rows = sum((compare(m, e, fixed, adapt, metric, digits, scale) for e in exps), [])
        md += table(title, rows)

    # E4: adaptive beta, HyStart on (E3-M) vs off (E4-M); and the fixed-beta pair.
    for metric, digits, label in [("convergence_s", 0, "convergence time (s)"),
                                  ("late_over_first", 2, "late flow / first flow throughput"),
                                  ("flow0_first10_retrans", 0, "first flow: retransmits in first 10 s"),
                                  ("flow0_first10_mbps", 0, "first flow: Mbit/s in first 10 s"),
                                  ("flow1_first10_retrans", 0, "second flow: retransmits in first 10 s"),
                                  ("flow1_first10_mbps", 0, "second flow: Mbit/s in first 10 s")]:
        rows = (compare(m, "E3-M", "adapt+adapt", "adapt+adapt", metric, digits,
                        other_exp="E4-M")
                + compare(m, "E3-M", "cubic+cubic", "cubic+cubic", metric, digits,
                          other_exp="E4-M-fixed"))
        md += table(f"E4: {label}", rows, "HyStart on (E3-M)", "HyStart off (E4-M / E4-M-fixed)")

    md += ["\n### β at each loss (E1, all RTTs pooled)\n",
           "| exp | buf ×BDP | losses | median q | median β | β range |", "|---|---|---|---|---|---|"]
    md += ["| " + " | ".join(r) + " |" for r in beta_figure(a.results,
                                                          os.path.join(a.out, "beta_E1_beta.png"))]
    util_figure(m, os.path.join(a.out, "beta_E1_util.png"))
    bar_figure(m, ["E2-P", "E2-M"], {"E2-P": "cubic+reno", "E2-M": "cubic+reno"},
               "ratio_to_reno", "CUBIC : Reno bandwidth", os.path.join(a.out, "beta_E2_ratio.png"))
    bar_figure(m, ["E3-P", "E3-M"], {"E3-P": "cubic+cubic", "E3-M": "cubic+cubic"},
               "convergence_s", "convergence time (s)", os.path.join(a.out, "beta_E3_conv.png"))
    bar_figure(m, ["E3-P", "E3-M"], {"E3-P": "cubic+cubic", "E3-M": "cubic+cubic"},
               "late_over_first", "late flow / first flow throughput",
               os.path.join(a.out, "beta_E3_share.png"), ref=1.0)

    path = os.path.join(a.results, "_analysis", "beta_compare.md")
    with open(path, "w") as f:
        f.write("\n".join(md) + "\n")
    print("\n".join(md))
    print(f"\n-> {path}, figures in {a.out}")


if __name__ == "__main__":
    main()
