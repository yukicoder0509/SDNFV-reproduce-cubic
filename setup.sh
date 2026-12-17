#!/usr/bin/env bash
# One-time VM setup for the CUBIC reproduction harness (PLAN.md step 0).
# Safe to rerun: every step overwrites instead of appending.
set -euo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"
BUF=$((128 * 1024 * 1024))   # 128 MB socket buffer cap; BDP at 400 Mbps x 246 ms is ~12.3 MB

# --- Packages ---------------------------------------------------------------
# build-essential: compile the adaptive-beta module; ethtool: turn off offloads.
echo "== packages"
sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    build-essential iperf3 ethtool iproute2 python3-venv >/dev/null
# The iperf3 package can install a system daemon; we start our own servers per run.
sudo systemctl disable --now iperf3 2>/dev/null || true

# --- Kernel network settings ------------------------------------------------
# rmem_max/wmem_max are global. tcp_rmem/tcp_wmem/tcp_no_metrics_save are per
# network namespace, so topo.py sets them again inside every host namespace.
echo "== sysctl -> /etc/sysctl.d/90-cubic-harness.conf"
sudo tee /etc/sysctl.d/90-cubic-harness.conf >/dev/null <<EOF
net.core.rmem_max = $BUF
net.core.wmem_max = $BUF
net.ipv4.tcp_rmem = 4096 131072 $BUF
net.ipv4.tcp_wmem = 4096 16384 $BUF
net.ipv4.tcp_no_metrics_save = 1
EOF
sudo sysctl -q -p /etc/sysctl.d/90-cubic-harness.conf

# --- Python environment for the harness and analysis ------------------------
echo "== python venv -> .venv"
[ -x "$REPO/.venv/bin/python" ] || python3 -m venv "$REPO/.venv"
"$REPO/.venv/bin/pip" install -q --upgrade pip
"$REPO/.venv/bin/pip" install -q -r "$REPO/requirements.txt"

# --- Verify -----------------------------------------------------------------
echo "== checks"
"$REPO/check_env.sh"
