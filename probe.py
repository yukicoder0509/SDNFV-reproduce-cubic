#!/usr/bin/env python3
"""Record cwnd, ssthresh and RTT of sender sockets every 10 ms (PLAN.md step 2).

Source: the tcp:tcp_probe tracepoint, which fires on every segment a socket
receives, i.e. every ACK on the sender side. So there are no polling gaps.

Pipeline:  sudo cat trace_pipe  ->  probe.py reduce  ->  cwnd.csv
  - A private ftrace instance (instances/cc-probe), so global tracing is untouched.
  - Kernel-side filter: only sockets whose remote port is an iperf3 server port,
    i.e. the senders (h1, h2) receiving ACKs.
  - The reducer keeps the last event of each flow in each 10 ms bucket. That cuts
    ~17k events/s per 400 Mbit/s flow to 100 rows/s, so a 600 s run is a few MB.

Output CSV columns:
  t        CLOCK_MONOTONIC seconds of the last event in the bucket (= time.monotonic())
  sport    sender's local port (matches iperf3's local_port)
  cwnd     snd_cwnd, packets
  ssthresh packets (2147483647 = not set yet)
  srtt_us  smoothed RTT, microseconds
  snd_una  first unacknowledged sequence number (32-bit, wraps), for bytes acked
  n        events seen in the bucket

Usage from Python:
    with Probe("results/x/cwnd.csv", ports=range(5201, 5205)) as pr:
        ... run flows ...
    pr.stats   # dict: events, rows, lost events, reducer CPU seconds
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time

TRACEFS = "/sys/kernel/tracing"
INSTANCE = f"{TRACEFS}/instances/cc-probe"
BUFFER_KB = 16384          # per CPU
INTERVAL = 0.010           # seconds per output row

LINE = re.compile(
    r"\s(\d+\.\d+): tcp_probe: .*? src=[^ ]+:(\d+) .*?"
    r"snd_una=0x([0-9a-f]+) snd_cwnd=(\d+) ssthresh=(\d+) snd_wnd=\d+ srtt=(\d+)")


def _sudo(*args, input=None, capture=False):
    r = subprocess.run(["sudo", "-n", *args], input=input, text=True, check=True,
                       stdout=subprocess.PIPE if capture else subprocess.DEVNULL)
    return r.stdout


def _write(path, value):
    _sudo("tee", path, input=str(value))


def _exists(path):
    return subprocess.run(["sudo", "-n", "test", "-d", path]).returncode == 0


def _read(path):
    return _sudo("cat", path, capture=True)


class Probe:
    def __init__(self, out_csv, ports, interval=INTERVAL):
        self.out_csv = out_csv
        self.ports = list(ports)
        self.interval = interval
        self.stats = {}

    # -- tracing instance ------------------------------------------------
    def _setup(self):
        _sudo("mkdir", "-p", INSTANCE)
        _write(f"{INSTANCE}/tracing_on", 0)
        _write(f"{INSTANCE}/trace_clock", "mono")        # same clock as time.monotonic()
        _write(f"{INSTANCE}/buffer_size_kb", BUFFER_KB)
        _write(f"{INSTANCE}/trace", "")                   # clear old events
        lo, hi = min(self.ports), max(self.ports)
        _write(f"{INSTANCE}/events/tcp/tcp_probe/filter",
               f"family == 2 && dport >= {lo} && dport <= {hi}")
        _write(f"{INSTANCE}/events/tcp/tcp_probe/enable", 1)

    def _lost_events(self):
        """Events the kernel dropped because the reader fell behind (should be 0)."""
        lost = 0
        for cpu in _sudo("ls", f"{INSTANCE}/per_cpu", capture=True).split():
            text = _read(f"{INSTANCE}/per_cpu/{cpu}/stats")
            for key in ("overrun", "dropped events"):
                m = re.search(rf"^{key}: (\d+)", text, re.M)
                lost += int(m.group(1)) if m else 0
        return lost

    def _teardown(self):
        _write(f"{INSTANCE}/tracing_on", 0)
        _write(f"{INSTANCE}/events/tcp/tcp_probe/enable", 0)
        _sudo("rmdir", INSTANCE)

    # -- start / stop ----------------------------------------------------
    def start(self):
        if _exists(INSTANCE):                # left over from a crashed run
            self._teardown()
        self._setup()
        self.reader = subprocess.Popen(["sudo", "-n", "cat", f"{INSTANCE}/trace_pipe"],
                                       stdout=subprocess.PIPE)
        self.reducer = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "reduce",
             "--out", self.out_csv, "--interval", str(self.interval)],
            stdin=self.reader.stdout, stdout=subprocess.PIPE, text=True)
        self.reader.stdout.close()           # reducer owns the pipe now
        _write(f"{INSTANCE}/tracing_on", 1)
        return self

    def stop(self):
        _write(f"{INSTANCE}/tracing_on", 0)
        time.sleep(0.2)                      # let the reader drain the ring buffer
        lost = self._lost_events()
        # The reader runs as root, so signal it via sudo; sudo forwards it to cat.
        _sudo("kill", "-TERM", str(self.reader.pid))
        self.reader.wait(timeout=10)
        out, _ = self.reducer.communicate(timeout=60)  # reducer flushes on EOF
        self._teardown()
        self.stats = {**json.loads(out), "lost_events": lost}
        return self.stats

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


def reduce(stream, out, interval):
    """Read trace lines, write one row per flow per interval bucket."""
    t_cpu = time.process_time()
    events = rows = 0
    cur = {}                                  # sport -> (bucket, row fields)
    out.write("t,sport,cwnd,ssthresh,srtt_us,snd_una,n\n")
    for raw in stream:
        m = LINE.search(raw.decode("ascii", "replace"))
        if not m:
            continue
        events += 1
        ts, sport, una, cwnd, ssth, srtt = m.groups()
        t = float(ts)
        b = int(t / interval)
        prev = cur.get(sport)
        if prev and prev[0] == b:
            n = prev[1][-1] + 1
        else:
            if prev:
                out.write("%s,%s,%s,%s,%s,%d,%d\n" % prev[1])
                rows += 1
            n = 1
        cur[sport] = (b, (ts, sport, cwnd, ssth, srtt, int(una, 16), n))
    for _, fields in cur.values():
        out.write("%s,%s,%s,%s,%s,%d,%d\n" % fields)
        rows += 1
    return {"events": events, "rows": rows,
            "reducer_cpu_s": round(time.process_time() - t_cpu, 2)}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("reduce", help="internal: trace lines on stdin -> CSV")
    r.add_argument("--out", required=True)
    r.add_argument("--interval", type=float, default=INTERVAL)
    a = ap.parse_args()
    if a.cmd == "reduce":
        signal.signal(signal.SIGINT, signal.SIG_IGN)   # stop() ends us via EOF
        with open(a.out, "w") as f:
            stats = reduce(sys.stdin.buffer, f, a.interval)
        print(json.dumps(stats))


if __name__ == "__main__":
    sys.exit(main())
