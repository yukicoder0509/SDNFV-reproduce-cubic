# CUBIC reproduction

README.md explains the harness and how to run it.

## Match the paper when reproducing it

R experiments reproduce a figure of the paper (PDF linked in README.md). The paper's text
and the figure itself define the setup; the Plan tab summarizes them.

Before adding, changing or running an R experiment, compare each of these with both the
text and the figure (zoom in on the plot):

- which algorithms, how many flows, and which flow starts first
- every flow's start time, and the run length
- bandwidth, RTT, and buffer size
- background traffic: whether the section describing that figure mentions it, how much,
  and in which directions. Section 6.1's setup describes the section 6 experiments.

Record the result:

- `experiments.yaml` names the figure and says which values are read from the plot.
- A value the paper doesn't give is an assumption: label it as one in `experiments.yaml`
  and in the plan, and tell the user before running.
- If the plan and the paper disagree, ask the user before running.

When reporting an R result, compare it with every claim the paper makes about that figure
(shares, utilization, fairness, convergence, curve shape, cwnd height), and state the
mismatches along with the matches.

## Keep the experiment status up to date

The Google Doc linked in README.md has two tabs:

- **Plan**: the design and the experiment list. It has no status column; don't record
  progress there.
- **Experiment Record**: the same list with a status column (狀態), plus results and plots.

Whenever an experiment is started, finishes, fails, or is rerun with different settings,
update the Experiment Record tab in the same session:

1. Get the real state from `.venv/bin/python batch.py status`, not from memory.
2. Set 狀態 to 未開始, 進行中, 完成 or 有問題, with a short note if only part is done
   (e.g. fixed β done, adaptive β waiting for the module).
3. Update the 最後更新 date above the table.
4. When results are ready, run `.venv/bin/python analyze.py`, then update the numbers and
   plots in the results section.
5. Add a row for any experiment that is not in the plan, marked 計畫外新增.

Write the doc in Traditional Chinese, like the rest of it. Read the tab again before
editing: teammates edit it too.
