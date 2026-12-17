"""iperf3 flows inside the dumbbell's namespaces (used by run.py and the checks)."""
import json
import subprocess
import time

import topo


def popen_ns(name, *args):
    """Start a command inside namespace cc-<name>; stdout/stderr captured as text."""
    return subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", topo.ns(name), *args],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def wait_listening(host, port, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if f":{port} " in topo.nsx(host, "ss", "-Htln", capture=True):
            return
        time.sleep(0.05)
    raise RuntimeError(f"iperf3 server on {host}:{port} did not start")


def server(host, port):
    """One-shot iperf3 server: exits after one test."""
    p = popen_ns(host, "iperf3", "-s", "-1", "-p", str(port))
    wait_listening(host, port)
    return p


def client(src, dst, port, secs, cc, interval=1.0):
    """Start a flow src -> dst. Returns the Popen; pass it to result()."""
    return popen_ns(src, "iperf3", "-c", topo.host_ip(dst), "-p", str(port),
                    "-t", str(secs), "-i", str(interval), "-C", cc, "-J")


def result(proc, timeout=None):
    out, err = proc.communicate(timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"iperf3 failed: {err.strip() or out[-500:]}")
    return json.loads(out)


def data_port(res):
    """Local (sender) port of the data connection, as seen by tcp_probe's sport."""
    return res["start"]["connected"][0]["local_port"]
