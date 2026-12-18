"""Load one repetition's raw records and put them on regular time grids."""
import glob
import json
import os
from dataclasses import dataclass

import numpy as np
import pandas as pd

GRID = 0.01      # s; cwnd grid (probe rows are event-driven, see PLAN.md step 2)
MSS = 1448


@dataclass
class Rep:
    dir: str
    config: dict
    cwnd: pd.DataFrame          # raw probe rows: t, flow, cwnd, ssthresh, srtt_us, snd_una, n
    cpu: pd.DataFrame
    summary: dict

    @property
    def flows(self):
        return self.config["flows"]

    @property
    def dur(self):
        return self.config["dur_s"]

    @property
    def last_join(self):
        """Time the last flow was launched (all flows active after this)."""
        return max(f.get("launched_s", f["start_s"]) for f in self.flows)


def load_rep(rep_dir):
    def j(name):
        with open(os.path.join(rep_dir, name)) as f:
            return json.load(f)
    return Rep(rep_dir, j("config.json"), pd.read_csv(os.path.join(rep_dir, "cwnd.csv")),
               pd.read_csv(os.path.join(rep_dir, "cpu.csv")), j("summary.json"))


def iperf_intervals(rep, flow):
    """iperf3's per-second records of one flow (times are from that flow's start)."""
    with open(os.path.join(rep.dir, f"iperf_{flow}.json")) as f:
        return [i["sum"] for i in json.load(f)["intervals"]]


def find_reps(results_dir):
    """Every finished repetition under results_dir (has DONE), sorted."""
    return sorted(os.path.dirname(p) for p in
                  glob.glob(os.path.join(results_dir, "*", "*", "rep*", "DONE")))


def unwrap_seq(seq):
    """32-bit TCP sequence numbers -> cumulative bytes from the first value."""
    d = np.diff(np.asarray(seq, dtype=np.int64)) % 2**32
    return np.concatenate([[0], np.cumsum(d)])


def flow_grid(rep, flow, step=GRID):
    """One flow's state on a regular grid, last value carried forward.

    Rows exist only when TCP processes an ACK, and cwnd cannot change between ACKs,
    so the last value is the state at every grid point until the next row.
    Columns: t, cwnd, ssthresh, srtt_us, acked (cumulative bytes acked).
    """
    raw = rep.cwnd[rep.cwnd.flow == flow].sort_values("t")
    raw = raw.assign(acked=unwrap_seq(raw.snd_una))
    t = np.arange(np.ceil(raw.t.iloc[0] / step) * step, rep.dur + step / 2, step)
    idx = np.searchsorted(raw.t.to_numpy(), t, side="right") - 1
    g = raw.iloc[idx][["cwnd", "ssthresh", "srtt_us", "acked"]].reset_index(drop=True)
    g.insert(0, "t", np.round(t, 6))
    return g


def throughput(rep, bin_s=1.0):
    """Per-bin goodput (bytes acked) in Mbit/s: index = bin start (s), column per flow.

    NaN before a flow's first ACK.
    """
    edges = np.arange(0, rep.dur + bin_s / 2, bin_s)
    cols = {}
    for f in rep.flows:
        raw = rep.cwnd[rep.cwnd.flow == f["flow"]].sort_values("t")
        t, acked = raw.t.to_numpy(), unwrap_seq(raw.snd_una)
        i = np.searchsorted(t, edges, side="right") - 1        # last row at or before edge
        at_edge = np.where(i >= 0, acked[np.clip(i, 0, None)], np.nan)
        cols[f["flow"]] = np.diff(at_edge) * 8 / bin_s / 1e6
    return pd.DataFrame(cols, index=pd.Index(edges[:-1], name="t"))
