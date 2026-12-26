#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sample Phosh/Phoc CPU threads, CPU/GPU frequencies and DRM clients on a phone.

Run on the phone (usually via scripts/dev/phone-profile-phosh.sh):
    sudo python3 phosh-telemetry.py 8 [telemetry.json]
"""
from __future__ import annotations

import collections
import datetime
import glob
import json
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


def parse_kib(value: str) -> int:
    digits = "".join(ch for ch in value if ch.isdigit())
    return int(digits) // 1024 if digits else 0


def drm_clients(pids: dict[int, str]) -> list[dict[str, object]]:
    seen: dict[str, dict[str, object]] = {}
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
            if not client_id or client_id in seen:
                continue
            def mhz(key: str) -> float:
                value = info.get(key, "")
                digits = "".join(ch for ch in value if ch.isdigit())
                return round(int(digits) / 1_000_000, 1) if digits else 0.0
            seen[client_id] = {
                "client_id": client_id,
                "process": proc_name,
                "pid": pid,
                "device": target,
                "total_memory_kib": parse_kib(info.get("drm-total-memory", "")),
                "shared_memory_kib": parse_kib(info.get("drm-shared-memory", "")),
                "resident_memory_kib": parse_kib(info.get("drm-resident-memory", "")),
                "cur_freq_fragment_mhz": mhz("drm-curfreq-fragment"),
                "cur_freq_vertex_tiler_mhz": mhz("drm-curfreq-vertex-tiler"),
            }
    return sorted(seen.values(), key=lambda item: int(str(item["client_id"])) if str(item["client_id"]).isdigit() else 0)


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


def main() -> int:
    duration = float(sys.argv[1]) if len(sys.argv) > 1 else 8.0
    json_path = sys.argv[2] if len(sys.argv) > 2 else None
    if duration <= 0:
        print("duration must be positive", file=sys.stderr)
        return 2

    pids = find_processes()
    if not pids:
        print("no phosh or phoc process found", file=sys.stderr)
        return 1

    hz = os.sysconf("SC_CLK_TCK")
    number_of_cpus = os.cpu_count() or 0
    wall_start = datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")
    started = time.monotonic()

    thread_ticks: dict[tuple[int, int], int] = collections.defaultdict(int)
    thread_peak: dict[tuple[int, int], float] = collections.defaultdict(float)
    thread_info: dict[tuple[int, int], tuple[str, str]] = {}
    thread_series: dict[tuple[int, int], list[dict[str, float]]] = collections.defaultdict(list)
    process_series: dict[str, list[dict[str, float]]] = {"phosh": [], "phoc": []}
    cpu_hist: dict[str, list[float]] = collections.defaultdict(list)
    cpu_series: dict[str, list[dict[str, float]]] = collections.defaultdict(list)
    gpu_series: list[dict[str, float]] = []
    gpu_max_hist: list[int] = []

    gpu_path = find_gpu_devfreq()
    gpu_before = ""
    gpu_after = ""
    if gpu_path:
        gpu_before = read(os.path.join(gpu_path, "trans_stat"))
    panfrost = find_panfrost_debugfs()
    clients_before = read(os.path.join(panfrost, "clients")) if panfrost else ""
    drm_before = drm_clients(pids)

    previous_time = started
    previous = snapshot_threads(pids)
    for key, (proc_name, comm, _ticks) in previous.items():
        thread_info[key] = (proc_name, comm)
    cpu_initial = snapshot_cpu_freqs()
    for cpu, freq in cpu_initial.items():
        cpu_hist[cpu].append(freq)
        cpu_series[cpu].append({"t": 0.0, "mhz": round(freq, 1)})
    if gpu_path:
        gpu_cur = read_int(os.path.join(gpu_path, "cur_freq"))
        gpu_max = read_int(os.path.join(gpu_path, "max_freq"))
        gpu_max_hist.append(gpu_max)
        gpu_series.append({"t": 0.0, "cur_mhz": round(gpu_cur / 1_000_000, 1),
                           "max_mhz": round(gpu_max / 1_000_000, 1)})

    while True:
        now = time.monotonic()
        remaining = duration - (now - started)
        if remaining <= 0:
            break
        time.sleep(min(0.2, remaining))
        now = time.monotonic()
        elapsed = now - previous_time
        t = round(now - started, 3)
        current = snapshot_threads(pids)
        if elapsed > 0:
            process_pct = {"phosh": 0.0, "phoc": 0.0}
            for key, (proc_name, comm, ticks) in current.items():
                thread_info[key] = (proc_name, comm)
                if key in previous:
                    delta = ticks - previous[key][2]
                    if delta >= 0:
                        pct = delta / (hz * elapsed) * 100.0
                        thread_ticks[key] += delta
                        thread_peak[key] = max(thread_peak[key], pct)
                        thread_series[key].append({"t": t, "pct": round(pct, 2)})
                        process_pct[proc_name] += pct
            for proc_name in process_series:
                process_series[proc_name].append({"t": t, "pct": round(process_pct[proc_name], 2)})
        previous = current
        previous_time = now
        for cpu, freq in snapshot_cpu_freqs().items():
            cpu_hist[cpu].append(freq)
            cpu_series[cpu].append({"t": t, "mhz": round(freq, 1)})
        if gpu_path:
            gpu_cur = read_int(os.path.join(gpu_path, "cur_freq"))
            gpu_max = read_int(os.path.join(gpu_path, "max_freq"))
            gpu_max_hist.append(gpu_max)
            gpu_series.append({"t": t, "cur_mhz": round(gpu_cur / 1_000_000, 1),
                               "max_mhz": round(gpu_max / 1_000_000, 1)})

    elapsed = max(time.monotonic() - started, 1e-6)
    if gpu_path:
        gpu_after = read(os.path.join(gpu_path, "trans_stat"))
    clients_after = read(os.path.join(panfrost, "clients")) if panfrost else ""
    drm_after = drm_clients(pids)
    final_snapshot = snapshot_threads(pids)
    for key, (proc_name, comm, _ticks) in final_snapshot.items():
        thread_info.setdefault(key, (proc_name, comm))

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

    gpu_meta: dict[str, object] = {}
    if gpu_path:
        available = [int(v) // 1_000_000 for v in read(os.path.join(gpu_path, "available_frequencies")).split()
                     if v.isdigit()]
        max_seen = sorted({v // 1_000_000 for v in gpu_max_hist if v})
        cur_counts = collections.Counter(int(round(sample["cur_mhz"])) for sample in gpu_series)
        print(f"\n-- GPU ({os.path.basename(gpu_path)})")
        print(f"  governor: {read(os.path.join(gpu_path, 'governor'))}")
        print(f"  available MHz: {' '.join(str(v) for v in available) or '?'}")
        print(f"  max_freq seen (MHz): {' '.join(str(v) for v in max_seen) or '?'}")
        samples = sum(cur_counts.values()) or 1
        print("  cur_freq samples (MHz): " +
              ", ".join(f"{freq} MHz {count * 100 // samples}%" for freq, count in sorted(cur_counts.items())))
        capped = bool(available and max_seen and max_seen[-1] < max(available))
        if capped:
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
        gpu_meta = {
            "name": os.path.basename(gpu_path),
            "governor": read(os.path.join(gpu_path, "governor")),
            "available_mhz": available,
            "max_freq_seen_mhz": max_seen,
            "capped": capped,
            "trans_stat_before": gpu_before,
            "trans_stat_after": gpu_after,
            "samples": gpu_series,
        }

    if clients_after:
        print("\n-- DRM clients (Panfrost debugfs)")
        for line in clients_after.splitlines():
            if line.strip():
                print(f"  {line}")
    if drm_after:
        print("\n-- DRM fdinfo (phosh/phoc)")
        for client in drm_after:
            print(f"  {client['process']} pid {client['pid']} client {client['client_id']} {client['device']}")
            print(f"    drm-total-memory: {client['total_memory_kib']} KiB")
            print(f"    drm-shared-memory: {client['shared_memory_kib']} KiB")
            print(f"    drm-resident-memory: {client['resident_memory_kib']} KiB")
            print(f"    drm-curfreq-fragment: {client['cur_freq_fragment_mhz']} MHz")
            print(f"    drm-curfreq-vertex-tiler: {client['cur_freq_vertex_tiler_mhz']} MHz")
    if drm_before != drm_after:
        print("  (DRM client set changed during capture)")
    if clients_before != clients_after:
        print("  (Panfrost debugfs clients changed during capture)")

    if json_path:
        threads = []
        for key, ticks in sorted(thread_ticks.items()):
            proc_name, _ = thread_info.get(key, ("", ""))
            _, comm = thread_info.get(key, (proc_name, ""))
            pid, tid = key
            threads.append({
                "key": f"{proc_name}:{pid}:{tid}",
                "process": proc_name,
                "pid": pid,
                "tid": tid,
                "comm": comm,
                "main": tid == pid,
                "avg_pct": round(ticks / (hz * elapsed) * 100.0, 2),
                "peak_pct": round(thread_peak[key], 2),
                "samples": thread_series.get(key, []),
            })
        for key, (proc_name, comm) in thread_info.items():
            if key not in thread_ticks:
                threads.append({
                    "key": f"{proc_name}:{key[0]}:{key[1]}",
                    "process": proc_name,
                    "pid": key[0],
                    "tid": key[1],
                    "comm": comm,
                    "main": key[0] == key[1],
                    "avg_pct": 0.0,
                    "peak_pct": 0.0,
                    "samples": [],
                })
        data = {
            "version": 1,
            "duration": round(elapsed, 3),
            "interval_ms": 200,
            "start_monotonic": started,
            "start_wall": wall_start,
            "hz": hz,
            "cpus": number_of_cpus,
            "processes": {name: sorted(pid for pid, proc in pids.items() if proc == name)
                          for name in ("phosh", "phoc")},
            "threads": threads,
            "process_samples": process_series,
            "cpu_freq": {
                cpu: {
                    "samples": cpu_series[cpu],
                    "avg_mhz": round(sum(cpu_hist[cpu]) / len(cpu_hist[cpu]), 1),
                    "min_mhz": round(min(cpu_hist[cpu]), 1),
                    "max_mhz": round(max(cpu_hist[cpu]), 1),
                }
                for cpu in sorted(cpu_series, key=lambda item: int(item[3:] or "0") if item[3:].isdigit() else 999)
            },
            "gpu": gpu_meta,
            "drm_clients": drm_after,
            "gpu_debugfs_clients": clients_after,
        }
        try:
            with open(json_path, "w") as stream:
                json.dump(data, stream, indent=2, sort_keys=False)
                stream.write("\n")
        except OSError as exc:
            print(f"warning: could not write {json_path}: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
