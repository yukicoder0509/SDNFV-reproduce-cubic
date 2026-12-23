#!/usr/bin/env python3
"""Run one experiment setting, with repeats (PLAN.md step 3).

    run.py --exp R2-P --algos reno,cubic --start 0,130 --bw 400 --rtt 82 --buf 1 \\
           --dur 600 --reps 3 --profile P

Algorithms are logical names; the profile picks the kernel module and parameters:
    profile P (paper):  cubic -> cubic_ref, reloaded with beta=819 hystart=0
    profile M (modern): cubic -> built-in cubic, beta=717 hystart=1 (Linux defaults)
    profile M-nohs:     cubic -> cubic_ref, reloaded with beta=717 hystart=0
    reno -> reno in all (SACK is on in every host).
    adaptC -> cubic_ac (kmod/cubic_ac), adaptive C, reloaded with the profile's beta
              and hystart; fixC -> cubic_ac with C pinned to 0.4 (a check against
              cubic). One run can use one of the two, not both.
    adapt  -> cubic_ab (kmod/cubic_ab), adaptive beta, reloaded with the profile's beta
              (used until the first loss) and hystart; fixB -> cubic_ab with beta pinned
              to the profile's beta (a check against cubic). One of the two per run.
    adaptO -> adapt, but the queueing-delay ratio uses the true base RTT (--rtt) instead
              of each flow's own dMin; adaptE -> adapt with the lowest RTT since the
              flow's previous loss as dMin. Tests of why E3's late flow gets more.
    adaptD -> beta = the queueing delay's share of the RTT (0.1 .. 0.5), the cut that
              empties the queue, with each flow's own dMin.

Flow i goes h1 -> h3 (even i) or h2 -> h4 (odd i) on port 5201+i, starts at
--start[i] seconds and runs until --dur, so all flows end together.
--bg 0.15 adds background traffic averaging 15% of --bw in each direction (as in the
paper's section 6.1) for the whole run: short TCP flows (bgtraffic.py) between h1 and h3
and between h2 and h4, using the default cubic. The bottleneck only shapes h1,h2 ->
h3,h4; the reverse flows share the ACK path, which has delay but no rate limit.

Output: results/<exp>/<setting>/rep<n>/
    config.json    every parameter, kernel, CPU, module parameters, host sysctls
    cwnd.csv       t (s from start), flow, cwnd, ssthresh, srtt_us, snd_una, n
    iperf_<i>.json iperf3's report for flow i (per-second throughput)
    cpu.csv        per second: VM busy %, stolen %
    tc.json        bottleneck qdisc counters before and after
    nstat.json     TCP counters of each sender
    summary.json   probe stats, per-flow throughput, checks
    closs.csv      only with adaptC/fixC: one row per loss of a cubic_ac flow:
                   t, flow, state, cwnd, srtt_us, dmin_us, q (queueing delay / dmin,
                   capped at 1), c (the C used from the next epoch on)
    bloss.csv      only with adapt/fixB: one row per loss of a cubic_ab flow:
                   t, flow, state, cwnd, srtt_us, dmin_us, q, b1024 (Linux's beta),
                   beta (the paper's beta = 1 - b1024/1024, used for this loss),
                   dlife_us (the flow's lifetime dMin; = dmin_us except with
                   adaptO/adaptE, where dmin_us is the value q used)
    DONE           written last; a rep with DONE is skipped on rerun
"""
import argparse
import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
import traceback

import pandas as pd

import probe
import topo
import traffic

REPO = os.path.dirname(os.path.abspath(__file__))
KMOD_REF = os.path.join(REPO, "kmod", "cubic_ref")
BASE_PORT = 5201
BG_PORT = 6000                      # outside the probe's port range
BGTRAFFIC = os.path.join(REPO, "bgtraffic.py")

PROFILES = {
    "P": {"cubic": "cubic_ref", "module": "tcp_cubic_ref", "beta": 819, "hystart": 0},
    "M": {"cubic": "cubic", "module": "tcp_cubic", "beta": 717, "hystart": 1},
    # M with only HyStart changed, for the HyStart on/off comparison (E4-M-fixed).
    "M-nohs": {"cubic": "cubic_ref", "module": "tcp_cubic_ref", "beta": 717, "hystart": 0},
}

# Adaptive-C module: logical name -> its c_fixed parameter (0 = adaptive,
# 410 = C pinned to 0.4). beta and hystart come from the profile.
KMOD_AC = os.path.join(REPO, "kmod", "cubic_ac")
AC_ALGOS = {"adaptC": 0, "fixC": 410}
AC_C_RANGE = (205, 614)              # C = 0.2 .. 0.6, scaled by 1024 as in the module
AC_TRACE = "/sys/kernel/tracing/instances/cc-ac"
AC_LINE = re.compile(r"\s(\d+\.\d+): .*?ac_loss sport=(\d+) state=(\d+) cwnd=(\d+) "
                     r"srtt_us=(\d+) dmin_us=(\d+) q1024=(\d+) c1024=(\d+)")

# Adaptive-beta module (plan part 一): logical name -> its parameters; see ab_params().
# beta_fixed: 0 = adaptive, None = pinned to the profile's beta. dmin_us: None = the run's
# base RTT. hystart and the initial beta come from the profile.
KMOD_AB = os.path.join(REPO, "kmod", "cubic_ab")
AB_ALGOS = {
    "adapt": {"beta_fixed": 0, "dmin_us": 0, "dmin_epoch": 0, "drain": 0},
    "fixB": {"beta_fixed": None, "dmin_us": 0, "dmin_epoch": 0, "drain": 0},
    "adaptO": {"beta_fixed": 0, "dmin_us": None, "dmin_epoch": 0, "drain": 0},
    "adaptE": {"beta_fixed": 0, "dmin_us": 0, "dmin_epoch": 1, "drain": 0},
    "adaptD": {"beta_fixed": 0, "dmin_us": 0, "dmin_epoch": 0, "drain": 1},
}
AB_B_RANGE = (717, 922)              # paper's beta = 0.3 .. 0.1, as Linux's beta x1024
AB_B_RANGE_DRAIN = (512, 922)        # adaptD: 0.5 .. 0.1
AB_TRACE = "/sys/kernel/tracing/instances/cc-ab"
AB_LINE = re.compile(r"\s(\d+\.\d+): .*?ab_loss sport=(\d+) dport=(\d+) state=(\d+) cwnd=(\d+) "
                     r"srtt_us=(\d+) dmin_us=(\d+) q1024=(\d+) b1024=(\d+) dlife_us=(\d+)")


# --------------------------------------------------------------------------
# Congestion control setup
# --------------------------------------------------------------------------
def _sysfs(module, param):
    with open(f"/sys/module/{module}/parameters/{param}") as f:
        return f.read().strip()


def reload_module(kmod_dir, module, params):
    """Build the module if needed and load it afresh with these parameters.

    Reload every time: beta_scale (TCP-friendly slope) is computed at load.
    """
    ko = os.path.join(kmod_dir, f"{module}.ko")
    if not os.path.exists(ko):
        subprocess.run(["make", "-C", kmod_dir], check=True, stdout=subprocess.DEVNULL)
    for _ in range(20):                      # sockets may linger a moment
        if not os.path.isdir(f"/sys/module/{module}"):
            break
        if subprocess.run(["sudo", "-n", "rmmod", module],
                          stderr=subprocess.DEVNULL).returncode == 0:
            break
        time.sleep(0.5)
    else:
        raise RuntimeError(f"{module} still in use; cannot reload")
    subprocess.run(["sudo", "-n", "insmod", ko, *(f"{k}={v}" for k, v in params.items())],
                   check=True)
    got = {k: int(_sysfs(module, k)) for k in params}
    if got != params:
        raise RuntimeError(f"{module} parameters are {got}, wanted {params}")


def setup_ac(profile, c_fixed):
    """Load cubic_ac with the profile's beta and hystart; returns its parameters."""
    pr = PROFILES[profile]
    reload_module(KMOD_AC, "tcp_cubic_ac",
                  {"beta": pr["beta"], "hystart": pr["hystart"], "c_fixed": c_fixed})
    params = ("beta", "hystart", "c_fixed", "fast_convergence", "tcp_friendliness",
              "initial_ssthresh", "hystart_detect", "hystart_low_window")
    return {"module": "tcp_cubic_ac", **{k: int(_sysfs("tcp_cubic_ac", k)) for k in params}}


def setup_ab(profile, ab):
    """Load cubic_ab with the profile's beta and hystart; returns its parameters."""
    pr = PROFILES[profile]
    reload_module(KMOD_AB, "tcp_cubic_ab",
                  {"beta": pr["beta"], "hystart": pr["hystart"], **ab})
    params = ("beta", "hystart", *ab, "fast_convergence", "tcp_friendliness",
              "initial_ssthresh", "hystart_detect", "hystart_low_window")
    return {"module": "tcp_cubic_ab", **{k: int(_sysfs("tcp_cubic_ab", k)) for k in params}}


def setup_profile(profile):
    """Make the profile's CUBIC module exist with exactly its parameters."""
    pr = PROFILES[profile]
    if pr["module"] == "tcp_cubic_ref":
        reload_module(KMOD_REF, "tcp_cubic_ref",
                      {"beta": pr["beta"], "hystart": pr["hystart"]})
    else:
        # Built-in cubic: beta/hystart are only reset to defaults, which matches
        # the beta_scale it computed at boot.
        for k in ("beta", "hystart"):
            subprocess.run(["sudo", "-n", "tee", f"/sys/module/tcp_cubic/parameters/{k}"],
                           input=str(pr[k]), text=True, check=True,
                           stdout=subprocess.DEVNULL)
    got = {k: int(_sysfs(pr["module"], k)) for k in ("beta", "hystart")}
    if got != {"beta": pr["beta"], "hystart": pr["hystart"]}:
        raise RuntimeError(f"{pr['module']} parameters are {got}, wanted {pr}")
    params = ("beta", "hystart", "fast_convergence", "tcp_friendliness", "bic_scale",
              "initial_ssthresh", "hystart_detect", "hystart_low_window")
    return {"module": pr["module"], **{k: int(_sysfs(pr["module"], k)) for k in params}}


def kernel_cc(algo, profile):
    if algo in AC_ALGOS:
        return "cubic_ac"
    if algo in AB_ALGOS:
        return "cubic_ab"
    return PROFILES[profile]["cubic"] if algo == "cubic" else algo


def ac_c_fixed(algos):
    """cubic_ac's c_fixed for these flows, or None if no flow uses cubic_ac."""
    vals = {AC_ALGOS[x] for x in algos if x in AC_ALGOS}
    if len(vals) > 1:
        raise ValueError(f"{', '.join(AC_ALGOS)} share one module parameter; "
                         "use only one of them in a run")
    return vals.pop() if vals else None


def ab_params(algos, profile, rtt_ms):
    """cubic_ab's parameters for these flows, or None if no flow uses cubic_ab."""
    names = {x for x in algos if x in AB_ALGOS}
    if len(names) > 1:
        raise ValueError(f"{', '.join(AB_ALGOS)} share the module's parameters; "
                         "use only one of them in a run")
    if not names:
        return None
    ab = dict(AB_ALGOS[names.pop()])
    if ab["beta_fixed"] is None:
        ab["beta_fixed"] = PROFILES[profile]["beta"]
    if ab["dmin_us"] is None:
        ab["dmin_us"] = round(rtt_ms * 1000)
    return ab


def ac_trace_reset(trace=AC_TRACE):
    """Empty a module's loss log and timestamp it like the probe (time.monotonic())."""
    for name, value in (("trace_clock", "mono"), ("trace", "")):
        subprocess.run(["sudo", "-n", "tee", f"{trace}/{name}"], input=value, text=True,
                       check=True, stdout=subprocess.DEVNULL)


def ac_losses(by_port, t0):
    """cubic_ac's per-loss log as a table: t, flow, state, cwnd, srtt_us, dmin_us, q, c."""
    text = subprocess.run(["sudo", "-n", "cat", f"{AC_TRACE}/trace"], check=True,
                          capture_output=True, text=True).stdout
    rows = []
    for m in AC_LINE.finditer(text):
        ts, sport, state, cwnd, srtt, dmin, q, c = m.groups()
        if int(sport) in by_port:                   # skip iperf3 control sockets
            rows.append({"t": round(float(ts) - t0, 6), "flow": by_port[int(sport)],
                         "state": int(state), "cwnd": int(cwnd), "srtt_us": int(srtt),
                         "dmin_us": int(dmin), "q": round(int(q) / 1024, 4),
                         "c": round(int(c) / 1024, 4), "c1024": int(c)})
    cols = ["t", "flow", "state", "cwnd", "srtt_us", "dmin_us", "q", "c", "c1024"]
    return pd.DataFrame(rows, columns=cols)


def ab_losses(flows, t0):
    """cubic_ab's per-loss log: t, flow, state, cwnd, srtt_us, dmin_us, q, b1024, beta.

    Matched on (source port, server port): unlike the source port alone, the pair stays
    unique if two sender namespaces pick the same ephemeral port, and it skips iperf3's
    control sockets.
    """
    by_pair = {(f["sport"], f["port"]): f["flow"] for f in flows}
    text = subprocess.run(["sudo", "-n", "cat", f"{AB_TRACE}/trace"], check=True,
                          capture_output=True, text=True).stdout
    rows = []
    for m in AB_LINE.finditer(text):
        ts, sport, dport, state, cwnd, srtt, dmin, q, b, dlife = m.groups()
        flow = by_pair.get((int(sport), int(dport)))
        if flow is not None:
            rows.append({"t": round(float(ts) - t0, 6), "flow": flow,
                         "state": int(state), "cwnd": int(cwnd), "srtt_us": int(srtt),
                         "dmin_us": int(dmin), "q": round(int(q) / 1024, 4),
                         "b1024": int(b), "beta": round(1 - int(b) / 1024, 4),
                         "dlife_us": int(dlife)})
    cols = ["t", "flow", "state", "cwnd", "srtt_us", "dmin_us", "q", "b1024", "beta",
            "dlife_us"]
    return pd.DataFrame(rows, columns=cols)


# --------------------------------------------------------------------------
# Measurement helpers
# --------------------------------------------------------------------------
class CpuSampler(threading.Thread):
    """Per-second VM CPU busy % and stolen % from /proc/stat."""

    def __init__(self):
        super().__init__(daemon=True)
        self.rows, self._halt = [], threading.Event()

    @staticmethod
    def _read():
        f = [int(x) for x in open("/proc/stat").readline().split()[1:9]]
        user, nice, system, idle, iowait, irq, softirq, steal = f
        return user + nice + system + irq + softirq, steal, sum(f)

    def run(self):
        t0, prev = time.monotonic(), self._read()
        while not self._halt.wait(1.0):
            cur = self._read()
            busy, steal, total = (c - p for c, p in zip(cur, prev))
            self.rows.append({"t": round(time.monotonic() - t0, 2),
                              "busy_pct": round(100 * busy / total, 1),
                              "steal_pct": round(100 * steal / total, 2)})
            prev = cur

    def stop(self):
        self._halt.set()
        self.join()


def nstat(host):
    out = topo.nsx(host, "nstat", "-az", capture=True)
    return {l.split()[0]: int(l.split()[1]) for l in out.splitlines()
            if l and not l.startswith("#")}


def host_sysctls(host):
    keys = ["net.ipv4.tcp_rmem", "net.ipv4.tcp_wmem", "net.ipv4.tcp_no_metrics_save",
            "net.ipv4.tcp_sack", "net.ipv4.tcp_ecn"]
    out = topo.nsx(host, "sysctl", *keys, capture=True)
    return dict(l.split(" = ", 1) for l in out.strip().splitlines())


def socket_ccs(ss_out):
    """{local_port: congestion control} from ss -tinH output."""
    lines, res = ss_out.splitlines(), {}
    for head, info in zip(lines[::2], lines[1::2]):
        res[int(head.split()[3].rsplit(":", 1)[1])] = info.split()[0]
    return res


# --------------------------------------------------------------------------
# One repetition
# --------------------------------------------------------------------------
def flow_plan(algos, starts):
    flows = []
    for i, (algo, start) in enumerate(zip(algos, starts)):
        flows.append({"flow": i, "algo": algo, "start_s": start,
                      "src": topo.SENDERS[i % 2], "dst": topo.RECEIVERS[i % 2],
                      "port": BASE_PORT + i})
    return flows


def run_rep(a, rep_dir):
    p = topo.Params(a.bw, a.rtt, a.buf)
    flows = flow_plan(a.algos, a.start)
    for f in flows:
        f["kernel_cc"] = kernel_cc(f["algo"], a.profile)

    c_fixed = ac_c_fixed(a.algos)
    ab = ab_params(a.algos, a.profile, a.rtt)
    topo.down()                              # also frees cubic_ref for reloading
    module = setup_profile(a.profile)
    module_ac = setup_ac(a.profile, c_fixed) if c_fixed is not None else None
    module_ab = setup_ab(a.profile, ab) if ab else None
    topo.up(p)
    config = {
        "exp": a.exp, "profile": a.profile, "rep": int(os.path.basename(rep_dir)[3:]),
        "bw_mbps": a.bw, "rtt_ms": a.rtt, "buf_bdp": a.buf, "dur_s": a.dur,
        "bdp_bytes": p.bdp_bytes, "queue_bytes": p.queue_bytes, "tbf_burst": p.burst,
        "flows": flows, "module": module, "module_ac": module_ac, "module_ab": module_ab,
        "kernel": platform.release(),
        "cpu": next(l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo")
                    if l.startswith("model name")),
        "host_sysctls": {h: host_sysctls(h) for h in topo.SENDERS},
        # Global only (not visible inside a namespace):
        "core_mem_max": {k: int(open(f"/proc/sys/net/core/{k}").read()) for k in
                         ("rmem_max", "wmem_max")},
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        # Background traffic in each direction: short TCP flows (bgtraffic.py).
        "bg_fraction": a.bg, "bg_mbps_target": a.bg * a.bw,
        "bg_directions": ["forward", "reverse"] if a.bg else [],
    }

    servers = [traffic.server(f["dst"], f["port"]) for f in flows]
    bg_clients = []
    forward = list(zip(topo.SENDERS, topo.RECEIVERS))
    bg_pairs = forward + [(dst, src) for src, dst in forward] if a.bg else []
    if a.bg:
        for h in topo.HOSTS:
            servers.append(traffic.popen_ns(h, sys.executable, BGTRAFFIC, "server",
                                            "--port", str(BG_PORT)))
        time.sleep(0.5)
    tc_before = topo.qdisc_stats()
    cpu = CpuSampler()
    clients, ss_out, timers = [None] * len(flows), [], []

    def sample_ss(host):                     # which algorithm each socket really uses
        ss_out.append(topo.nsx(host, "ss", "-tinH", capture=True))

    if module_ac:
        ac_trace_reset()
    if module_ab:
        ac_trace_reset(AB_TRACE)
    with probe.Probe(os.path.join(rep_dir, "probe_raw.csv"),
                     [f["port"] for f in flows]) as pr:
        cpu.start()
        t0 = time.monotonic()
        for i, (src, dst) in enumerate(bg_pairs):
            bg_clients.append(traffic.popen_ns(
                src, sys.executable, BGTRAFFIC, "client", "--dst", topo.host_ip(dst),
                "--port", str(BG_PORT), "--mbps", str(a.bg * a.bw / 2), "--dur", str(a.dur),
                "--seed", str(1000 * config["rep"] + i)))
        for f in sorted(flows, key=lambda f: f["start_s"]):
            time.sleep(max(0.0, t0 + f["start_s"] - time.monotonic()))
            f["launched_s"] = round(time.monotonic() - t0, 3)
            clients[f["flow"]] = traffic.client(f["src"], f["dst"], f["port"],
                                                a.dur - f["start_s"], f["kernel_cc"])
            # The data socket opens several RTTs after launch (iperf3's control
            # exchange first; ~1.8 s at 246 ms RTT), so look more than once.
            for delay in (2.0, 5.0, 15.0):
                if f["start_s"] + delay < a.dur - 1:
                    timers.append(threading.Timer(delay, sample_ss, [f["src"]]))
                    timers[-1].start()
        results = [traffic.result(c, timeout=a.dur + 60) for c in clients]
        for t in timers:
            t.join()
        bg_stats = [{"src": src, "dst": dst, **json.loads(c.communicate(timeout=60)[0])}
                    for (src, dst), c in zip(bg_pairs, bg_clients)]
    cpu.stop()
    for s in servers[:len(flows)]:          # bg servers run until topo.down()
        s.wait(timeout=10)
    tc_after = topo.qdisc_stats()
    counters = {h: nstat(h) for h in topo.SENDERS}
    topo.down()

    # --- write outputs --------------------------------------------------
    for f, r in zip(flows, results):
        f["sport"] = traffic.data_port(r)
        with open(os.path.join(rep_dir, f"iperf_{f['flow']}.json"), "w") as fh:
            json.dump(r, fh)

    raw = pd.read_csv(os.path.join(rep_dir, "probe_raw.csv"))
    by_port = {f["sport"]: f["flow"] for f in flows}
    cw = raw[raw.sport.isin(by_port)].copy()          # drop iperf3 control sockets
    cw.insert(1, "flow", cw.sport.map(by_port))
    cw["t"] = (cw.t - t0).round(6)
    cw.drop(columns="sport").to_csv(os.path.join(rep_dir, "cwnd.csv"), index=False)
    os.remove(os.path.join(rep_dir, "probe_raw.csv"))
    closs = ac_losses(by_port, t0) if module_ac else None
    if closs is not None:
        closs.drop(columns="c1024").to_csv(os.path.join(rep_dir, "closs.csv"), index=False)
    bloss = ab_losses(flows, t0) if module_ab else None
    if bloss is not None:
        bloss.to_csv(os.path.join(rep_dir, "bloss.csv"), index=False)

    pd.DataFrame(cpu.rows).to_csv(os.path.join(rep_dir, "cpu.csv"), index=False)
    with open(os.path.join(rep_dir, "tc.json"), "w") as fh:
        json.dump({"before": tc_before, "after": tc_after}, fh, indent=1)
    with open(os.path.join(rep_dir, "nstat.json"), "w") as fh:
        json.dump(counters, fh, indent=1)
    with open(os.path.join(rep_dir, "config.json"), "w") as fh:
        json.dump(config, fh, indent=1)

    # --- per-run checks (recorded, not fatal) ----------------------------
    used = {}
    for out in ss_out:
        used.update(socket_ccs(out))
    steal = [r["steal_pct"] for r in cpu.rows]
    summary = {
        "probe": pr.stats,
        "flows": [{"flow": f["flow"], "algo": f["algo"], "kernel_cc": f["kernel_cc"],
                   "cc_seen": used.get(f["sport"]),
                   "mbps": round(r["end"]["sum_received"]["bits_per_second"] / 1e6, 2),
                   "rows": int((cw.flow == f["flow"]).sum())}
                  for f, r in zip(flows, results)],
        "tbf_drops": tc_after["tbf"]["drops"] - tc_before["tbf"]["drops"],
        "netem_drops": tc_after["netem"]["drops"] - tc_before["netem"]["drops"],
        "steal_pct_mean": round(sum(steal) / len(steal), 2) if steal else None,
        "steal_pct_max": max(steal) if steal else None,
        "bg": bg_stats,
        # Per direction: forward shares the bottleneck with the measured flows.
        "bg_mbps": round(sum(b["mbps"] for b in bg_stats if b["src"] in topo.SENDERS), 2),
        "bg_reverse_mbps": round(sum(b["mbps"] for b in bg_stats
                                     if b["src"] in topo.RECEIVERS), 2),
    }
    summary["checks"] = {
        "no_lost_events": pr.stats["lost_events"] == 0,
        "cc_matches_config": all(f["cc_seen"] == f["kernel_cc"] for f in summary["flows"]),
        "netem_no_drops": summary["netem_drops"] == 0,
        "every_flow_has_rows": all(f["rows"] > 0 for f in summary["flows"]),
    }
    if closs is not None:
        for f in summary["flows"]:
            if f["algo"] in AC_ALGOS:
                c = closs[closs.flow == f["flow"]].c
                f.update(losses=len(c), c_mean=round(c.mean(), 4) if len(c) else None,
                         c_min=c.min() if len(c) else None,
                         c_max=c.max() if len(c) else None)
        lo, hi = (c_fixed, c_fixed) if c_fixed else AC_C_RANGE
        summary["checks"]["c_in_range"] = bool(closs.c1024.between(lo, hi).all())
    if bloss is not None:
        for f in summary["flows"]:
            if f["algo"] in AB_ALGOS:
                b = bloss[bloss.flow == f["flow"]].beta
                f.update(losses=len(b), beta_mean=round(b.mean(), 4) if len(b) else None,
                         beta_min=b.min() if len(b) else None,
                         beta_max=b.max() if len(b) else None)
        lo, hi = ([ab["beta_fixed"]] * 2 if ab["beta_fixed"]
                  else AB_B_RANGE_DRAIN if ab["drain"] else AB_B_RANGE)
        summary["checks"]["beta_in_range"] = bool(bloss.b1024.between(lo, hi).all())
    with open(os.path.join(rep_dir, "summary.json"), "w") as fh:
        json.dump(summary, fh, indent=1)
    open(os.path.join(rep_dir, "DONE"), "w").close()
    return summary


# --------------------------------------------------------------------------
def setting_name(a):
    name = f"{'+'.join(a.algos)}_bw{a.bw:g}_rtt{a.rtt:g}_buf{a.buf:g}_dur{a.dur}"
    if any(a.start):
        name += "_start" + "-".join(f"{s:g}" for s in a.start)
    if a.bg:
        name += f"_bg{a.bg:g}"
    return f"{name}_{a.profile}"


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--exp", default="adhoc", help="experiment ID, e.g. R2-P")
    ap.add_argument("--algos", required=True, type=lambda s: s.split(","),
                    help="comma-separated, e.g. cubic,reno")
    ap.add_argument("--start", type=lambda s: [float(x) for x in s.split(",")],
                    help="start offset of each flow in s (default all 0)")
    ap.add_argument("--bw", type=float, default=400, help="Mbit/s (default 400)")
    ap.add_argument("--rtt", type=float, required=True, help="ms")
    ap.add_argument("--buf", type=float, default=1.0, help="x BDP (default 1)")
    ap.add_argument("--dur", type=int, required=True, help="seconds")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--profile", choices=PROFILES, required=True)
    ap.add_argument("--bg", type=float, default=0.0,
                    help="background traffic in each direction as a fraction of --bw, "
                         "e.g. 0.15 (default 0)")
    ap.add_argument("--out", default=os.path.join(REPO, "results"))
    a = ap.parse_args(argv)
    a.start = a.start or [0.0] * len(a.algos)
    if len(a.start) != len(a.algos):
        ap.error("--start needs one offset per algorithm")
    if max(a.start) >= a.dur:
        ap.error("every flow must start before --dur")
    return a


def main(argv=None):
    a = parse_args(argv)
    setting_dir = os.path.join(a.out, a.exp, setting_name(a))
    failed = 0
    for rep in range(1, a.reps + 1):
        rep_dir = os.path.join(setting_dir, f"rep{rep}")
        if os.path.exists(os.path.join(rep_dir, "DONE")):
            print(f"skip  {rep_dir} (done)")
            continue
        os.makedirs(rep_dir, exist_ok=True)
        for leftover in os.listdir(rep_dir):         # partial output of a failed try
            os.remove(os.path.join(rep_dir, leftover))
        print(f"run   {rep_dir}", flush=True)
        try:
            s = run_rep(a, rep_dir)
            flows = ", ".join(f"{f['algo']} {f['mbps']:.0f}" for f in s["flows"])
            bad = [k for k, ok in s["checks"].items() if not ok]
            print(f"done  Mbit/s: {flows}; steal max {s['steal_pct_max']}%"
                  + (f"; FAILED CHECKS: {bad}" if bad else ""), flush=True)
        except Exception:
            failed += 1
            with open(os.path.join(rep_dir, "error.txt"), "w") as fh:
                fh.write(traceback.format_exc())
            print(f"FAIL  {rep_dir}: see error.txt", flush=True)
            topo.down()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
