#!/usr/bin/env python3
"""Background traffic: short TCP flows with Poisson arrivals and heavy-tailed sizes.

    bgtraffic.py server --port 6000
    bgtraffic.py client --dst 10.2.3.2 --port 6000 --mbps 30 --dur 600

The client opens connections at random (Poisson) times. Each sends a size drawn from
a truncated Pareto distribution (default: mean 100 KB before truncation, shape 1.2,
at most 10 MB): mostly small transfers with a few large ones. The arrival rate is set
so the offered load averages --mbps. Because these are TCP flows, they react to
congestion and add bursts and losses at the bottleneck.

On exit the client prints JSON stats: flows started/finished, bytes sent, Mbit/s.
run.py starts these inside the namespaces when --bg > 0.
"""
import argparse
import json
import random
import socket
import sys
import threading
import time

CHUNK = 64 * 1024
MAX_ACTIVE = 1000          # safety cap on simultaneous flows


def server(port):
    ls = socket.socket()
    ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ls.bind(("0.0.0.0", port))
    ls.listen(1024)

    def drain(c):
        with c:
            while c.recv(CHUNK):
                pass

    while True:
        c, _ = ls.accept()
        threading.Thread(target=drain, args=(c,), daemon=True).start()


def truncated_pareto_mean(xm, alpha, cap):
    """E[min(X, cap)] for Pareto(xm, alpha), alpha > 1."""
    return (alpha * xm - xm ** alpha * cap ** (1 - alpha)) / (alpha - 1)


def client(dst, port, mbps, dur, mean_kb, alpha, max_mb, seed):
    rng = random.Random(seed)
    xm = mean_kb * 1024 * (alpha - 1) / alpha
    cap = max_mb * 1024 * 1024
    mean_size = truncated_pareto_mean(xm, alpha, cap)
    rate = mbps * 1e6 / 8 / mean_size          # flows per second
    payload = bytes(CHUNK)
    st = {"started": 0, "finished": 0, "failed": 0, "skipped": 0, "bytes": 0}
    lock = threading.Lock()
    active = threading.Semaphore(MAX_ACTIVE)

    def flow(size):
        sent = 0
        try:
            with socket.create_connection((dst, port), timeout=30) as s:
                while sent < size:
                    sent += s.send(payload[:min(CHUNK, size - sent)])
                s.shutdown(socket.SHUT_WR)
            ok = True
        except OSError:
            ok = False
        with lock:
            st["bytes"] += sent
            st["finished" if ok else "failed"] += 1
        active.release()

    t0 = time.monotonic()
    t_next = t0
    while True:
        t_next += rng.expovariate(rate)
        if t_next - t0 >= dur:
            break
        time.sleep(max(0.0, t_next - time.monotonic()))
        size = int(min(xm / rng.random() ** (1 / alpha), cap))
        if not active.acquire(blocking=False):
            st["skipped"] += 1
            continue
        st["started"] += 1
        threading.Thread(target=flow, args=(size,), daemon=True).start()
    elapsed = time.monotonic() - t0
    with lock:
        out = dict(st, elapsed_s=round(elapsed, 2), target_mbps=mbps,
                   mbps=round(st["bytes"] * 8 / elapsed / 1e6, 2),
                   flows_per_s=round(rate, 2), mean_size_bytes=round(mean_size))
    print(json.dumps(out))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("server")
    s.add_argument("--port", type=int, default=6000)
    c = sub.add_parser("client")
    c.add_argument("--dst", required=True)
    c.add_argument("--port", type=int, default=6000)
    c.add_argument("--mbps", type=float, required=True, help="mean offered load")
    c.add_argument("--dur", type=float, required=True, help="seconds")
    c.add_argument("--mean-kb", type=float, default=100)
    c.add_argument("--alpha", type=float, default=1.2)
    c.add_argument("--max-mb", type=float, default=10)
    c.add_argument("--seed", type=int, default=None)
    a = ap.parse_args()
    if a.cmd == "server":
        server(a.port)
    else:
        client(a.dst, a.port, a.mbps, a.dur, a.mean_kb, a.alpha, a.max_mb, a.seed)


if __name__ == "__main__":
    sys.exit(main())
