"""Metrics on made-up data with known answers (PLAN.md step 5 checks)."""
import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from analysis import metrics as m  # noqa: E402
from analysis.load import Rep, flow_grid, throughput, unwrap_seq  # noqa: E402


# ---- Jain's index (the plan doc's two cases) --------------------------------
def test_jain_equal_shares_is_1():
    assert m.jain([100, 100]) == pytest.approx(1.0)


def test_jain_one_flow_takes_all_is_half():
    assert m.jain([200, 0]) == pytest.approx(0.5)


def test_jain_n_flows_one_takes_all_is_1_over_n():
    assert m.jain([400, 0, 0, 0]) == pytest.approx(0.25)


# ---- utilization, ratio --------------------------------------------------------
def test_utilization_sums_flows():
    tput = pd.DataFrame({0: [150.0, 250.0], 1: [150.0, 50.0]})
    assert m.utilization(tput, 400) == pytest.approx(0.75)


def test_ratio_to_reno():
    assert m.ratio_to_reno([300, 100], ["cubic", "reno"]) == pytest.approx(3.0)
    assert np.isnan(m.ratio_to_reno([200, 200], ["cubic", "cubic"]))


def test_jain_non_reno_uses_only_the_other_flows():
    algos = ["reno", "reno", "cubic", "cubic"]
    assert m.jain_non_reno([10, 90, 100, 100], algos) == pytest.approx(1.0)
    assert m.jain_non_reno([10, 90, 200, 0], algos) == pytest.approx(0.5)
    assert np.isnan(m.jain_non_reno([100, 300], ["reno", "cubic"]))
    assert np.isnan(m.jain_non_reno([200, 200], ["cubic", "cubic"]))


# ---- convergence ------------------------------------------------------------
def tput_two_flows(converge_at, n=200):
    """Flow 0 has everything until flow 1 joins at t=50; they meet at converge_at."""
    t = np.arange(n, dtype=float)
    a = np.where(t < 50, 400, np.interp(t, [50, converge_at], [400, 200]))
    b = np.where(t < 50, np.nan, np.interp(t, [50, converge_at], [0, 200]))
    return pd.DataFrame({0: a, 1: b}, index=pd.Index(t, name="t"))


def test_convergence_time_found():
    # +-10% of fair share (200) is reached when flow 1 > 180: t = 50 + 0.9*(c-50).
    c = m.convergence_time(tput_two_flows(converge_at=110), join_t=50, window_s=1)
    assert c == pytest.approx(0.9 * 60, abs=1)


def test_convergence_ignores_brief_crossing():
    # Equal shares for 15 s at t=20, apart again, then equal for good from t=100.
    t = np.arange(200.0)
    eq = ((t >= 20) & (t < 35)) | (t >= 100)
    tp = pd.DataFrame({0: np.where(eq, 200, 300), 1: np.where(eq, 200, 100)}, index=t)
    assert m.convergence_time(tp, 0, window_s=1, hold_s=1) == 20
    assert m.convergence_time(tp, 0, window_s=1, hold_s=30) == 100


def test_convergence_too_late_to_hold_is_never():
    t = np.arange(100.0)
    eq = t >= 80                                  # only 20 s left
    tp = pd.DataFrame({0: np.where(eq, 200, 300), 1: np.where(eq, 200, 100)}, index=t)
    assert np.isnan(m.convergence_time(tp, 0, window_s=1, hold_s=30))


def test_convergence_never():
    t = pd.DataFrame({0: [300.0] * 100, 1: [100.0] * 100}, index=np.arange(100.0))
    assert np.isnan(m.convergence_time(t, join_t=0))


def test_startup_counts_only_first_seconds():
    iv = [{"end": s + 1.0, "bytes": 1.25e6, "retransmits": 2} for s in range(30)]
    assert m.startup(iv) == (pytest.approx(10.0), 20)


# ---- loss cuts, CI ----------------------------------------------------------
def test_loss_cuts_ignore_increases():
    # first loss (from "not set"), a cwnd-validation raise, then two cuts
    assert m.loss_cuts([2147483647, 800, 900, 720, 720, 576]) == 3


def test_mean_ci95_known_values():
    mean, hw, n = m.mean_ci95([1, 2, 3])
    assert (mean, n) == (2, 3)
    assert hw == pytest.approx(4.302653 * 1 / np.sqrt(3), rel=1e-5)


def test_mean_ci95_single_value_has_no_interval():
    mean, hw, n = m.mean_ci95([5.0, np.nan])
    assert (mean, n) == (5.0, 1) and np.isnan(hw)


# ---- loading: sequence wrap, grid, throughput -------------------------------
def test_unwrap_seq_across_2_32():
    seq = [2**32 - 1000, 2**32 - 1, 500]
    assert list(unwrap_seq(seq)) == [0, 999, 1500]


def fake_rep():
    # One flow acking 1250 bytes every 10 ms = 1 Mbit/s, starting near the 32-bit wrap.
    t = np.arange(0.005, 3.0, 0.01)
    una = (2**32 - 10_000 + 1250 * np.arange(len(t))) % 2**32
    cw = pd.DataFrame({"t": t, "flow": 0, "cwnd": 10, "ssthresh": 2147483647,
                       "srtt_us": 40000, "snd_una": una, "n": 1})
    cfg = {"dur_s": 3, "flows": [{"flow": 0, "algo": "cubic", "start_s": 0}]}
    return Rep("x/y/rep1", cfg, cw, pd.DataFrame(), {})


def test_throughput_from_snd_una():
    tp = throughput(fake_rep())
    # first bin starts at the first ACK (t=0.005), so it has 99 of 100 increments
    assert tp[0].iloc[1:].to_numpy() == pytest.approx([1.0, 1.0])


def test_flow_grid_carries_last_value_forward():
    rep = fake_rep()
    rep.cwnd = rep.cwnd.iloc[[0, 50]].assign(cwnd=[10, 20])   # rows at 0.005 and 0.505 s
    g = flow_grid(rep, 0)
    assert g.t.iloc[1] - g.t.iloc[0] == pytest.approx(0.01)
    assert (g[g.t < 0.505].cwnd == 10).all() and (g[g.t >= 0.505].cwnd == 20).all()
