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
| `adapt` | `cubic_ab` module, adaptive β, HyStart off | `cubic_ab` module, adaptive β, HyStart on |
| `adaptO`, `adaptE` | `adapt` with another dMin: the true base RTT, or the lowest RTT since the last loss | same, HyStart on |
| `adaptD` | `cubic_ab` with a cut that empties the queue, β = (srtt − dMin) / srtt | same, HyStart on |
| `fixB` | `cubic_ab` with β pinned to 0.2 (`beta_fixed=819`), HyStart off | same, pinned to β ≈ 0.3 (`717`), HyStart on |
| `adaptC` | `cubic_ac` module, adaptive C, β = 0.2, HyStart off | `cubic_ac` module, adaptive C, β ≈ 0.3, HyStart on |
| `fixC` | `cubic_ac` with C pinned to 0.4, β = 0.2, HyStart off | same, β ≈ 0.3, HyStart on |

`cubic_ref` is this kernel's unmodified `tcp_cubic.c` (`kmod/upstream/`) built as a
separate module (`kmod/cubic_ref/`). It exists because the built-in cubic computes its
TCP-friendly slope once at boot, so setting `beta=819` at runtime would leave that part at
β ≈ 0.3. `run.py` builds it if needed and reloads it with the profile's parameters before
every run, so you never load it by hand.

`cubic_ac` (`kmod/cubic_ac/`) is the same source with an adaptive C, an extension that is
not in the paper (the paper fixes C = 0.4). At every loss it sets the flow's C for the next
epoch from the queueing-delay ratio q = (srtt − dMin) / dMin, as C = 0.6 − 0.4 · min(q, 1):
0.6 with an empty queue, 0.2 once the queueing delay reaches the base RTT. Every change
from upstream is marked `cubic_ac:` (`diff -u kmod/upstream/tcp_cubic.c
kmod/cubic_ac/tcp_cubic_ac.c`). `run.py` reloads it like `cubic_ref`, with the profile's β
and HyStart. `adaptC` and `fixC` set the same module parameter, so one run uses only one
of them.

`cubic_ab` (`kmod/cubic_ab/`) is the plan's adaptive β (part 一). At every loss it sets the
flow's β from the same queueing-delay ratio, q = (srtt − dMin) / dMin, as
β = 0.1 + 0.2 · min(q, 1): a 10% cut when the queue is empty, 30% once the queueing delay
reaches the base RTT. β here is the paper's decrease factor; Linux's `beta` parameter is
1024 · (1 − β), so the module's range is 922 down to 717. The new β applies to this loss
(ssthresh and fast convergence) and to the TCP-friendly slope α = 3β / (2 − β) (Eq. 4)
until the next loss. Before the first loss a flow uses the profile's β. Every change from
upstream is marked `cubic_ab:` (`diff -u kmod/upstream/tcp_cubic.c
kmod/cubic_ab/tcp_cubic_ab.c`). Under profile `M-nohs`, `adapt` runs with HyStart off,
which is the planned E4-M.

Two variants test why E3's late flow gets more bandwidth at 1 × BDP (E5). They change only
which RTT stands for an empty queue in q; dMin itself, the cubic function and HyStart are
untouched. `bloss.csv` records the value used (`dmin_us`) and the flow's own dMin
(`dlife_us`).

- `adaptO` (`dmin_us=<RTT>`): every flow uses the true base RTT, which a real sender
  doesn't know. If a wrong dMin is the cause, the late flow's advantage must go away.
- `adaptE` (`dmin_epoch=1`): the lowest RTT since the flow's previous loss, which flows
  that share a queue see alike.

`adaptD` (`drain=1`, E6) keeps each flow's own dMin and changes the rule instead:
β = (srtt − dMin) / srtt = q / (1 + q), kept within 0.1–0.5. That cut is the queue's share
of the RTT, so it empties the queue. `adapt` stops at 0.3, which leaves a queue once the
buffer exceeds about 0.43 × BDP, and then a late flow never sees the base RTT. H-TCP uses the
same ratio (RTTmin / RTTmax; the paper's section 2 cites it).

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
.venv/bin/python batch.py run --algo adapt          # only settings that use this algorithm
```

Settings that use an algorithm the kernel doesn't have are listed as blocked and skipped. A failed repetition leaves an `error.txt` and is retried by the next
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
  closs.csv       adaptC/fixC runs only: every loss of a cubic_ac flow, with srtt, dMin,
                  q and the C chosen (read from the module's ftrace instance cc-ac)
  bloss.csv       adapt/fixB runs only: every loss of a cubic_ab flow, with srtt, dMin,
                  q and the β used (from the ftrace instance cc-ab)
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

To compare fixed and adaptive β (E1–E4), run this after `analyze.py`:

```
.venv/bin/python -m analysis.beta_compare
```

It writes `results/_analysis/beta_compare.md`: each setting's fixed and adaptive means,
their difference, and Welch's t-test p-value. It also writes the `beta_*.png` figures to
`docs/figures/`.

`analysis/report_figs.py` draws the report's figures (`report_*.png`; run `analyze.py`
first) and prints, for E3, E5 and E6, the late flow's share and the queueing delay over the last
200 s (400–600 s), and the catch-up time: seconds after joining until the late flow has 80%
of the first flow's throughput over 30 s.

```
.venv/bin/python -m analysis.report_figs --repro results
```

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
| `kmod/cubic_ac/` | adaptive-C CUBIC, the `cubic_ac` module |
| `kmod/cubic_ab/` | adaptive-β CUBIC, the `cubic_ab` module |

# Reproducibility

How to regenerate our versions of the paper's Figs. 4, 5 and 6 from a fresh VM. The steps
are complete on their own; the sections above explain the details.

Allow about 20 minutes for setup, then about 2.6 hours of unattended runs (or about
55 minutes for one repetition per figure).

## Environment

| | Used for our results |
|---|---|
| Machine | KVM virtual machine (Proxmox), CPU type `host`, 4 vCPU (Xeon E5-2686 v4), 8 GB RAM, 30 GB root filesystem |
| Firmware | SeaBIOS, so no Secure Boot (the CUBIC module is unsigned) |
| OS | Ubuntu Server 22.04.5 LTS, no desktop |
| Kernel | `5.15.0-208-generic` |
| Network tools | iperf3 3.9, iproute2 5.15.0 |
| Compiler | gcc 11.4.0 |
| Python | 3.10.12, with numpy 2.2.6, pandas 2.3.3, scipy 1.15.3, matplotlib 3.10.9, PyYAML 6.0.5, pytest 9.2.0 |

- Use Ubuntu 22.04 with this kernel. `kmod/upstream/tcp_cubic.c` comes from it, so
  another kernel may fail to build the module or give different results.
- Use a real VM. Containers and WSL don't work, because the harness loads a kernel module
  and creates network namespaces. VMs other than KVM are untested.
- Internet access is needed only for setup. Experiment traffic stays inside the VM.

## Step 1: Prepare the kernel

```
sudo apt-get update
sudo apt-get install -y git linux-image-5.15.0-208-generic \
    linux-modules-extra-5.15.0-208-generic linux-headers-5.15.0-208-generic
sudo apt-mark hold linux-generic linux-image-generic linux-headers-generic
sudo reboot
```

After the reboot, `uname -r` must print `5.15.0-208-generic`. If it prints another
version, reboot and pick this kernel under "Advanced options for Ubuntu" in the GRUB menu.

The harness calls `sudo` without a terminal, so the user needs passwordless `sudo`:

```
echo "$USER ALL=(ALL) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/90-cubic-harness
sudo chmod 440 /etc/sudoers.d/90-cubic-harness
```

## Step 2: Install the harness

```
git clone https://github.com/yukicoder0509/SDNFV-reproduce-cubic.git
cd SDNFV-reproduce-cubic
./setup.sh
```

The last lines should say `All checks passed.` Fix any `FAIL` line, then run
`./check_env.sh` again. All commands below run from this folder.

## Step 3: Test it (about 1 minute)

```
.venv/bin/python run.py --exp smoke --profile P --algos reno,cubic --start 0,10 \
    --rtt 8 --dur 40 --reps 1
.venv/bin/python analyze.py --figures smoke
```

The first command ends with a line like `done  Mbit/s: reno 227, cubic 206`. The second
writes two PNG files to `results/_analysis/figures/smoke/`. A compiler-version warning and
a "Skipping BTF generation" message are normal.

## Step 4: Run the experiments

**Full version, 3 repetitions each (about 2.6 hours).** It runs as a service, so you can
log out:

```
sudo systemd-run --unit=cubic-batch --uid=$USER \
  -p WorkingDirectory=$PWD -p KillSignal=SIGINT \
  $PWD/.venv/bin/python batch.py run --only R1-P,R2-P,R2-P-2MB,R3-P-bg,R4-P
```

Check progress with:

```
.venv/bin/python batch.py status --only R1-P,R2-P,R2-P-2MB,R3-P-bg,R4-P
```

It is finished when every row shows `3/3`. If it was interrupted, run the same
`systemd-run` command again; finished repetitions are kept.

**Quick version, 1 repetition each (about 55 minutes).** Run these in a terminal that
stays open, such as `tmux`:

```
.venv/bin/python run.py --exp R1-P --profile P --algos reno,cubic --start 0,130 --rtt 8 --dur 600 --reps 1
.venv/bin/python run.py --exp R2-P --profile P --algos reno,cubic --start 0,130 --rtt 82 --dur 600 --reps 1
.venv/bin/python run.py --exp R2-P-2MB --profile P --algos reno,cubic --start 0,130 --rtt 82 --buf 0.5 --dur 600 --reps 1
.venv/bin/python run.py --exp R3-P-bg --profile P --algos cubic,cubic --start 0,130 --rtt 246 --bg 0.15 --dur 600 --reps 1
.venv/bin/python run.py --exp R4-P --profile P --algos reno,reno,reno,reno,cubic,cubic,cubic,cubic \
    --start 10,20,30,40,70,80,90,100 --rtt 40 --dur 600 --reps 1
```

Running the full version afterwards adds only the missing repetitions.

## Step 5: Draw the figures

```
.venv/bin/python analyze.py --figures R1-P,R2-P,R2-P-2MB,R3-P-bg,R4-P
```

The figures are in `results/_analysis/figures/<experiment>/`, as `*_cwnd.png` (congestion
window) and `*_tput.png` (throughput) for each repetition. The numbers are in
`results/_analysis/summary.md`.

## Step 6: Compare with our results

| Paper | Experiment | Our figure | What the figure should show | Our numbers (3 repetitions) |
|---|---|---|---|---|
| Fig. 4 | `R3-P-bg` | [R3-P-bg](docs/figures/R3-P-bg_cwnd.png) | The second CUBIC flow joins at 130 s and the two windows meet | Converged 66, 135 and 142 s after the second flow joined |
| Fig. 5(a) | `R1-P` | [R1-P](docs/figures/R1-P_cwnd.png) | CUBIC and TCP-SACK windows intertwined at similar heights | CUBIC : Reno throughput 1.10–1.47 |
| Fig. 5(b) | `R2-P` | [R2-P](docs/figures/R2-P_cwnd.png) | CUBIC grows concave → plateau → convex and takes most of the bandwidth | CUBIC : Reno throughput 12.1–12.8; 15.5 in a separate run from a fresh clone |
| Fig. 5(b), 2 MB buffer | `R2-P-2MB` | [R2-P-2MB](docs/figures/R2-P-2MB_cwnd.png) | Same shape, with a lower CUBIC window | CUBIC : Reno throughput 8.2–8.7 |
| Fig. 6 | `R4-P` | [R4-P](docs/figures/R4-P_cwnd.png) | Four CUBIC flows above four TCP-SACK flows | Utilization 95.6%; CUBIC 76%, Reno 19% of the link |

Compare the curve shapes and which flow gets more bandwidth, not exact values: loss timing
differs between runs, so no two repetitions are identical. Our ranges come from only three
repetitions, so a correct run can fall outside them. `R3-P-bg` (random background traffic) and the
split among the four CUBIC flows in `R4-P` vary the most. In `summary.md`, the `checks`
column should say `ok`. If it doesn't, or the numbers are far off, check that nothing else
is loading the VM or its host.

Known differences from the paper:

- `R2-P`: our CUBIC window is higher than in Fig. 5(b) (about 4,800 packets against about
  3,000) and Reno's is lower.
- `R4-P`: our four CUBIC flows share less evenly than the paper describes.
- The paper doesn't give the buffer size for Figs. 4 and 5 or the amount of background
  traffic for Fig. 4. We assume 1×BDP and 15% in each direction.

The likely causes are in the Experiment Record tab of the Google Doc linked at the top.

## If something fails

| Symptom | Fix |
|---|---|
| `FAIL  kernel packages held` | Run the `apt-mark hold` command in step 1 |
| `FAIL  kernel headers match running kernel` | Check `uname -r`, then repeat step 1 |
| `FAIL  root filesystem >= 28 GB` | Ubuntu's installer may leave part of the disk unused: `sudo lvextend -r -l +100%FREE /dev/ubuntu-vg/ubuntu-lv` |
| `FAIL  virtualization is KVM` or `CPU type is host` | The harness may still run, but the results are untested on such a VM |
| `insmod` reports `Invalid module format` | The module was built for another kernel: `make -C kmod/cubic_ref clean`, then rerun |
| `insmod` reports `Key was rejected by service` | Turn off Secure Boot in the VM's firmware |
| `sudo: a password is required` | Set up passwordless `sudo` as in step 1 |
| A repetition failed | Read `error.txt` in its folder under `results/`, then start the same command again |

## What is not in the repository

- **The paper:** use the PDF link at the top of this file.
- **Raw records:** `results/` is ignored by Git (ours is about 770 MB). The steps above
  regenerate it. Only the final figures are committed, in `docs/figures/`.
