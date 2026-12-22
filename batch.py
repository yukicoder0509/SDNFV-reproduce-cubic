#!/usr/bin/env python3
"""Run the experiment list in experiments.yaml (PLAN.md step 4).

    batch.py status [--only R1-P,R2-P]   what is done, missing, failed or blocked; time left
    batch.py run    [--only R1-P,R2-P]   run everything missing, in file order
    --algo adapt                         only settings with this algorithm, e.g. to run
                                         the adaptive-beta half of E1-E3 alone

Each setting is one run.py call; run.py skips repetitions that already have DONE,
so after a crash or Ctrl-C, `batch.py run` continues with only what is missing.
A failed repetition (error.txt) is retried on the next `run`.

Overnight, detached from the terminal:
    nohup .venv/bin/python batch.py run > results/batch.log 2>&1 &
"""
import argparse
import itertools
import os
import sys
import time

import yaml

import run
import topo

REPO = os.path.dirname(os.path.abspath(__file__))
OVERHEAD_S = 15          # per repetition: module reload, topology, teardown


def settings(path, only=None, algo=None):
    """Expand experiments.yaml into one run.py argument list per setting."""
    with open(path) as f:
        doc = yaml.safe_load(f)
    d = doc.get("defaults", {})
    out = []
    for e in doc["experiments"]:
        if only and e["id"] not in only:
            continue
        get = lambda k: e.get(k, d.get(k))
        for algos, rtt, buf in itertools.product(get("algos"), get("rtt"), get("buf")):
            argv = ["--exp", e["id"], "--profile", e["profile"], "--algos", algos,
                    "--bw", str(get("bw")), "--rtt", str(rtt), "--buf", str(buf),
                    "--dur", str(get("dur")), "--reps", str(get("reps"))]
            if e.get("start"):
                argv += ["--start", ",".join(str(s) for s in e["start"])]
            if get("bg"):
                argv += ["--bg", str(get("bg"))]
            if algo and algo not in algos.split(","):
                continue
            out.append(run.parse_args(argv))
    return out


def blocked(a):
    """Algorithms of this setting that are not available in the kernel."""
    with open("/proc/sys/net/ipv4/tcp_available_congestion_control") as f:
        avail = set(f.read().split()) | {"cubic_ref", "cubic_ac", "cubic_ab"}  # run.py loads them
    return sorted({x for x in a.algos if run.kernel_cc(x, a.profile) not in avail})


def rep_state(a):
    """(done, failed) repetition counts of a setting."""
    sdir = os.path.join(a.out, a.exp, run.setting_name(a))
    done = failed = 0
    for r in range(1, a.reps + 1):
        rdir = os.path.join(sdir, f"rep{r}")
        if os.path.exists(os.path.join(rdir, "DONE")):
            done += 1
        elif os.path.exists(os.path.join(rdir, "error.txt")):
            failed += 1
    return done, failed


def fmt_h(seconds):
    return f"{seconds / 3600:.1f} h"


def status(sets):
    by_exp, left_s = {}, 0
    for a in sets:
        e = by_exp.setdefault(a.exp, {"settings": 0, "reps": 0, "done": 0, "failed": 0,
                                      "blocked": set(), "left_s": 0})
        e["settings"] += 1
        e["reps"] += a.reps
        missing = blocked(a)
        if missing:
            e["blocked"].update(missing)
            continue
        done, failed = rep_state(a)
        e["done"] += done
        e["failed"] += failed
        e["left_s"] += (a.reps - done) * (a.dur + OVERHEAD_S)
    print(f"{'exp':7} {'settings':>8} {'reps done':>10} {'failed':>7} {'time left':>10}  note")
    for exp, e in by_exp.items():
        note = f"blocked: {', '.join(sorted(e['blocked']))} not available" if e["blocked"] else ""
        print(f"{exp:7} {e['settings']:>8} {e['done']:>4}/{e['reps']:<5} {e['failed']:>7} "
              f"{fmt_h(e['left_s']):>10}  {note}")
        left_s += e["left_s"]
    print(f"\nTime left for runnable settings: {fmt_h(left_s)}")


def run_all(sets):
    t0, failed = time.time(), 0
    try:
        for i, a in enumerate(sets, 1):
            name = f"[{i}/{len(sets)}] {a.exp} {run.setting_name(a)}"
            missing = blocked(a)
            if missing:
                print(f"{name}: blocked ({', '.join(missing)} not available)", flush=True)
                continue
            if rep_state(a)[0] == a.reps:
                continue
            print(f"\n{time.strftime('%H:%M:%S')} {name}", flush=True)
            argv = []
            for k, v in vars(a).items():
                if k == "algos" or k == "start":
                    v = ",".join(str(x) for x in v)
                argv += [f"--{k}", str(v)]
            failed += run.main(argv)
    except KeyboardInterrupt:
        print("\nInterrupted. Finished repetitions are kept; `batch.py run` resumes.")
        return 130
    finally:
        topo.down()
    print(f"\nBatch finished in {fmt_h(time.time() - t0)}; "
          f"{failed} setting(s) had a failed repetition. Run `batch.py status`.")
    return 1 if failed else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["status", "run"])
    ap.add_argument("--only", type=lambda s: set(s.split(",")),
                    help="comma-separated experiment IDs, e.g. R1-P,R2-P")
    ap.add_argument("--algo", help="only settings that use this logical algorithm")
    ap.add_argument("--file", default=os.path.join(REPO, "experiments.yaml"))
    a = ap.parse_args()
    sets = settings(a.file, a.only, a.algo)
    if not sets:
        sys.exit(f"no settings match {a.only} {a.algo or ''}")
    return status(sets) if a.cmd == "status" else run_all(sets)


if __name__ == "__main__":
    sys.exit(main())
