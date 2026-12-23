"""cwnd-vs-time figures in the style of the paper's Fig. 4(a), 5(a), 5(b)."""
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from .load import throughput  # noqa: E402

LABEL = {"cubic": "CUBIC", "reno": "TCP-SACK", "adapt": "CUBIC (adaptive β)",
         "adaptC": "CUBIC (adaptive C)", "fixC": "CUBIC (cubic_ac, C = 0.4)",
         "fixB": "CUBIC (cubic_ab, fixed β)",
         "adaptO": "CUBIC (adaptive β, true base RTT)",
         "adaptE": "CUBIC (adaptive β, per-epoch min RTT)",
         "adaptD": "CUBIC (adaptive β, queue-emptying cut)"}
# Deterministic output: same input -> byte-identical file.
SAVE = {"dpi": 150, "metadata": {"Software": None}}


def _labels(rep):
    algos = [f["algo"] for f in rep.flows]
    out = []
    for f in rep.flows:
        name = LABEL.get(f["algo"], f["algo"])
        if algos.count(f["algo"]) > 1:
            name += f" {algos[:f['flow'] + 1].count(f['algo'])}"
        if f["start_s"]:
            name += f" (joins at {f['start_s']:g} s)"
        out.append(name)
    return out


def _title(rep):
    c = rep.config
    return (f"{c['exp']} rep {c['rep']}: {c['bw_mbps']:g} Mbit/s, RTT {c['rtt_ms']:g} ms, "
            f"buffer {c['buf_bdp']:g}×BDP, profile {c['profile']}")


def plot_cwnd(rep, path):
    """Paper style: time (s) on x, cwnd (packets) on y, one line per flow."""
    fig, ax = plt.subplots(figsize=(8, 4))
    for f, label in zip(rep.flows, _labels(rep)):
        x = rep.cwnd[rep.cwnd.flow == f["flow"]]
        ax.plot(x.t, x.cwnd, drawstyle="steps-post", lw=0.8, label=label)
    ax.set_xlim(0, rep.dur)
    ax.set_ylim(bottom=0)
    ax.set_xlabel("Time (sec)")
    ax.set_ylabel("CWND (packets)")
    ax.set_title(_title(rep), fontsize=9)
    ax.legend(loc="upper left", fontsize=8)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, **SAVE)
    plt.close(fig)


def plot_throughput(rep, path):
    """Per-second goodput per flow, with the bottleneck rate for reference."""
    tput = throughput(rep)
    fig, ax = plt.subplots(figsize=(8, 3))
    for f, label in zip(rep.flows, _labels(rep)):
        ax.plot(tput.index, tput[f["flow"]], lw=0.8, label=label)
    ax.axhline(rep.config["bw_mbps"], color="grey", ls="--", lw=0.8, label="bottleneck")
    ax.set_xlim(0, rep.dur)
    ax.set_ylim(bottom=0)
    ax.set_xlabel("Time (sec)")
    ax.set_ylabel("Throughput (Mbit/s)")
    ax.set_title(_title(rep), fontsize=9)
    ax.legend(loc="upper right", fontsize=8)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, **SAVE)
    plt.close(fig)
