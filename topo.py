#!/usr/bin/env python3
"""Dumbbell topology from Linux network namespaces (PLAN.md step 1).

    h1 ──┐                                ┌── h3
         r1 ──── data ── [tbf] ────> r2 ──┤
    h2 ──┘ <─── ACKs ── [netem] ──────    └── h4

Senders h1, h2; receivers h3, h4. Two routers, as in the paper's Fig. 7.
- r1 -> r2 (data direction): tbf = the bottleneck. Rate = bandwidth, drop-tail
  queue of buf x BDP bytes.
- r2 -> r1 (ACK direction): netem = the whole RTT as delay. Its queue limit is
  far above anything it will hold, so it never drops.
- Every other link: no rate limit, no delay, no queue (veth default noqueue).

Usage (needs sudo):
    topo.py up --bw 100 --rtt 82 --buf 1.0
    topo.py stats
    topo.py down
"""
import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass, asdict

PREFIX = "cc-"                     # every namespace we create starts with this
HOSTS = ["h1", "h2", "h3", "h4"]
SENDERS, RECEIVERS = ["h1", "h2"], ["h3", "h4"]
MTU = 1500
NETEM_LIMIT = 100_000              # packets; never reached (PLAN.md step 1)
SOCK_BUF_MAX = 128 * 1024 * 1024   # same cap as setup.sh, set per namespace

# Addressing: hN on 10.<side>.<N>.0/24, router-router link on 10.0.0.0/24.
#   h1 10.1.1.2  h2 10.1.2.2  (gateway r1 .1)
#   h3 10.2.3.2  h4 10.2.4.2  (gateway r2 .1)
#   r1 10.0.0.1 <-> r2 10.0.0.2
SIDE = {"h1": ("r1", 1), "h2": ("r1", 1), "h3": ("r2", 2), "h4": ("r2", 2)}


def host_ip(h):
    _, side = SIDE[h]
    return f"10.{side}.{h[1]}.2"


def ns(name):
    return PREFIX + name


# --------------------------------------------------------------------------
# Shell helpers
# --------------------------------------------------------------------------
def sh(*args, check=True, capture=False):
    """Run a command, with sudo when we are not root."""
    cmd = list(args) if os.geteuid() == 0 else ["sudo", "-n", *args]
    r = subprocess.run(cmd, check=False, text=True,
                       stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                       stderr=subprocess.PIPE)
    if check and r.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(args)}\n{r.stderr.strip()}")
    return r.stdout if capture else r.returncode


def nsx(name, *args, **kw):
    """Run a command inside namespace cc-<name>."""
    return sh("ip", "netns", "exec", ns(name), *args, **kw)


# --------------------------------------------------------------------------
# Parameters
# --------------------------------------------------------------------------
@dataclass
class Params:
    bw_mbps: float      # bottleneck rate; 0 = no tbf
    rtt_ms: float       # base round-trip time; 0 = no netem
    buf_bdp: float      # bottleneck queue as a multiple of BDP
    burst_bytes: int = 0  # tbf bucket; 0 = auto (1 ms of traffic, >= 2 MTU)

    @property
    def bdp_bytes(self):
        return int(self.bw_mbps * 1e6 / 8 * self.rtt_ms / 1e3)

    @property
    def queue_bytes(self):
        # Never below 2 packets, or tbf could not hold even one full-size frame.
        return max(int(self.buf_bdp * self.bdp_bytes), 2 * MTU)

    @property
    def burst(self):
        if self.burst_bytes:
            return self.burst_bytes
        return max(int(self.bw_mbps * 1e6 / 8 / 1000), 2 * MTU)

    @property
    def max_queue_delay_ms(self):
        """Extra delay when the bottleneck queue is full."""
        return self.queue_bytes * 8 / (self.bw_mbps * 1e6) * 1e3 if self.bw_mbps else 0.0


# --------------------------------------------------------------------------
# Build / tear down
# --------------------------------------------------------------------------
def existing_namespaces():
    out = sh("ip", "netns", "list", capture=True)
    return [l.split()[0] for l in out.splitlines() if l.startswith(PREFIX)]


def down():
    for n in existing_namespaces():
        # Deleting a namespace does not stop processes inside it (e.g. iperf3).
        pids = sh("ip", "netns", "pids", n, capture=True).split()
        if pids:
            sh("kill", *pids, check=False)
        sh("ip", "netns", "del", n)


def _link(a, a_if, b, b_if):
    """veth pair between namespaces a and b, offloads off on both ends."""
    sh("ip", "link", "add", a_if, "netns", ns(a), "type", "veth",
       "peer", "name", b_if, "netns", ns(b))
    for n, i in ((a, a_if), (b, b_if)):
        nsx(n, "ip", "link", "set", i, "up")
        # Without this, tbf would see 64 KB GSO/GRO bundles, not 1500-byte packets,
        # and its byte limit and drop pattern would be wrong.
        nsx(n, "ethtool", "-K", i, "tso", "off", "gso", "off", "gro", "off")


def _host_sysctls(h):
    # tcp_* sysctls are per namespace; set them in every host explicitly.
    for k, v in [
        ("net.ipv4.tcp_rmem", f"4096 131072 {SOCK_BUF_MAX}"),
        ("net.ipv4.tcp_wmem", f"4096 16384 {SOCK_BUF_MAX}"),
        ("net.ipv4.tcp_no_metrics_save", "1"),   # no cached ssthresh across runs
        ("net.ipv4.tcp_sack", "1"),              # Reno + SACK = the paper's TCP-SACK
        ("net.ipv4.tcp_ecn", "0"),               # drop-tail only, no ECN marks
    ]:
        nsx(h, "sysctl", "-q", "-w", f"{k}={v}")


def set_shaping(p: Params):
    """(Re)apply the tbf and netem qdiscs. Usable on a live topology."""
    nsx("r1", "tc", "qdisc", "del", "dev", "r1-r2", "root", check=False)
    nsx("r2", "tc", "qdisc", "del", "dev", "r2-r1", "root", check=False)
    if p.bw_mbps:
        nsx("r1", "tc", "qdisc", "add", "dev", "r1-r2", "root", "tbf",
            "rate", f"{p.bw_mbps}mbit", "burst", str(p.burst),
            "limit", str(p.queue_bytes))
    if p.rtt_ms:
        nsx("r2", "tc", "qdisc", "add", "dev", "r2-r1", "root", "netem",
            "delay", f"{p.rtt_ms}ms", "limit", str(NETEM_LIMIT))


def up(p: Params):
    down()
    for n in [*HOSTS, "r1", "r2"]:
        sh("ip", "netns", "add", ns(n))
        nsx(n, "ip", "link", "set", "lo", "up")

    _link("r1", "r1-r2", "r2", "r2-r1")
    nsx("r1", "ip", "addr", "add", "10.0.0.1/24", "dev", "r1-r2")
    nsx("r2", "ip", "addr", "add", "10.0.0.2/24", "dev", "r2-r1")

    for h in HOSTS:
        r, side = SIDE[h]
        _link(h, f"{h}-eth0", r, f"{r}-{h}")
        net = f"10.{side}.{h[1]}"
        nsx(h, "ip", "addr", "add", f"{net}.2/24", "dev", f"{h}-eth0")
        nsx(r, "ip", "addr", "add", f"{net}.1/24", "dev", f"{r}-{h}")
        nsx(h, "ip", "route", "add", "default", "via", f"{net}.1")
        _host_sysctls(h)

    for r in ("r1", "r2"):
        nsx(r, "sysctl", "-q", "-w", "net.ipv4.ip_forward=1")
    nsx("r1", "ip", "route", "add", "10.2.0.0/16", "via", "10.0.0.2")
    nsx("r2", "ip", "route", "add", "10.1.0.0/16", "via", "10.0.0.1")

    set_shaping(p)


# --------------------------------------------------------------------------
# Statistics
# --------------------------------------------------------------------------
def qdisc_stats():
    """{'tbf': {...}, 'netem': {...}} from tc's JSON output."""
    out = {}
    for r, dev in (("r1", "r1-r2"), ("r2", "r2-r1")):
        for q in json.loads(nsx(r, "tc", "-s", "-j", "qdisc", "show", "dev", dev,
                                capture=True)):
            if q.get("root") or q.get("parent") in (None, "root"):
                out[q["kind"]] = {k: q.get(k) for k in
                                  ("bytes", "packets", "drops", "overlimits",
                                   "backlog", "qlen")}
    return out


def link_drops():
    """Transmit drops on every veth: these should all stay at 0."""
    drops = {}
    for n in [*HOSTS, "r1", "r2"]:
        for link in json.loads(nsx(n, "ip", "-s", "-j", "link", "show", capture=True)):
            if link["ifname"] == "lo":
                continue
            drops[link["ifname"]] = link["stats64"]["tx"]["dropped"]
    return drops


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("up", help="build the dumbbell (replaces any existing one)")
    u.add_argument("--bw", type=float, required=True, help="bottleneck Mbit/s (0 = none)")
    u.add_argument("--rtt", type=float, required=True, help="base RTT ms (0 = none)")
    u.add_argument("--buf", type=float, default=1.0, help="queue, x BDP (default 1.0)")
    u.add_argument("--burst", type=int, default=0, help="tbf burst bytes (0 = auto)")
    sub.add_parser("down", help="delete all cc-* namespaces")
    sub.add_parser("stats", help="print qdisc and link drop counters")
    a = ap.parse_args()

    if a.cmd == "up":
        p = Params(a.bw, a.rtt, a.buf, a.burst)
        up(p)
        print(json.dumps({**asdict(p), "bdp_bytes": p.bdp_bytes,
                          "queue_bytes": p.queue_bytes, "burst": p.burst,
                          "max_queue_delay_ms": round(p.max_queue_delay_ms, 2)}, indent=2))
    elif a.cmd == "down":
        down()
    elif a.cmd == "stats":
        print(json.dumps({"qdisc": qdisc_stats(), "link_tx_drops": link_drops()}, indent=2))


if __name__ == "__main__":
    sys.exit(main())
