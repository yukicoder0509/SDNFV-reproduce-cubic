#!/usr/bin/env python3
"""Checks for cwnd recording (PLAN.md step 2). Builds and tears down its own topology.

Runs CUBIC (h1 -> h3) and Reno (h2 -> h4) together through the bottleneck with
the probe on, then checks:
1. The kernel lost no trace events.
2. The probe saw every ACK TCP processed: events = segments received minus ACKs
   merged in the socket backlog (nstat), within 1%. Rows are event-driven, so a
   10 ms bucket with no ACK has no row (cwnd cannot change without an ACK); the
   analysis fills those forward. Bucket coverage and the longest gap are reported.
3. Rate from cwnd x MSS / RTT matches iperf3's throughput within 10%.
4. Rate from bytes acked (snd_una) matches iperf3 within 2%.
5. Each socket really uses the requested algorithm (ss).
6. With the probe running, the flows still fill >= 90% of the bottleneck.
Also reports the probe's CPU use and the VM's stolen CPU time.

    check_probe.py                       # 400 Mbit/s, RTT 82 ms, 60 s
    check_probe.py --bw 100 --dur 30
"""
import argparse
import os
import sys
import time

import numpy as np
import pandas as pd

import probe
import topo
import traffic

FLOWS = [("h1", "h3", 5201, "cubic"), ("h2", "h4", 5202, "reno")]
WARMUP = 10        # seconds excluded from rate comparisons (slow start)
results = []


def report(label, ok, detail):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {detail}", flush=True)


def cpu_times():
    """(busy, steal, total) jiffies summed over all CPUs, from /proc/stat."""
    f = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    user, nice, system, idle, iowait, irq, softirq, steal = f[:8]
    return user + nice + system + irq + softirq, steal, sum(f[:8])


def nstat(host):
    """Absolute TCP counters of a namespace (fresh namespace = counts since start)."""
    out = topo.nsx(host, "nstat", "-az", capture=True)
    return {l.split()[0]: int(l.split()[1]) for l in out.splitlines()
            if l and not l.startswith("#")}


def socket_cc(ss_out, sport):
    """Congestion control of the socket with local port sport, from ss -tinH."""
    lines = ss_out.splitlines()
    for head, info in zip(lines[::2], lines[1::2]):
        if head.split()[3].endswith(f":{sport}"):
            return info.split()[0]
    return None


def unwrap(seq):
    """32-bit sequence numbers -> monotonically increasing byte counts."""
    d = np.diff(seq.to_numpy(dtype=np.int64)) % 2**32
    return np.concatenate([[0], np.cumsum(d)])


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bw", type=float, default=400)
    ap.add_argument("--rtt", type=float, default=82)
    ap.add_argument("--buf", type=float, default=1.0)
    ap.add_argument("--dur", type=int, default=60)
    a = ap.parse_args()
    csv = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results", "check_probe.csv")
    os.makedirs(os.path.dirname(csv), exist_ok=True)

    try:
        topo.up(topo.Params(a.bw, a.rtt, a.buf))
        print(f"-- {a.bw:g} Mbit/s, RTT {a.rtt:g} ms, buffer {a.buf:g} x BDP, {a.dur} s, "
              f"{' + '.join(f[3] for f in FLOWS)}")
        servers = [traffic.server(dst, port) for _, dst, port, _ in FLOWS]
        cpu0 = cpu_times()
        with probe.Probe(csv, [f[2] for f in FLOWS]) as pr:
            t_start = time.monotonic()
            clients = [traffic.client(src, dst, port, a.dur, cc) for src, dst, port, cc in FLOWS]
            time.sleep(WARMUP)
            ss = {src: topo.nsx(src, "ss", "-tinH", "dport", "=", f":{port}", capture=True)
                  for src, _, port, _ in FLOWS}
            res = [traffic.result(c) for c in clients]
        mib = {src: nstat(src) for src, *_ in FLOWS}
        cpu1 = cpu_times()
        for s in servers:
            s.wait(timeout=10)
    finally:
        topo.down()

    st = pr.stats
    busy, steal, total = (b - a_ for a_, b in zip(cpu0, cpu1))
    print(f"INFO  probe: {st['events']} events -> {st['rows']} rows, "
          f"reducer CPU {st['reducer_cpu_s']} s ({100 * st['reducer_cpu_s'] / a.dur:.0f}% of one core)")
    print(f"INFO  VM CPU during run: busy {100 * busy / total:.0f}%, stolen {100 * steal / total:.1f}%")

    # 1. Lost events.
    report("no trace events lost", st["lost_events"] == 0, f"{st['lost_events']} lost")

    df = pd.read_csv(csv)
    total_mbps = 0.0
    for (src, _, port, cc), r in zip(FLOWS, res):
        sport = traffic.data_port(r)
        mss = r["start"].get("tcp_mss_default", 1448)
        f = df[df.sport == sport].copy()
        f["t"] -= t_start
        print(f"\n-- {cc} ({src}, port {sport}, MSS {mss}): {len(f)} rows")

        # 2. Every ACK accounted for. The host's other socket (iperf3 control) gets
        #    only a few dozen segments, inside the 1% margin.
        m = mib[src]
        expect = m["TcpInSegs"] - m.get("TcpExtTCPBacklogCoalesce", 0)
        got = int(df[df.sport == sport].n.sum())
        err = abs(got - expect) / expect
        report("probe saw every processed ACK (within 1%)", err <= 0.01,
               f"{got} events vs {expect} = {m['TcpInSegs']} segments in - "
               f"{m.get('TcpExtTCPBacklogCoalesce', 0)} merged; "
               f"{m.get('TcpExtTCPBacklogDrop', 0)} backlog drops")
        buckets = np.floor(f.t / probe.INTERVAL).astype(int)
        span = buckets.max() - buckets.min() + 1
        late = f[f.t >= WARMUP]
        print(f"INFO  10 ms buckets with a row: {100 * len(f) / span:.1f}%; longest gap "
              f"after {WARMUP} s: {1000 * np.diff(late.t.to_numpy()).max():.0f} ms")

        # iperf3 per-second sender throughput, on the probe's clock.
        iv = pd.DataFrame([{"t0": i["sum"]["start"], "t1": i["sum"]["end"],
                            "mbps": i["sum"]["bits_per_second"] / 1e6}
                           for i in r["intervals"]])
        iv = iv[iv.t0 >= WARMUP]
        ip_mbps = iv.mbps.mean()
        total_mbps += ip_mbps
        w = f[f.t >= WARMUP]

        # 3. cwnd x MSS / RTT, averaged per second like iperf3.
        w = w.assign(rate=w.cwnd * mss * 8 / w.srtt_us, sec=np.floor(w.t).astype(int))
        cw_mbps = w.groupby("sec").rate.mean().mean()
        err = abs(cw_mbps - ip_mbps) / ip_mbps
        report("cwnd/RTT rate within 10% of iperf3", err <= 0.10,
               f"{cw_mbps:.1f} vs {ip_mbps:.1f} Mbit/s ({100 * err:.1f}%)")

        # 4. Bytes acked.
        acked = unwrap(w.snd_una)
        ack_mbps = acked[-1] * 8 / (w.t.iloc[-1] - w.t.iloc[0]) / 1e6
        err = abs(ack_mbps - ip_mbps) / ip_mbps
        report("snd_una rate within 2% of iperf3", err <= 0.02,
               f"{ack_mbps:.1f} vs {ip_mbps:.1f} Mbit/s ({100 * err:.1f}%)")

        # 5. Algorithm actually in use.
        used = socket_cc(ss[src], sport)
        report(f"data socket uses {cc}", used == cc, f"ss shows {used}")

    # 6. Utilization with the probe on.
    report("total throughput >= 90% of bottleneck with probe on", total_mbps >= 0.9 * a.bw,
           f"{total_mbps:.1f} Mbit/s = {100 * total_mbps / a.bw:.1f}%")

    print(f"\n{results.count(True)}/{len(results)} checks passed.")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
