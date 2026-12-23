"""Figures for the written report (Google Doc, Report tab): two panels side by side.

    .venv/bin/python -m analysis.report_figs --repro RESULTS_WITH_R [--results results]
        [--adaptc RESULTS_WITH_ADAPTC] [--out docs/figures]

Writes report_fig4/5a/5b/6.png (paper-era | modern cwnd, repetition 1), report_E3_cwnd.png
(fixed | adaptive β cwnd), report_E3_share.png (late flow / first flow throughput over the
last 200 s, against the ratio predicted from the logged β or C), report_E1_util.png
(utilization at 0.1×BDP, from RESULTS/_analysis/metrics.csv: run analyze.py first), and
report_E6.png (the queue-emptying cut: share and queueing delay). slide_*.png are the same
plots for the presentation: fewer series, larger text. Also prints the per-setting table
behind report_E3_share.png.
"""
import argparse
import glob
import json
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from .load import load_rep  # noqa: E402
from .metrics import jain, mean_ci95  # noqa: E402
from .plots import SAVE  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLOW = ["#2a78d6", "#eb6834"]                       # first flow, late flow
FOUR = {"reno": ["#86b6ef", "#5598e7", "#2a78d6", "#184f95"],
        "cubic": ["#f7b48f", "#f08a5c", "#eb6834", "#a83f14"]}
INK, MUTED = "#0b0b0b", "#52514e"
LATE = (400, 600)                                   # s; long after both flows are active

plt.rcParams.update({"font.size": 9, "axes.edgecolor": "#c3c2b7", "axes.labelcolor": MUTED,
                     "xtick.color": MUTED, "ytick.color": MUTED, "text.color": INK,
                     "axes.spines.top": False, "axes.spines.right": False,
                     "axes.grid": True, "grid.color": "#e1e0d9", "grid.linewidth": 0.6,
                     "legend.frameon": False, "axes.titlesize": 9.5})


def first_rep(results, exp, algo="*", rtt="*", buf="*"):
    d = sorted(glob.glob(os.path.join(results, exp, f"{algo}_bw*_rtt{rtt}_buf{buf}_*", "rep1")))
    return load_rep(d[0]) if d else None


def cwnd_panel(ax, rep, title, names=None):
    seen = {}
    algos = [f["algo"] for f in rep.flows]
    for f in rep.flows:
        x = rep.cwnd[rep.cwnd.flow == f["flow"]]
        k = seen[f["algo"]] = seen.get(f["algo"], -1) + 1
        many = len(rep.flows) > 2
        name = {"reno": "TCP-SACK", "cubic": "CUBIC"}.get(f["algo"], "CUBIC")
        if many:
            color, label = FOUR[f["algo"]][k], f"{name} ×{algos.count(f['algo'])}" if k == 2 else None
        else:
            color = FLOW[f["flow"]]
            label = names[f["flow"]] if names else (
                name + (f" {k + 1}" if algos.count(f["algo"]) > 1 else "")
                + (f" (joins {f['start_s']:g} s)" if f["start_s"] else ""))
        ax.plot(x.t, x.cwnd, drawstyle="steps-post", lw=0.7, color=color, label=label)
    ax.set_xlim(0, rep.dur)
    ax.set_title(title, loc="left")
    ax.set_xlabel("time (s)")
    leg = ax.legend(loc="upper right", fontsize="small", handlelength=1.2, borderaxespad=0.1)
    for h in leg.get_lines():
        h.set_linewidth(2)


def cwnd_pair(reps, titles, path, ymax, names=None, size=(9, 2.7)):
    """Two cwnd panels on one y scale. ymax cuts off the first seconds' slow-start spike."""
    fig, axes = plt.subplots(1, 2, figsize=size, sharey=True)
    for ax, rep, title in zip(axes, reps, titles):
        cwnd_panel(ax, rep, title, names)
    axes[0].set_ylim(0, ymax)
    axes[0].set_ylabel("cwnd (packets)")
    fig.tight_layout()
    fig.savefig(path, **SAVE)
    plt.close(fig)


def catchup(first, late, joined, share=0.8, win=30):
    """Seconds after joining until the late flow has 80% of the first flow's throughput (30 s
    windows; the window's start counts). NaN if it never does."""
    r = [late[t:t + win].sum() / first[t:t + win].sum()
         for t in range(int(joined), len(first) - win)]
    hit = np.flatnonzero(np.array(r) >= share)
    return hit[0] if len(hit) else np.nan


def queue_ms(path, rtt):
    """The first flow's smoothed RTT above the base RTT, time-averaged over LATE."""
    x = pd.read_csv(path, usecols=["t", "flow", "srtt_us"])
    x = x[(x.flow == 0) & x.t.between(*LATE)]
    return np.interp(np.arange(LATE[0], LATE[1] - 1, 0.1), x.t, x.srtt_us / 1e3).mean() - rtt


def late_shares(results, exps):
    """Per repetition: late/first throughput in LATE, and W ∝ C/β predicted from the logs."""
    rows = []
    for exp in exps:
        for done in sorted(glob.glob(os.path.join(results, exp, "*", "rep*", "summary.json"))):
            d = os.path.dirname(done)
            with open(os.path.join(d, "config.json")) as fh:
                c = json.load(fh)
            m, series = [], []
            for f in c["flows"][:2]:
                with open(os.path.join(d, f"iperf_{f['flow']}.json")) as fh:
                    iv = [i["sum"] for i in json.load(fh)["intervals"]]
                t0 = f.get("launched_s", f["start_s"])
                m.append(np.mean([i["bits_per_second"] / 1e6 for i in iv
                                  if LATE[0] <= t0 + i["start"] < LATE[1]]))
                series.append(np.interp(np.arange(c["dur_s"] - 10), [t0 + i["start"] for i in iv],
                                        [i["bits_per_second"] for i in iv], left=0))
            row = {"profile": c["profile"], "algo": c["flows"][0]["algo"], "rtt": c["rtt_ms"],
                   "buf": c["buf_bdp"], "rep": c["rep"], "ratio": m[1] / m[0], "jain": jain(m),
                   "util": 100 * sum(m) / c["bw_mbps"], "predicted": np.nan,
                   "catchup_s": catchup(*series, c["flows"][1]["start_s"]),
                   "queue_ms": queue_ms(os.path.join(d, "cwnd.csv"), c["rtt_ms"])}
            for log, v in (("bloss.csv", "beta"), ("closs.csv", "c")):
                p = os.path.join(d, log)
                if os.path.exists(p):
                    b = pd.read_csv(p)
                    b = b[b.t >= 100]
                    first, late = (b[b.flow == i][v].mean() for i in (0, 1))
                    row["predicted"] = first / late if v == "beta" else late / first
                    row["first"], row["late"] = first, late
                    dm = b.dlife_us if "dlife_us" in b else b.dmin_us
                    row["dmin_late_ms"] = dm[b.flow == 1].median() / 1e3
                    row["q_dmin_late_ms"] = b.dmin_us[b.flow == 1].median() / 1e3
            rows.append(row)
    return pd.DataFrame(rows)


SHARE = [("cubic", "fixed β", "#2a78d6", "o"), ("adapt", "adaptive β", "#eb6834", "s"),
         ("adaptO", "adaptive β, true base RTT", "#1baf7a", "^"),
         ("adaptE", "adaptive β, per-epoch min RTT", "#eda100", "D"),
         ("adaptD", "adaptive β, queue-emptying cut", "#4a3aa7", "v")]
E5_ALGOS = ("cubic", "adapt", "adaptO", "adaptE")


def share_panel(ax, s, only, col="ratio", predicted=True):
    """One value per run (col) at 1 x BDP: mean, 95% CI, every repetition; with col = ratio
    also the ratio predicted from the logged β."""
    s = s[(s.buf == 1) & s.profile.isin(["P", "M"])]
    groups = [(r, p) for r in (82, 246) for p in ("P", "M")]
    algos = [a for a in SHARE if a[0] in only and (s.algo == a[0]).any()]
    w = 0.8 / len(algos)
    for j, (algo, label, color, marker) in enumerate(algos):
        for i, (rtt, prof) in enumerate(groups):
            g = s[(s.algo == algo) & (s.rtt == rtt) & (s.profile == prof)]
            if g.empty:
                continue
            x = i - 0.4 + w * (j + 0.5)
            mean, hw, _ = mean_ci95(g[col])
            ax.errorbar(x, mean, yerr=0 if np.isnan(hw) else hw, color=color, marker=marker,
                        ms=8, mec="white", mew=1, capsize=3, lw=2,
                        label=label if i == 0 else None)
            ax.scatter([x + 0.07] * len(g), g[col], s=9, color=color, alpha=0.55, lw=0)
            if predicted and col == "ratio" and g.predicted.notna().any():
                ax.plot([x - 0.07, x + 0.07], [g.predicted.mean()] * 2, color=INK, lw=1.5,
                        label="predicted from logged β" if (i, algo) == (0, "adapt") else None)
    ax.set_xticks(range(len(groups)),
                  [f"RTT {r} ms\n{'paper-era (P)' if p == 'P' else 'modern (M)'}"
                   for r, p in groups])
    ax.grid(axis="x", visible=False)


def share_figure(s, path, only=E5_ALGOS, size=(9, 3.0), ncols=3):
    """Late flow's share at 1 x BDP."""
    fig, ax = plt.subplots(figsize=size)
    ax.axhline(1, color=MUTED, lw=1, ls="--")
    share_panel(ax, s, only)
    ax.set_ylabel("late flow / first flow\nthroughput, 400–600 s")
    ax.set_ylim(0.5, None)
    ax.legend(ncols=ncols, fontsize="small", loc="lower center", bbox_to_anchor=(0.5, 1.0))
    fig.tight_layout()
    fig.savefig(path, **SAVE)
    plt.close(fig)


def drain_figure(s, path, only=("cubic", "adapt", "adaptD"), size=(9, 3.0)):
    """E6 at 1 x BDP: the late flow's share, and the queueing delay as a share of the RTT."""
    s = s.assign(queue_rtt=s.queue_ms / s.rtt)
    fig, axes = plt.subplots(1, 2, figsize=size)
    axes[0].axhline(1, color=MUTED, lw=1, ls="--")
    share_panel(axes[0], s, only, predicted=False)
    axes[0].set_ylim(0.5, None)
    axes[0].set_title("late / first flow throughput, 400–600 s", loc="left")
    share_panel(axes[1], s, only, "queue_rtt")
    axes[1].set_ylim(0, 1)
    axes[1].set_title("mean queueing delay / base RTT", loc="left")
    for ax in axes:
        ax.set_xticks(range(4), [f"{r} ms\n{p}" for r in (82, 246) for p in "PM"])
    fig.legend(*axes[0].get_legend_handles_labels(), ncols=len(only), fontsize="small",
               loc="upper center")
    fig.tight_layout(rect=(0, 0, 1, 0.91))
    fig.savefig(path, **SAVE)
    plt.close(fig)


def util_figure(m, path, only=E5_ALGOS, size=(9, 2.7)):
    """Link utilization at 0.1 x BDP: mean, 95% CI, and every repetition."""
    m = m[m.exp.isin([f"{e}-{p}" for e in ("E1", "E5-util", "E6-util") for p in "PM"])
          & (m.buf_bdp == 0.1)]
    m = m.assign(algo=m.algos.str.split("+").str[0])
    rtts = [10, 40, 80]
    algos = [a for a in SHARE if a[0] in only and (m.algo == a[0]).any()]
    fig, axes = plt.subplots(1, 2, figsize=size, sharey=True)
    w = 0.7 / len(algos)
    for ax, prof, title in zip(axes, "PM", ("Paper-era (fixed β = 0.2)", "Modern (fixed β ≈ 0.3)")):
        ax.axhline(100 * 1448 / 1514, color=MUTED, lw=1, ls="--")   # headers take the rest
        for j, (algo, label, color, marker) in enumerate(algos):
            for i, rtt in enumerate(rtts):
                u = 100 * m[(m.algo == algo) & (m.rtt_ms == rtt) & (m.profile == prof)].utilization
                if u.empty:
                    continue
                x = i - 0.35 + w * (j + 0.5)
                mean, hw, _ = mean_ci95(u)
                ax.errorbar(x, mean, yerr=0 if np.isnan(hw) else hw, color=color, marker=marker,
                            ms=7, mec="white", mew=1, capsize=3, lw=2,
                            label=label if i == 0 else None)
                ax.scatter([x + 0.08] * len(u), u, s=9, color=color, alpha=0.55, lw=0)
        ax.set_xticks(range(3), [f"RTT {r} ms" for r in rtts])
        ax.grid(axis="x", visible=False)
        ax.set_title(title, loc="left")
    axes[0].set_ylabel("link utilization (%)\nbuffer 0.1×BDP")
    fig.legend(*axes[0].get_legend_handles_labels(), ncols=len(algos), fontsize="small",
               loc="upper center")
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    fig.savefig(path, **SAVE)
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", default=os.path.join(REPO, "results"))
    ap.add_argument("--repro", help="results folder that has the R experiments")
    ap.add_argument("--adaptc", help="results folder that has E3's adaptC runs (table only)")
    ap.add_argument("--out", default=os.path.join(REPO, "docs", "figures"))
    a = ap.parse_args()
    out = lambda name: os.path.join(a.out, name)  # noqa: E731
    if a.repro:
        for name, exps, ymax, setup in [
                ("report_fig4", ("R3-P-bg", "R3-M-bg"), 20000, "RTT 246 ms, 15% bg"),
                ("report_fig5a", ("R1-P", "R1-M"), 700, "RTT 8 ms"),
                ("report_fig5b", ("R2-P-2MB", "R2-M"), 6500, "RTT 82 ms"),
                ("report_fig6", ("R4-P", "R4-M"), 2000, "RTT 40 ms")]:
            reps = [first_rep(a.repro, e) for e in exps]
            titles = [f"{kind}: {setup}, {r.config['buf_bdp']:g}×BDP ({r.config['exp']})"
                      for kind, r in zip(("Paper-era", "Modern"), reps)]
            cwnd_pair(reps, titles, out(name + ".png"), ymax)
    reps = [first_rep(a.results, "E3-P", x, "82", "1") for x in ("cubic+cubic", "adapt+adapt")]
    cwnd_pair(reps, ["Fixed β = 0.2 (E3-P, RTT 82 ms, 1×BDP)", "Adaptive β (same setting)"],
              out("report_E3_cwnd.png"), 6500, ["first flow", "late flow (joins 30 s)"])
    s = late_shares(a.results, [f"{e}-{p}" for e in ("E3", "E5", "E6", "E6-b025")
                                for p in "PM"])
    m = pd.read_csv(os.path.join(a.results, "_analysis", "metrics.csv"))
    share_figure(s, out("report_E3_share.png"))
    util_figure(m, out("report_E1_util.png"))
    if (s.algo == "adaptD").any():
        drain_figure(s, out("report_E6.png"))
    with plt.rc_context({"font.size": 13, "axes.titlesize": 13, "savefig.transparent": True}):
        cwnd_pair(reps, ["Fixed β = 0.2", "Adaptive β"], out("slide_E3_cwnd.png"), 6500,
                  ["first flow", "late flow (joins 30 s)"], (9, 3.0))
        util_figure(m, out("slide_E1_util.png"), ("cubic", "adapt"), (9, 3.2))
        share_figure(s, out("slide_E5_share.png"), ("cubic", "adapt", "adaptO"), (9, 3.2), 2)
        if (s.algo == "adaptD").any():
            drain_figure(s, out("slide_E6.png"), size=(9, 3.2))
    if a.adaptc:
        s = pd.concat([s, late_shares(a.adaptc, ["E3-P", "E3-M"])])
    for k, g in s.groupby(["buf", "rtt", "profile", "algo"]):
        m, hw, n = mean_ci95(g.ratio)
        print(*k, f"n={n} ratio {m:.2f} ± {hw:.2f} [{g.ratio.min():.2f}, {g.ratio.max():.2f}]",
              f"predicted {g.predicted.mean():.2f} first {g['first'].mean():.3f}",
              f"late {g['late'].mean():.3f} dMin {g.dmin_late_ms.mean():.0f} ms",
              f"jain {g.jain.mean():.3f} util {g.util.mean():.1f}",
              f"catch-up {g.catchup_s.mean():.0f} s [{g.catchup_s.min():.0f}, "
              f"{g.catchup_s.max():.0f}] queue {g.queue_ms.mean():.0f} ms")


if __name__ == "__main__":
    main()
