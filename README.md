# Documents
## The implementation and experiment plan
Google Doc: https://docs.google.com/document/d/1qzUq6EarCo9JsCpOwUituPT6sMzrGZRRIhfoZzug-4k/edit?tab=t.0#heading=h.2hae3gvmuh4e

The doc has two tabs:

- **Plan**: what we run and why (goals, hypotheses, experiment list, implementation plan).
- **Experiment Record**: the same experiment list with a status column, plus results and
  plots. Update this tab, not Plan, when an experiment starts, finishes or has a problem.

## The original paper to reproduce
PDF: https://www.cs.princeton.edu/courses/archive/fall16/cos561/papers/Cubic08.pdf

# Experiment harness

Everything runs inside one VM. Hosts h1–h4 and routers r1, r2 are Linux network
namespaces, so experiment traffic never leaves the VM:

```
    h1 ──┐                                ┌── h3
         r1 ──── data ── [tbf] ────> r2 ──┤
    h2 ──┘ <─── ACKs ── [netem] ──────    └── h4
```

- `tbf` on r1→r2 is the bottleneck: rate = bandwidth, drop-tail queue of buffer × BDP.
- `netem` on r2→r1 adds the whole RTT as delay, and never drops.
- Senders are h1 and h2. cwnd, ssthresh and RTT are recorded from the kernel's
  `tcp:tcp_probe` tracepoint; throughput comes from iperf3 and from bytes acked.

All commands below run from the repo root, as a user with passwordless `sudo`.

## 1. Set up the VM (once)

Requirements: Ubuntu 22.04 (or 24.04) VM on KVM, 4 vCPU, 8 GB, ≥ 32 GB disk, CPU type
`host`, Secure Boot off (SeaBIOS is fine), no desktop.

```
./setup.sh
```

This installs the packages (build tools, iperf3, ethtool), writes the socket-buffer
settings to `/etc/sysctl.d/90-cubic-harness.conf`, creates the Python environment
in `.venv/`, and finishes by running `./check_env.sh`, which prints PASS/FAIL for every
environment requirement. `./check_env.sh` changes nothing, so run it any time, e.g.
after a reboot or before a night of runs.

Keep the kernel fixed while experiments run: a different kernel changes CUBIC's code
and needs the module rebuilt. On our VM the kernel packages are held:

```
sudo apt-mark hold linux-generic linux-image-generic linux-headers-generic   # freeze
sudo apt-mark unhold linux-generic linux-image-generic linux-headers-generic # undo later
```

## 2. Check the testbed (once, or after changing the VM)

```
.venv/bin/python check_topo.py     # topology: RTT accuracy, rate, where drops happen
.venv/bin/python check_probe.py    # recording: no lost events, cwnd/RTT matches iperf3
```

Both build and remove their own topology and print PASS/FAIL per check. On our VM, all
pass at 400 Mbit/s.

## 3. Run experiments

### Profiles and algorithms

Algorithm names in commands are logical; the profile decides what they mean:

A third profile, **M-nohs**, is M with HyStart off (`cubic_ref`, `beta=717`), for comparing
HyStart on and off (`E4-M-fixed` against `E3-M`).

| | Profile **P** (paper, 2008) | Profile **M** (modern Linux) |
|---|---|---|
| `cubic` | `cubic_ref` module, β = 0.2 (`beta=819`), HyStart off | built-in `cubic`, β ≈ 0.3 (`beta=717`), HyStart on |
| `reno` | Reno + SACK (the paper's TCP-SACK) | same |
| `adapt` | adaptive-β module (not built yet) | same |

`cubic_ref` is this kernel's unmodified `tcp_cubic.c` (`kmod/upstream/`) built as a
separate module (`kmod/cubic_ref/`). It exists because the built-in cubic computes its
TCP-friendly slope once at boot, so setting `beta=819` at runtime would leave that part at
β ≈ 0.3. `run.py` builds it if needed and reloads it with the profile's parameters before
every run, so you never load it by hand.

### One setting

```
.venv/bin/python run.py --exp R2-P --profile P --algos reno,cubic --start 0,130 \
    --rtt 82 --dur 600 --reps 3
```

| Option | Meaning | Default |
|---|---|---|
| `--exp` | experiment ID; first folder level under `results/` | `adhoc` |
| `--profile` | `P`, `M` or `M-nohs` | required |
| `--algos` | one algorithm per flow, comma-separated | required |
| `--start` | start time of each flow in seconds; all flows end at `--dur` | all 0 |
| `--bw` | bottleneck, Mbit/s | 400 |
| `--rtt` | base round-trip time, ms | required |
| `--buf` | bottleneck queue, × BDP | 1 |
| `--dur` | run length, s | required |
| `--bg` | background traffic in each direction, as a fraction of `--bw`, e.g. `0.15` | 0 |
| `--reps` | repetitions | 3 |

Flow *i* goes h1 → h3 for even *i* and h2 → h4 for odd *i*. A repetition that already
has a `DONE` file is skipped, so rerunning the same command only runs what is missing.

`--bg` adds short TCP flows for the whole run (`bgtraffic.py`): random arrival times,
heavy-tailed sizes (mean about 80 KB, at most 10 MB), between h1 and h3 and between h2
and h4, averaging the given share of the bottleneck in each direction. They use port
6000, so the probe ignores them. The reverse flows share the ACK path, which has the RTT
delay but no rate limit. The delivered rates are in `summary.json` and `metrics.csv`
(`bg_mbps` through the bottleneck, `bg_reverse_mbps` the other way); `utilization` counts
only the measured flows.

### The whole experiment list

`experiments.yaml` holds the plan doc's experiment list, in priority order. Each entry
expands into every combination of its `algos`, `rtt` and `buf` lists.

```
.venv/bin/python batch.py status                    # done / missing / failed / blocked, time left
.venv/bin/python batch.py run --only R1-P,R2-P      # run what is missing (omit --only for all)
```

Settings that use an algorithm the kernel doesn't have yet (`adapt`) are listed as
blocked and skipped. A failed repetition leaves an `error.txt` and is retried by the next
`batch.py run`.

### Long runs: as a systemd service

Runs take hours, so start them as a systemd service. It keeps running after you log
out or close SSH, and stopping it cleans up the same way Ctrl-C does:

```
sudo systemd-run --unit=cubic-batch --uid=$USER \
  -p WorkingDirectory=$PWD \
  -p KillSignal=SIGINT \
  .venv/bin/python batch.py run --only R1-P,R2-P,R3-P
```

| Task | Command |
|---|---|
| Is it running? | `systemctl status cubic-batch` |
| Live progress | `journalctl -u cubic-batch -t python -f` (Ctrl-C stops watching only) |
| Full log | `journalctl -u cubic-batch -t python` |
| Progress by experiment | `.venv/bin/python batch.py status` |
| Stop cleanly | `sudo systemctl stop cubic-batch` |

`-t python` shows only the batch's own output; without it, the log also has a line
for every `sudo` call the harness makes.

Only one batch can run at a time: they share the namespaces and the `cubic_ref`
module. When the service has finished, the name `cubic-batch` is free again. If a
finished unit still shows as failed, clear it with `sudo systemctl reset-failed cubic-batch`.
After a VM reboot, start the same command again; it resumes with what is missing.

The VM shares the Proxmox host with other services. Each repetition records the VM's
stolen CPU time (`steal_pct_max` in `summary.json` and `metrics.csv`), so a run disturbed
by the host can be found and rerun.

### What a run writes

```
results/<exp>/<setting>/rep<n>/
  config.json     all parameters, kernel, CPU, module parameters, host sysctls
  cwnd.csv        t (s from start), flow, cwnd, ssthresh, srtt_us, snd_una, n
  iperf_<i>.json  iperf3's report for flow i
  cpu.csv         per second: VM busy %, stolen %
  tc.json         bottleneck queue counters before and after
  nstat.json      TCP counters of each sender
  summary.json    per-flow throughput and per-run checks
  DONE            written last
```

`cwnd.csv` has a row when TCP processes an ACK, at most one per flow per 10 ms. A
10 ms slot without an ACK has no row: cwnd cannot change without one. The analysis
carries the last value forward.

## 4. Analyze

```
.venv/bin/python analyze.py                          # everything under results/
.venv/bin/python analyze.py --figures R1-P,R2-P,R3-P # draw figures only for these
```

Output in `results/_analysis/`:

- `metrics.csv`: one row per repetition
- `summary.csv`, `summary.md`: per setting, mean ± 95% confidence interval
- `figures/<exp>/<setting>_rep<n>_cwnd.png`: cwnd over time, in the style of the
  paper's Fig. 4(a) and 5
- `figures/<exp>/<setting>_rep<n>_tput.png`: throughput over time

The folder is rebuilt from the raw records, so it can be deleted any time.

Metric definitions:

- **Throughput:** bytes acked per second.
- **Window:** every metric is computed from 10 s after the last flow joins to the end.
- **Utilization:** total throughput ÷ bottleneck rate.
- **Jain's index:** only for flows of the same algorithm.
- **Jain (non-Reno):** Jain's index among the non-Reno flows of a mixed run, e.g. the four
  CUBIC flows in R4.
- **Ratio to Reno:** mean throughput of the non-Reno flows ÷ mean of the Reno flows.
- **Convergence time:** seconds after the late flow joins until every flow's 10 s moving
  average is within ±10% of the fair share and stays there for 30 s. "–" means it never
  happened; the mean in `summary.md` then covers only the repetitions that converged.

- **Start-up:** throughput and retransmitted packets in each flow's first 10 s, in
  `metrics.csv` and `summary.csv` (`flow<i>_first10_*`). This is where HyStart acts.

Unit tests for the metrics: `.venv/bin/python -m pytest tests`.

## Troubleshooting

- **Leftovers after a crash** (namespaces, iperf3): `.venv/bin/python topo.py down`.
  The next run also cleans up before it starts.
- **Look at the topology by hand:** `.venv/bin/python topo.py up --bw 400 --rtt 82 --buf 1`,
  then e.g. `sudo ip netns exec cc-h1 ping 10.2.3.2`, `.venv/bin/python topo.py stats`,
  and `.venv/bin/python topo.py down`.
- **`tcp_cubic_ref still in use`:** something still has a socket using `cubic_ref`. Run
  `topo.py down` and retry.
- **`module verification failed` in `dmesg`:** expected; `cubic_ref` is not signed by
  Ubuntu. It loads anyway because Secure Boot is off.

## Files

| Path | What it is |
|---|---|
| `setup.sh`, `check_env.sh` | VM setup and environment checks |
| `topo.py`, `check_topo.py` | dumbbell topology and its checks |
| `bgtraffic.py` | background traffic (short TCP flows) |
| `probe.py`, `check_probe.py` | cwnd recording via `tcp_probe` and its checks |
| `traffic.py` | iperf3 helpers |
| `run.py` | one setting, with repetitions |
| `batch.py`, `experiments.yaml` | the experiment list |
| `analyze.py`, `analysis/`, `tests/` | metrics, figures, unit tests |
| `kmod/upstream/tcp_cubic.c` | this kernel's CUBIC source (5.15.0-208.218) |
| `kmod/cubic_ref/` | builds it as the `cubic_ref` module |
