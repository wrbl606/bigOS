#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sample Phosh/Phoc CPU threads, CPU/GPU frequencies and DRM clients on a phone.

Run on the phone (usually via scripts/dev/phone-profile-phosh.sh):
    sudo python3 phosh-telemetry.py 8
"""
from __future__ import annotations

import collections
import glob
import os
import sys
import time


def read(path: str, default: str = "") -> str:
    try:
        with open(path) as stream:
            return stream.read().strip()
    except OSError:
        return default


def read_int(path: str, default: int = 0) -> int:
    try:
        return int(read(path))
    except ValueError:
        return default


def find_processes() -> dict[int, str]:
    found: dict[int, str] = {}
    for path in glob.glob("/proc/[0-9]*/comm"):
        name = read(path)
        if name in ("phosh", "phoc"):
            try:
                pid = int(path.split("/")[2])
            except ValueError:
                continue
            found[pid] = name
    return found


def snapshot_threads(pids: dict[int, str]) -> dict[tuple[int, int], tuple[str, str, int]]:
    result: dict[tuple[int, int], tuple[str, str, int]] = {}
    for pid, proc_name in pids.items():
        for path in glob.glob(f"/proc/{pid}/task/*/stat"):
            try:
                text = read(path)
                tid = int(path.split("/")[-2])
            except (OSError, ValueError):
                continue
            left, right = text.find("("), text.rfind(")")
            if left < 0 or right < 0:
                continue
            comm = text[left + 1:right]
            fields = text[right + 2:].split()
            if len(fields) < 13:
                continue
            try:
                ticks = int(fields[11]) + int(fields[12])
            except ValueError:
                continue
            result[(pid, tid)] = (proc_name, comm, ticks)
    return result


def snapshot_cpu_freqs() -> dict[str, float]:
    result: dict[str, float] = {}
    for path in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq"):
        cpu = os.path.basename(os.path.dirname(os.path.dirname(path)))
        result[cpu] = read_int(path) / 1000.0  # MHz
    return result


def find_gpu_devfreq() -> str | None:
    for path in sorted(glob.glob("/sys/class/devfreq/*")):
        name = read(os.path.join(path, "name")) or os.path.basename(path)
        if "gpu" in name.lower() or "gpu" in os.path.basename(path).lower():
            return path
    return None


def find_panfrost_debugfs() -> str | None:
    for path in sorted(glob.glob("/sys/kernel/debug/dri/*/name")):
        if "panfrost" in read(path).lower():
            return os.path.dirname(path)
    return None


def drm_clients(pids: dict[int, str]) -> dict[str, tuple[str, int, str, dict[str, str]]]:
    clients: dict[str, tuple[str, int, str, dict[str, str]]] = {}
    for pid, proc_name in pids.items():
        for fd in glob.glob(f"/proc/{pid}/fd/*"):
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if not target.startswith("/dev/dri/"):
                continue
            info: dict[str, str] = {}
            try:
                for line in open(f"/proc/{pid}/fdinfo/{os.path.basename(fd)}"):
                    if ":" in line:
                        key, value = line.split(":", 1)
                        info[key.strip()] = value.strip()
            except OSError:
                continue
            client_id = info.get("drm-client-id")
            if client_id and client_id not in clients:
                clients[client_id] = (proc_name, pid, target, info)
    return clients


def parse_transitions(text: str) -> dict[int, list[int]]:
    rows: dict[int, list[int]] = {}
    for line in text.splitlines():
        left, sep, right = line.replace("*", "").partition(":")
        if not sep or not left.strip().isdigit():
            continue
        numbers = [int(part) for part in right.split() if part.isdigit()]
        if numbers:
            rows[int(left.strip())] = numbers
    return rows


def format_bytes(value: str) -> str:
    digits = "".join(ch for ch in value if ch.isdigit())
    if not digits:
        return value
    number = int(digits)
    return f"{number // 1024} KiB ({number} bytes)"


def main() -> int:
    duration = float(sys.argv[1]) if len(sys.argv) > 1 else 8.0
    if duration <= 0:
        print("duration must be positive", file=sys.stderr)
        return 2

    pids = find_processes()
    if not pids:
        print("no phosh or phoc process found", file=sys.stderr)
        return 1

    hz = os.sysconf("SC_CLK_TCK")
    thread_ticks: dict[tuple[int, int], int] = collections.defaultdict(int)
    thread_peak: dict[tuple[int, int], float] = collections.defaultdict(float)
    thread_info: dict[tuple[int, int], tuple[str, str]] = {}
    cpu_hist: dict[str, list[float]] = collections.defaultdict(list)
    gpu_cur_hist: list[int] = []
    gpu_max_hist: list[int] = []

    gpu_path = find_gpu_devfreq()
    gpu_before = ""
    gpu_after = ""
    if gpu_path:
        gpu_before = read(os.path.join(gpu_path, "trans_stat"))
    panfrost = find_panfrost_debugfs()
    clients_before = read(os.path.join(panfrost, "clients")) if panfrost else ""
    drm_before = drm_clients(pids)

    started = time.monotonic()
    previous_time = started
    previous = snapshot_threads(pids)
    if gpu_path:
        gpu_cur_hist.append(read_int(os.path.join(gpu_path, "cur_freq")))
        gpu_max_hist.append(read_int(os.path.join(gpu_path, "max_freq")))
    for cpu, freq in snapshot_cpu_freqs().items():
        cpu_hist[cpu].append(freq)

    while True:
        now = time.monotonic()
        remaining = duration - (now - started)
        if remaining <= 0:
            break
        time.sleep(min(0.2, remaining))
        now = time.monotonic()
        elapsed = now - previous_time
        current = snapshot_threads(pids)
        if elapsed > 0:
            for key, (proc_name, comm, ticks) in current.items():
                thread_info[key] = (proc_name, comm)
                if key in previous:
                    delta = ticks - previous[key][2]
                    if delta >= 0:
                        thread_ticks[key] += delta
                        pct = delta / (hz * elapsed) * 100.0
                        thread_peak[key] = max(thread_peak[key], pct)
        previous = current
        previous_time = now
        for cpu, freq in snapshot_cpu_freqs().items():
            cpu_hist[cpu].append(freq)
        if gpu_path:
            gpu_cur_hist.append(read_int(os.path.join(gpu_path, "cur_freq")))
            gpu_max_hist.append(read_int(os.path.join(gpu_path, "max_freq")))

    elapsed = max(time.monotonic() - started, 1e-6)
    if gpu_path:
        gpu_after = read(os.path.join(gpu_path, "trans_stat"))
    clients_after = read(os.path.join(panfrost, "clients")) if panfrost else ""
    drm_after = drm_clients(pids)

    print(f"== Phosh telemetry ({elapsed:.1f}s, {hz} Hz ticks)")
    for proc_name in ("phosh", "phoc"):
        proc_pids = [pid for pid, name in sorted(pids.items()) if name == proc_name]
        if not proc_pids:
            continue
        rows = []
        total_pct = 0.0
        for pid in proc_pids:
            for key, ticks in thread_ticks.items():
                if key[0] != pid:
                    continue
                pct = ticks / (hz * elapsed) * 100.0
                total_pct += pct
                rows.append((pct, thread_peak[key], pid, key[1], thread_info.get(key, ("", ""))[1]))
        print(f"\n-- {proc_name} (pid {','.join(map(str, proc_pids))}): total {total_pct:.1f}% CPU")
        print(f"{'avg%':>7} {'peak%':>7} {'pid/tid':>15}  thread")
        for pct, peak, pid, tid, comm in sorted(rows, reverse=True)[:20]:
            marker = " (main)" if tid == pid else ""
            print(f"{pct:7.1f} {peak:7.1f} {pid:>7}/{tid:<7}  {comm}{marker}")

    if cpu_hist:
        print("\n-- CPU frequency (MHz)")
        for cpu in sorted(cpu_hist, key=lambda item: int(item[3:] or "0") if item[3:].isdigit() else 999):
            values = cpu_hist[cpu]
            print(f"  {cpu}: avg {sum(values) / len(values):.0f}, min {min(values):.0f}, max {max(values):.0f}")

    if gpu_path:
        available = [int(v) // 1000000 for v in read(os.path.join(gpu_path, "available_frequencies")).split()
                     if v.isdigit()]
        cur_counts = collections.Counter(v // 1000000 for v in gpu_cur_hist if v)
        max_seen = sorted({v // 1000000 for v in gpu_max_hist if v})
        print(f"\n-- GPU ({os.path.basename(gpu_path)})")
        print(f"  governor: {read(os.path.join(gpu_path, 'governor'))}")
        print(f"  available MHz: {' '.join(str(v) for v in available) or '?'}")
        print(f"  max_freq seen (MHz): {' '.join(str(v) for v in max_seen) or '?'}")
        samples = sum(cur_counts.values()) or 1
        print("  cur_freq samples (MHz): " +
              ", ".join(f"{freq} MHz {count * 100 // samples}%" for freq, count in sorted(cur_counts.items())))
        if available and max_seen and max_seen[-1] < max(available):
            print(f"  WARNING: GPU max_freq ({max_seen[-1]} MHz) is below the top available frequency "
                  f"({max(available)} MHz); the GPU cannot boost above that cap.")
        transitions_before = parse_transitions(gpu_before)
        transitions_after = parse_transitions(gpu_after)
        if transitions_before != transitions_after and gpu_after:
            print("  trans_stat after capture:")
            for line in gpu_after.splitlines():
                print(f"    {line}")
        elif gpu_after:
            print("  GPU frequency transitions: none during capture")

    if clients_after:
        print("\n-- DRM clients (Panfrost debugfs)")
        for line in clients_after.splitlines():
            if line.strip():
                print(f"  {line}")
    if drm_after:
        print("\n-- DRM fdinfo (phosh/phoc)")
        for client_id, (proc_name, pid, target, info) in sorted(drm_after.items(), key=lambda item: int(item[0]) if item[0].isdigit() else 0):
            print(f"  {proc_name} pid {pid} client {client_id} {target}")
            for key in ("drm-total-memory", "drm-shared-memory", "drm-resident-memory",
                        "drm-curfreq-fragment", "drm-curfreq-vertex-tiler"):
                if key in info:
                    print(f"    {key}: {info[key]}")
    if drm_before != drm_after:
        print("  (DRM client set changed during capture)")
    if clients_before != clients_after:
        print("  (Panfrost debugfs clients changed during capture)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
