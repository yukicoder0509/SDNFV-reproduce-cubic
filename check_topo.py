#!/usr/bin/env python3
"""Checks for the dumbbell (PLAN.md step 1). Builds and tears down its own topology.

    check_topo.py                 # bandwidths 400 and 100 Mbit/s, RTT 40 ms
    check_topo.py --bw 100 --rtt 82 --dur 60

1. Top speed with no rate limit and no delay (decides 400 vs 100 Mbit/s).
For each bandwidth:
2. Idle ping RTT within 5% of the setting.
3. One CUBIC flow reaches >= 90% of the bottleneck rate.
4. All drops happen at tbf: netem and every veth drop nothing.
5. Under load, RTT rises by up to the queue's delay (buf x RTT), and no further.
"""
import argparse
import json
import re
import subprocess
import sys
import time

import topo

SERVER_PORT = 5201
results = []


def report(label, ok, detail):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {detail}", flush=True)


def popen_ns(name, *args):
    return subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", topo.ns(name), *args],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def iperf(src, dst, secs, cc="cubic"):
    """One flow src -> dst; returns receiver-side Mbit/s, skipping 2 s of slow start."""
    srv = popen_ns(dst, "iperf3", "-s", "-1", "-p", str(SERVER_PORT))
    time.sleep(0.5)
    try:
        out = topo.nsx(src, "iperf3", "-c", topo.host_ip(dst), "-p", str(SERVER_PORT),
                       "-t", str(secs), "-O", "2", "-C", cc, "-J", capture=True)
    finally:
        srv.wait(timeout=10)
    return json.loads(out)["end"]["sum_received"]["bits_per_second"] / 1e6


def ping_samples(proc, skip=5):
    out, _ = proc.communicate()
    rtts = [float(m) for m in re.findall(r"time=([\d.]+) ms", out)]
    return rtts[skip:]


def check_bw(bw, rtt, buf, dur):
    p = topo.Params(bw, rtt, buf)
    topo.up(p)
    print(f"\n-- {bw:g} Mbit/s, RTT {rtt:g} ms, buffer {buf:g} x BDP "
          f"({p.queue_bytes} B, up to +{p.max_queue_delay_ms:.1f} ms)")

    # 2. Idle RTT.
    idle = ping_samples(popen_ns("h1", "ping", "-c", "25", "-i", "0.1", topo.host_ip("h3")))
    avg = sum(idle) / len(idle)
    report("idle RTT within 5%", abs(avg - rtt) <= 0.05 * rtt,
           f"avg {avg:.2f} ms vs {rtt:g} ms")

    # 3 + 5. One long flow h1 -> h3 with a ping h2 -> h4 through the same queue.
    n_pings = int((dur - 1) / 0.05)
    pinger = popen_ns("h2", "ping", "-c", str(n_pings), "-i", "0.05", topo.host_ip("h4"))
    mbps = iperf("h1", "h3", dur)
    loaded = ping_samples(pinger, skip=int(3 / 0.05))   # skip slow start
    report("single flow >= 90% of bottleneck", mbps >= 0.9 * bw,
           f"{mbps:.1f} Mbit/s = {100 * mbps / bw:.1f}%")

    full = rtt + p.max_queue_delay_ms
    mx = max(loaded)
    report("loaded RTT stays within base + queue delay (+10%)", mx <= 1.1 * full,
           f"max {mx:.1f} ms, limit {full:.1f} ms")
    report("queue does fill (max RTT > base + half the queue delay)",
           mx >= rtt + 0.5 * p.max_queue_delay_ms,
           f"max {mx:.1f} ms vs {rtt + 0.5 * p.max_queue_delay_ms:.1f} ms")

    # 4. Where the drops happened.
    q = topo.qdisc_stats()
    links = topo.link_drops()
    report("tbf dropped packets", q["tbf"]["drops"] > 0, f"{q['tbf']['drops']} drops")
    report("netem dropped nothing", q["netem"]["drops"] == 0, f"{q['netem']['drops']} drops")
    bad = {k: v for k, v in links.items() if v}
    report("no veth dropped anything", not bad, bad or "all 0")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bw", type=float, nargs="+", default=[400, 100])
    ap.add_argument("--rtt", type=float, default=40)
    ap.add_argument("--buf", type=float, default=1.0)
    ap.add_argument("--dur", type=int, default=30, help="seconds per flow")
    a = ap.parse_args()

    try:
        # 1. Top speed: no tbf, no netem.
        topo.up(topo.Params(0, 0, 0))
        top = iperf("h1", "h3", 10)
        print(f"INFO  top speed, no limits: {top:.0f} Mbit/s")
        for bw in a.bw:
            check_bw(bw, a.rtt, a.buf, a.dur)
    finally:
        topo.down()

    print(f"\n{results.count(True)}/{len(results)} checks passed.")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
