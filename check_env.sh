#!/usr/bin/env bash
# Check the VM against the environment spec in the plan doc. Prints PASS/FAIL per
# row; exits non-zero if anything fails. Read-only: changes nothing.
set -uo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"
MIN_BUF=$((64 * 1024 * 1024))
fails=0

check() {   # check "<label>" <command...>
    local label="$1"; shift
    if "$@" >/dev/null 2>&1; then printf "PASS  %s\n" "$label"
    else printf "FAIL  %s\n" "$label"; fails=$((fails + 1)); fi
}
max_of() { awk '{print $NF}' <<<"$(sysctl -n "$1")"; }   # last field of a sysctl

# --- VM ---------------------------------------------------------------------
check "virtualization is KVM"              test "$(systemd-detect-virt)" = kvm
check "CPU type is host (not QEMU model)"  bash -c "! grep -m1 'model name' /proc/cpuinfo | grep -qiE 'qemu|kvm64|x86-64-v'"
check "4 vCPUs"                            test "$(nproc)" -ge 4
check "~8 GB memory"                       test "$(awk '/MemTotal/{print $2}' /proc/meminfo)" -ge 7500000
check "no Secure Boot (legacy BIOS or off)" bash -c "[ ! -d /sys/firmware/efi ] || mokutil --sb-state | grep -q disabled"
check "root filesystem >= 28 GB"           test "$(df -BG --output=size / | tail -1 | tr -dc 0-9)" -ge 28
check "Ubuntu 22.04 or 24.04"              grep -qE 'VERSION_ID="(22|24)\.04"' /etc/os-release
check "no graphical session running"       bash -c "! systemctl is-active -q display-manager"
check "kernel packages held"               bash -c "apt-mark showhold | grep -q linux-image-generic"

# --- Tools ------------------------------------------------------------------
check "kernel headers match running kernel" test -d "/lib/modules/$(uname -r)/build"
for c in gcc make iperf3 ethtool tc ip ss; do
    check "$c installed" command -v "$c"
done
check "python venv with analysis packages" \
    "$REPO/.venv/bin/python" -c "import numpy, pandas, scipy, matplotlib, yaml, pytest"

# --- CUBIC module and tracing -----------------------------------------------
check "cubic and reno available" \
    bash -c "sysctl -n net.ipv4.tcp_available_congestion_control | grep -qw cubic && sysctl -n net.ipv4.tcp_available_congestion_control | grep -qw reno"
check "tcp_cubic has beta and hystart parameters" \
    test -r /sys/module/tcp_cubic/parameters/beta -a -r /sys/module/tcp_cubic/parameters/hystart
check "tcp:tcp_probe tracepoint present" sudo test -d /sys/kernel/tracing/events/tcp/tcp_probe

# --- Socket buffers (this namespace; topo.py re-checks inside each host) ----
check "net.core.rmem_max >= 64 MB"    test "$(sysctl -n net.core.rmem_max)" -ge $MIN_BUF
check "net.core.wmem_max >= 64 MB"    test "$(sysctl -n net.core.wmem_max)" -ge $MIN_BUF
check "net.ipv4.tcp_rmem max >= 64 MB" test "$(max_of net.ipv4.tcp_rmem)" -ge $MIN_BUF
check "net.ipv4.tcp_wmem max >= 64 MB" test "$(max_of net.ipv4.tcp_wmem)" -ge $MIN_BUF
check "tcp_no_metrics_save = 1"       test "$(sysctl -n net.ipv4.tcp_no_metrics_save)" = 1

# --- Info (not pass/fail) ---------------------------------------------------
echo
echo "kernel:          $(uname -r)"
echo "cpu:             $(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2- | xargs)"
echo "tcp_cubic:       beta=$(cat /sys/module/tcp_cubic/parameters/beta) hystart=$(cat /sys/module/tcp_cubic/parameters/hystart)"

echo
if [ "$fails" -eq 0 ]; then echo "All checks passed."; else echo "$fails check(s) failed."; fi
exit $(( fails > 0 ))
