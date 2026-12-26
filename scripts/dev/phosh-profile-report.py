#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Visualise a captured bigOS Phosh profile directory as a self-contained HTML report.

Usage:
    scripts/dev/phosh-profile-report.py [PROFILE_DIR] [--output report.html] [--open]

PROFILE_DIR is a build/phosh-profile/<timestamp>-<mode>/ directory (or the
build/phosh-profile/ parent, in which case the newest capture is used).
"""
from __future__ import annotations

import argparse
import datetime
import html
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROFILE_ROOT = ROOT / "build" / "phosh-profile"
DATA_FILES = (
    "telemetry.json", "telemetry.txt", "perf.txt", "perf-symbols.txt",
    "touch-events.txt", "touch-raw.yml", "journal.txt", "gdb.txt",
)
PALETTE = [
    "#4e79a7", "#f28e2b", "#59a14f", "#e15759", "#b07aa1",
    "#76b7b2", "#edc948", "#ff9da7", "#9c755f", "#bab0ac",
]


def read_text(path: Path, default: str = "") -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return default


def locate_profile(arg: str | None) -> Path:
    path = Path(arg).expanduser() if arg else DEFAULT_PROFILE_ROOT
    if path.is_file():
        path = path.parent
    if not path.is_dir():
        raise SystemExit(f"profile directory not found: {path}")
    if any((path / name).exists() for name in DATA_FILES):
        return path.resolve()
    dirs = [d for d in path.iterdir() if d.is_dir() and any((d / name).exists() for name in DATA_FILES)]
    if not dirs:
        raise SystemExit(f"no profile data found under {path}")
    return max(dirs, key=lambda d: (d.stat().st_mtime, d.name)).resolve()


def parse_old_telemetry(text: str) -> dict:
    threads: list[dict] = []
    process_totals: dict[str, float] = {}
    cpu_freq: dict[str, dict] = {}
    gpu: dict = {}
    current_process = None
    for line in text.splitlines():
        m = re.match(r"^-- (phosh|phoc) \(pid ([0-9,]+)\): total ([\d.]+)% CPU", line)
        if m:
            current_process = m.group(1)
            process_totals[current_process] = float(m.group(3))
            continue
        m = re.match(r"^\s*([\d.]+)\s+([\d.]+)\s+(\d+)/(\d+)\s+(.*)$", line)
        if m and current_process:
            avg, peak, pid, tid, comm = m.groups()
            comm = comm.replace(" (main)", "")
            threads.append({
                "key": f"{current_process}:{pid}:{tid}",
                "process": current_process,
                "pid": int(pid),
                "tid": int(tid),
                "comm": comm,
                "main": int(pid) == int(tid),
                "avg_pct": float(avg),
                "peak_pct": float(peak),
                "samples": [],
            })
            continue
        m = re.match(r"^\s*(cpu\d+): avg (\d+), min (\d+), max (\d+)", line)
        if m:
            cpu, avg, low, high = m.groups()
            cpu_freq[cpu] = {"avg_mhz": float(avg), "min_mhz": float(low),
                             "max_mhz": float(high), "samples": []}
            continue
        stripped = line.strip()
        if stripped.startswith("governor:"):
            gpu["governor"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("available MHz:"):
            gpu["available_mhz"] = [int(v) for v in stripped.split(":", 1)[1].split() if v.isdigit()]
        elif stripped.startswith("max_freq seen (MHz):"):
            gpu["max_freq_seen_mhz"] = [int(v) for v in stripped.split(":", 1)[1].split() if v.isdigit()]
            gpu["capped"] = bool(gpu.get("available_mhz") and gpu["max_freq_seen_mhz"] and
                                 gpu["max_freq_seen_mhz"][-1] < max(gpu["available_mhz"]))
        elif stripped.startswith("WARNING: GPU max_freq"):
            gpu["capped"] = True
    return {
        "version": 0,
        "duration": 0.0,
        "start_wall": None,
        "processes": {name: [] for name in ("phosh", "phoc")},
        "process_totals_pct": process_totals,
        "threads": threads,
        "process_samples": {},
        "cpu_freq": cpu_freq,
        "gpu": gpu,
        "drm_clients": [],
        "fallback": True,
    }


def load_telemetry(dirpath: Path) -> dict:
    path = dirpath / "telemetry.json"
    if path.exists():
        try:
            data = json.loads(path.read_text())
            data["fallback"] = False
            return data
        except (OSError, json.JSONDecodeError):
            pass
    txt = read_text(dirpath / "telemetry.txt")
    data = parse_old_telemetry(txt)
    data["fallback_text"] = txt
    return data


def parse_perf(dirpath: Path) -> dict:
    path = dirpath / "perf.txt"
    if not path.exists():
        path = dirpath / "perf-symbols.txt"
    text = read_text(path)
    if not text:
        return {"rows": [], "sections": [], "text": ""}
    sections: list[dict] = []
    current: dict | None = None
    for line in text.splitlines():
        m = re.search(r"Samples:\s+(\d+)\s+of event '([^']+)'", line)
        if m:
            current = {"samples": int(m.group(1)), "event": m.group(2), "event_count": 0, "rows": []}
            sections.append(current)
            continue
        m = re.search(r"Event count \(approx\.\):\s+(\d+)", line)
        if m and current is not None:
            current["event_count"] = int(m.group(1))
            continue
        if current is None:
            continue
        if "%" not in line or "Overhead" in line or line.strip().startswith("#"):
            continue
        parts = re.split(r"\s{2,}", line.strip())
        if len(parts) < 5 or not parts[0].endswith("%"):
            continue
        try:
            pct = float(parts[0][:-1])
        except ValueError:
            continue
        command = parts[1]
        pidcomm = parts[2]
        symfield = parts[3]
        shared = parts[4]
        tid_text, _, thread_name = pidcomm.partition(":")
        if not tid_text.isdigit():
            continue
        kind, _, symbol = symfield.partition(" ")
        current["rows"].append({
            "pct": pct, "command": command, "tid": int(tid_text),
            "thread": thread_name or command, "kind": kind,
            "symbol": symbol or symfield, "shared": shared,
        })
    # Combine the per-PMU sections by their event counts (CPU cycles on
    # little/big PMUs otherwise each add up to 100% independently).
    aggregate: dict[tuple, float] = {}
    total_weight = 0.0
    for section in sections:
        weight = section["event_count"] or section["samples"] or 1
        for row in section["rows"]:
            row_weight = row["pct"] / 100.0 * weight
            key = (row["tid"], row["thread"], row["symbol"], row["shared"], row["kind"])
            aggregate[key] = aggregate.get(key, 0.0) + row_weight
            total_weight += row_weight
    rows = []
    for (tid, thread, symbol, shared, kind), weight in aggregate.items():
        rows.append({
            "pct": round(weight / total_weight * 100.0, 2) if total_weight else 0.0,
            "tid": tid, "thread": thread, "symbol": symbol,
            "shared": shared, "kind": kind,
        })
    rows.sort(key=lambda row: row["pct"], reverse=True)
    return {"rows": rows[:40], "sections": sections, "text": text}


def parse_touch(dirpath: Path) -> dict:
    text = read_text(dirpath / "touch-events.txt")
    events: list[dict] = []
    for line in text.splitlines():
        type_match = re.search(r"\b(TOUCH_(?:DOWN|MOTION|UP|CANCEL|FRAME)|GESTURE_[A-Z_]+)\b", line)
        if not type_match:
            continue
        kind = type_match.group(1)
        if kind == "TOUCH_FRAME":
            continue
        time_match = re.search(r"([+-]\d+(?:\.\d+)?)s\s+(.*)", line)
        if not time_match:
            continue
        t = float(time_match.group(1))
        # libinput debug-events prints its first timestamp relative to a
        # start_time that can be a few ms later than the event itself; the
        # unsigned 32-bit millisecond subtraction wraps to ~4294967s.
        if t > 1_000_000:
            t -= 4294967.296
        if -5.0 <= t < 0.0:
            t = 0.0
        rest = time_match.group(2).strip()
        event = {"t": t, "type": kind}
        if kind.startswith("TOUCH_"):
            m = re.match(
                r"(-?\d+)\s+\((-?\d+)\)(?:\s+([+-]?[\d.]+)/\s*([+-]?[\d.]+)"
                r"(?:\s+\(([+-]?[\d.]+)/([+-]?[\d.]+)mm\))?)?",
                rest,
            )
            if m:
                event["slot"] = int(m.group(1))
                event["seat_slot"] = int(m.group(2))
                if m.group(3) is not None:
                    event["x"] = float(m.group(3))
                    event["y"] = float(m.group(4))
                if m.group(5) is not None:
                    event["xmm"] = float(m.group(5))
                    event["ymm"] = float(m.group(6))
        else:
            m = re.match(r"(\d+)", rest)
            if m:
                event["fingers"] = int(m.group(1))
            event["cancelled"] = "cancelled" in rest
        events.append(event)
    events.sort(key=lambda item: item["t"])
    down = sum(1 for e in events if e["type"] == "TOUCH_DOWN")
    motion = sum(1 for e in events if e["type"] == "TOUCH_MOTION")
    up = sum(1 for e in events if e["type"] == "TOUCH_UP")
    cancel = sum(1 for e in events if e["type"] == "TOUCH_CANCEL")
    touch_events = [e for e in events if e["type"].startswith("TOUCH_")]
    max_gap = 0.0
    active: dict[int, dict] = {}
    active_last_t: dict[int, float] = {}
    sequences: list[dict] = []
    max_jump = 0.0
    for event in touch_events:
        seat_slot = event.get("seat_slot")
        if event["type"] == "TOUCH_DOWN":
            seq = {"slot": seat_slot, "down_t": event["t"], "up_t": None,
                   "points": 1, "max_jump": 0.0, "last_x": event.get("x"), "last_y": event.get("y")}
            sequences.append(seq)
            if seat_slot is not None:
                active[seat_slot] = seq
                active_last_t[seat_slot] = event["t"]
        elif event["type"] == "TOUCH_MOTION":
            seq = active.get(seat_slot)
            if seq:
                if seat_slot in active_last_t:
                    max_gap = max(max_gap, event["t"] - active_last_t[seat_slot])
                    active_last_t[seat_slot] = event["t"]
                seq["points"] += 1
                if "x" in event and "y" in event:
                    if seq.get("last_x") is not None:
                        jump = ((event["x"] - seq["last_x"]) ** 2 + (event["y"] - seq["last_y"]) ** 2) ** 0.5
                        seq["max_jump"] = max(seq["max_jump"], jump)
                        max_jump = max(max_jump, jump)
                    seq["last_x"], seq["last_y"] = event["x"], event["y"]
        elif event["type"] in ("TOUCH_UP", "TOUCH_CANCEL"):
            if seat_slot in active_last_t:
                max_gap = max(max_gap, event["t"] - active_last_t.pop(seat_slot))
            seq = active.pop(seat_slot, None)
            if seq:
                seq["up_t"] = event["t"]
                seq["cancelled"] = event["type"] == "TOUCH_CANCEL"
    stats = {
        "down": down, "motion": motion, "up": up, "cancel": cancel,
        "total": len(touch_events),
        "max_gap_ms": round(max_gap * 1000.0, 1),
        "max_jump": round(max_jump, 2),
        "open": len(active),
        "touches": sequences,
    }
    return {"available": bool(touch_events), "events": touch_events, "stats": stats,
            "raw": text}


def parse_journal(dirpath: Path, telemetry: dict) -> dict:
    lines = [line for line in read_text(dirpath / "journal.txt").splitlines() if line.strip()]
    start = None
    start_wall = telemetry.get("start_wall")
    if start_wall:
        try:
            start = datetime.datetime.fromisoformat(start_wall)
        except ValueError:
            start = None
    duration = float(telemetry.get("duration") or 0.0)
    entries = []
    lag_ms = []
    for line in lines:
        entry = {"text": line, "t": None, "warning": False}
        ts_match = re.match(
            r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?)", line)
        if ts_match and start:
            try:
                ts = datetime.datetime.fromisoformat(ts_match.group(1).replace("Z", "+00:00"))
                if ts.tzinfo is None and start.tzinfo is not None:
                    ts = ts.replace(tzinfo=start.tzinfo)
                elif ts.tzinfo is not None and start.tzinfo is None:
                    start = start.replace(tzinfo=ts.tzinfo)
                t = (ts - start).total_seconds()
                if -0.5 <= t <= max(duration + 2, 2):
                    entry["t"] = round(t, 3)
            except ValueError:
                pass
        lower = line.lower()
        if "libinput" in lower or "lagging behind" in lower or "timeout" in lower or "configures" in lower:
            entry["warning"] = True
        m = re.search(r"lagging behind by (\d+)ms", line)
        if m:
            lag_ms.append(int(m.group(1)))
        entries.append(entry)
    return {"entries": entries, "lag_ms": lag_ms, "max_lag_ms": max(lag_ms) if lag_ms else 0}


def format_mhz(value: float | int | None) -> str:
    if value is None:
        return "?"
    return f"{value:.0f} MHz" if float(value).is_integer() else f"{value:.1f} MHz"


def norm_samples(items, keys: tuple[str, ...]) -> list[list[float]]:
    result = []
    for item in items or []:
        if isinstance(item, dict):
            result.append([item.get(key, 0) for key in keys])
        elif isinstance(item, (list, tuple)):
            values = list(item) + [0] * (len(keys) - len(item))
            result.append(values[:len(keys)])
    return result


def make_report_data(dirpath: Path) -> dict:
    telemetry = load_telemetry(dirpath)
    perf = parse_perf(dirpath)
    touch = parse_touch(dirpath)
    journal = parse_journal(dirpath, telemetry)
    duration = float(telemetry.get("duration") or 0.0)
    if duration <= 0:
        duration = max([0.0] + [e["t"] for e in touch["events"]] + [1.0])
    gpu = telemetry.get("gpu") or {}
    gpu_capped = bool(gpu.get("capped"))
    gpu_max = gpu.get("max_freq_seen_mhz") or []
    gpu_available = gpu.get("available_mhz") or []
    threads = telemetry.get("threads") or []
    top_thread = max(threads, key=lambda t: (t.get("peak_pct", 0), t.get("avg_pct", 0)), default=None)
    top_hotspot = perf["rows"][0] if perf["rows"] else None
    lag_ms = journal["lag_ms"]
    warnings = []
    if gpu_capped:
        warnings.append({
            "kind": "gpu",
            "title": "GPU maximum frequency capped",
            "detail": f"observed max_freq {gpu_max[-1]} MHz, top available {max(gpu_available)} MHz; "
                      f"the GPU cannot boost above {gpu_max[-1]} MHz.",
        })
    if lag_ms:
        warnings.append({
            "kind": "touch",
            "title": "libinput event-processing lag",
            "detail": f"{len(lag_ms)} warning(s), maximum {max(lag_ms)} ms behind; "
                      "the input panel delivered events but the software/driver path was late.",
        })
    if touch["available"] and touch["stats"]["max_gap_ms"] > 150:
        warnings.append({
            "kind": "touch",
            "title": "Touch event gap",
            "detail": f"largest gap between consecutive touch events was "
                      f"{touch['stats']['max_gap_ms']:.0f} ms."
        })
    if touch["available"] and touch["stats"]["open"]:
        warnings.append({
            "kind": "touch",
            "title": "Touch sequence left down",
            "detail": f"{touch['stats']['open']} touch slot(s) had a TOUCH_DOWN without TOUCH_UP in the capture."
        })
    if top_thread and top_thread.get("peak_pct", 0) >= 80:
        warnings.append({
            "kind": "cpu",
            "title": "CPU thread spike",
            "detail": f"{top_thread.get('comm')} ({top_thread.get('process')} tid {top_thread.get('tid')}) "
                      f"peaked at {top_thread.get('peak_pct'):.1f}% CPU."
        })

    js_telemetry = {
        "fallback": telemetry.get("fallback", False),
        "duration": duration,
        "threads": [
            {
                "key": t.get("key"), "process": t.get("process"), "pid": t.get("pid"),
                "tid": t.get("tid"), "comm": t.get("comm"), "main": t.get("main", False),
                "avg_pct": t.get("avg_pct", 0), "peak_pct": t.get("peak_pct", 0),
                "samples": norm_samples(t.get("samples"), ("t", "pct")),
            }
            for t in threads
        ],
        "process_samples": {
            name: norm_samples(samples, ("t", "pct"))
            for name, samples in (telemetry.get("process_samples") or {}).items()
        },
        "cpu_freq": {
            cpu: {
                "avg_mhz": info.get("avg_mhz"), "min_mhz": info.get("min_mhz"),
                "max_mhz": info.get("max_mhz"),
                "samples": norm_samples(info.get("samples"), ("t", "mhz")),
            }
            for cpu, info in (telemetry.get("cpu_freq") or {}).items()
        },
        "gpu": {
            "name": gpu.get("name"), "governor": gpu.get("governor"),
            "available_mhz": gpu_available, "max_freq_seen_mhz": gpu_max,
            "capped": gpu_capped,
            "samples": norm_samples(gpu.get("samples"), ("t", "cur_mhz", "max_mhz")),
        },
        "drm_clients": telemetry.get("drm_clients") or [],
    }
    js_touch = {
        "available": touch["available"],
        "events": touch["events"],
        "stats": touch["stats"],
    }
    js_warnings = [
        {"t": w.get("t"), "kind": w.get("kind"), "title": w.get("title"), "detail": w.get("detail")}
        for w in warnings
    ]
    journal_markers = [{"t": e["t"], "text": e["text"], "warning": e["warning"]}
                       for e in journal["entries"] if e["t"] is not None]
    report_data = {
        "meta": {
            "name": dirpath.name,
            "path": str(dirpath),
            "duration": duration,
            "start_wall": telemetry.get("start_wall"),
            "processes": telemetry.get("processes") or {},
        },
        "telemetry": js_telemetry,
        "touch": js_touch,
        "perf": perf["rows"],
        "warnings": js_warnings,
        "journal_markers": journal_markers,
        "palette": PALETTE,
    }
    return {
        "dir": dirpath,
        "telemetry": telemetry,
        "perf": perf,
        "touch": touch,
        "journal": journal,
        "warnings": warnings,
        "top_thread": top_thread,
        "top_hotspot": top_hotspot,
        "duration": duration,
        "report_data": report_data,
    }


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def card(title: str, value: str, detail: str, cls: str = "") -> str:
    return (
        f'<div class="card {cls}"><div class="card-title">{esc(title)}</div>'
        f'<div class="card-value">{value}</div><div class="card-detail">{detail}</div></div>'
    )


def render_cards(data: dict) -> str:
    telemetry = data["telemetry"]
    gpu = telemetry.get("gpu") or {}
    threads = telemetry.get("threads") or []
    touch = data["touch"]
    journal = data["journal"]
    perf = data["perf"]
    cards = []
    if gpu:
        avail = gpu.get("available_mhz") or []
        seen = gpu.get("max_freq_seen_mhz") or []
        if gpu.get("capped") and avail and seen:
            cards.append(card(
                "GPU cap", f"{esc(seen[-1])} / {esc(max(avail))} MHz",
                f"max_freq is capped; available: {' '.join(map(str, avail))} MHz",
                "warn"))
        else:
            cards.append(card(
                "GPU cap", f"{esc(seen[-1]) if seen else '?'} MHz",
                f"available: {' '.join(map(str, avail)) or '?'} MHz; governor: {esc(gpu.get('governor', '?'))}"))
    else:
        cards.append(card("GPU", "no data", "telemetry has no GPU devfreq information"))
    top = data["top_thread"]
    if top:
        cards.append(card(
            "Hottest thread",
            f"{esc(top.get('comm'))} <span class='muted'>{esc(top.get('process'))} {esc(top.get('tid'))}</span>",
            f"avg {top.get('avg_pct', 0):.1f}% · peak {top.get('peak_pct', 0):.1f}% CPU",
            "warn" if top.get("peak_pct", 0) >= 80 else ""))
    else:
        cards.append(card("CPU threads", "no data", "telemetry has no per-thread samples"))
    if touch["available"]:
        stats = touch["stats"]
        detail = (f"down {stats['down']} · motion {stats['motion']} · up {stats['up']} · "
                  f"max gap {stats['max_gap_ms']:.0f} ms")
        if journal["lag_ms"]:
            detail += f" · libinput lag up to {max(journal['lag_ms'])} ms"
        cards.append(card("Touch events", f"{stats['total']} events", detail,
                          "warn" if journal["lag_ms"] or stats["open"] else ""))
    else:
        cards.append(card("Touch events", "none captured", "run touch/all mode while swiping"))
    if data["top_hotspot"]:
        hot = data["top_hotspot"]
        cards.append(card(
            "Top CPU hotspot",
            f"{esc(hot['symbol'])} <span class='muted'>{hot['pct']:.1f}%</span>",
            f"{esc(hot['thread'])} · {esc(hot['shared'])}"))
    else:
        cards.append(card("CPU hotspot", "no perf data", "run perf/all mode for stack samples"))
    return "".join(cards)


def render_findings(data: dict) -> str:
    if not data["warnings"]:
        return '<div class="finding ok">No obvious cap/lag warning detected in this capture.</div>'
    out = []
    for w in data["warnings"]:
        cls = "warn" if w["kind"] in ("gpu", "touch") else "info"
        out.append(f'<div class="finding {cls}"><strong>{esc(w["title"])}:</strong> {esc(w["detail"])}</div>')
    return "".join(out)


def render_thread_table(data: dict) -> str:
    threads = sorted(data["telemetry"].get("threads") or [],
                     key=lambda t: (t.get("avg_pct", 0), t.get("peak_pct", 0)), reverse=True)
    if not threads:
        return ""
    rows = []
    for t in threads:
        rows.append(
            "<tr>"
            f"<td>{esc(t.get('process'))}</td><td>{esc(t.get('tid'))}</td>"
            f"<td>{esc(t.get('comm'))}{' (main)' if t.get('main') else ''}</td>"
            f"<td class='num'>{t.get('avg_pct', 0):.1f}</td>"
            f"<td class='num'>{t.get('peak_pct', 0):.1f}</td>"
            "</tr>")
    return (
        '<details open><summary>Thread CPU summary</summary><table><thead><tr>'
        '<th>process</th><th>tid</th><th>thread</th><th class="num">avg %</th><th class="num">peak %</th>'
        '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></details>")


def render_cpu_table(data: dict) -> str:
    cpus = data["telemetry"].get("cpu_freq") or {}
    if not cpus:
        return ""
    rows = []
    for cpu in sorted(cpus, key=lambda item: int(item[3:] or "0") if item[3:].isdigit() else 999):
        info = cpus[cpu]
        rows.append(
            f"<tr><td>{esc(cpu)}</td><td class='num'>{info.get('avg_mhz', 0):.0f}</td>"
            f"<td class='num'>{info.get('min_mhz', 0):.0f}</td>"
            f"<td class='num'>{info.get('max_mhz', 0):.0f}</td></tr>")
    return (
        '<details><summary>CPU frequency summary</summary><table><thead><tr>'
        '<th>cpu</th><th class="num">avg MHz</th><th class="num">min MHz</th><th class="num">max MHz</th>'
        '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></details>")


def render_gpu_details(data: dict) -> str:
    gpu = data["telemetry"].get("gpu") or {}
    clients = data["telemetry"].get("drm_clients") or []
    if not gpu and not clients:
        return ""
    bits = []
    if gpu:
        bits.append(
            f"<p><strong>{esc(gpu.get('name', 'GPU'))}</strong> · governor "
            f"{esc(gpu.get('governor', '?'))} · available MHz "
            f"{esc(' '.join(map(str, gpu.get('available_mhz') or [])))} · max_freq seen "
            f"{esc(' '.join(map(str, gpu.get('max_freq_seen_mhz') or [])))}</p>")
        if gpu.get("capped"):
            bits.append('<p class="warn-text">GPU maximum frequency is capped below the top available frequency.</p>')
    if clients:
        rows = []
        for c in clients:
            rows.append(
                f"<tr><td>{esc(c.get('process'))}</td><td>{esc(c.get('pid'))}</td>"
                f"<td>{esc(c.get('client_id'))}</td><td>{esc(c.get('device'))}</td>"
                f"<td class='num'>{c.get('total_memory_kib', 0)} KiB</td>"
                f"<td class='num'>{c.get('resident_memory_kib', 0)} KiB</td>"
                f"<td class='num'>{c.get('cur_freq_fragment_mhz', 0):.0f} MHz</td></tr>")
        bits.append(
            '<table><thead><tr><th>process</th><th>pid</th><th>client</th><th>device</th>'
            '<th class="num">total</th><th class="num">resident</th><th class="num">frq MHz</th>'
            '</tr></thead><tbody>' + "".join(rows) + "</tbody></table>")
    return "<details open><summary>GPU and DRM clients</summary>" + "".join(bits) + "</details>"


def render_perf(data: dict) -> str:
    rows = data["perf"]["rows"]
    if not rows:
        return ""
    max_pct = max(row["pct"] for row in rows) or 1
    out = ['<section><h2>CPU perf hotspots</h2><p class="muted">Perf samples for phosh+phoc; '
           'bar width is share of total sampled CPU cycles.</p><div class="bars">']
    for row in rows[:30]:
        width = max(row["pct"] / max_pct * 100, 1)
        out.append(
            '<div class="bar-row" title="' + esc(f"{row['thread']} [{row['kind']}] {row['symbol']} ({row['shared']})") + '">'
            f'<div class="bar-label"><span class="mono">{esc(row["thread"])}</span> '
            f'<span class="muted">{esc(row["tid"])}</span></div>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{width:.1f}%"></div></div>'
            f'<div class="bar-value">{row["pct"]:.1f}%</div>'
            f'<div class="bar-symbol mono">{esc(row["symbol"])} <span class="muted">{esc(row["shared"])}</span></div>'
            '</div>')
    out.append("</div></section>")
    return "".join(out)


def render_touch(data: dict) -> str:
    touch = data["touch"]
    if not touch["available"]:
        return ""
    stats = touch["stats"]
    rows = []
    previous = None
    for event in touch["events"]:
        dt = (event["t"] - previous) * 1000 if previous is not None else 0.0
        previous = event["t"]
        coords = ""
        if "x" in event:
            coords = f"{event['x']:.1f} / {event['y']:.1f}"
        rows.append(
            f"<tr><td class='num'>{event['t']:+.3f}s</td><td class='num'>{dt:6.1f}</td>"
            f"<td>{esc(event['type'])}</td><td class='num'>{event.get('seat_slot', '')}</td>"
            f"<td class='num'>{esc(coords)}</td></tr>")
    seq_bits = []
    for i, seq in enumerate(stats.get("touches", []), 1):
        end = f"{seq['up_t']:+.3f}s" if seq.get("up_t") is not None else "open"
        seq_bits.append(
            f"#{i} slot {seq['slot']}: {seq['down_t']:+.3f}s → {end}, "
            f"{seq['points']} points, max jump {seq.get('max_jump', 0):.1f}")
    return (
        '<section><h2>Touch input</h2>'
        f'<p>{stats["down"]} down · {stats["motion"]} motion · {stats["up"]} up · '
        f'{stats["cancel"]} cancel · max gap {stats["max_gap_ms"]:.1f} ms · '
        f'max jump {stats["max_jump"]:.1f}</p>'
        + ('<p class="muted">' + esc("; ".join(seq_bits)) + '</p>' if seq_bits else "")
        + '<details><summary>Touch event table</summary><table><thead><tr>'
          '<th class="num">time</th><th class="num">dt ms</th><th>event</th>'
          '<th class="num">slot</th><th class="num">x / y</th></tr></thead><tbody>'
        + "".join(rows) + "</tbody></table></details></section>")


def render_journal(data: dict) -> str:
    entries = data["journal"]["entries"]
    if not entries:
        return ""
    rows = []
    for entry in entries:
        t = f"{entry['t']:+.3f}s" if entry.get("t") is not None else ""
        cls = "warn-line" if entry["warning"] else ""
        rows.append(f"<tr class='{cls}'><td class='num'>{esc(t)}</td><td class='mono'>{esc(entry['text'])}</td></tr>")
    return (
        '<section><h2>Journal warnings and markers</h2>'
        '<table><thead><tr><th class="num">relative time</th><th>line</th></tr></thead><tbody>'
        + "".join(rows) + "</tbody></table></section>")


def render_details(data: dict) -> str:
    dirpath = data["dir"]
    details = []
    for name, title in (("gdb.txt", "gdb all-thread backtraces"),
                        ("telemetry.txt", "telemetry text output"),
                        ("perf.txt", "perf report text"),
                        ("perf-symbols.txt", "perf report text (legacy name)")):
        text = read_text(dirpath / name)
        if text:
            details.append(f"<details><summary>{esc(title)}</summary><pre>{esc(text[:20000])}</pre></details>")
    links = []
    for name in ("perf.data", "touch-raw.yml", "telemetry.json", "telemetry.txt",
                 "perf.txt", "touch-events.txt", "journal.txt", "gdb.txt"):
        if (dirpath / name).exists():
            links.append(f'<a href="{esc(name)}">{esc(name)}</a>')
    out = []
    if links:
        out.append('<p class="links">Raw artifacts: ' + " · ".join(links) + "</p>")
    out.extend(details)
    return "".join(out)


def render_html(data: dict) -> str:
    report_data = json.dumps(data["report_data"], separators=(",", ":")).replace("</", "<\\/")
    meta = data["report_data"]["meta"]
    return f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>bigOS Phosh profile — {esc(meta["name"])}</title>
<style>
:root {{ color-scheme: dark; --bg:#15171c; --panel:#1e222a; --line:#313845; --text:#e7eaf0;
  --muted:#98a2b3; --accent:#5fb3ff; --warn:#ffb454; --bad:#ff6b6b; --good:#5dd39e; }}
* {{ box-sizing: border-box; }}
body {{ margin:0; background:var(--bg); color:var(--text); font:14px/1.45 system-ui, sans-serif; }}
main {{ max-width: 1500px; margin: 0 auto; padding: 20px 24px 64px; }}
h1 {{ font-size: 24px; margin: 0 0 4px; }}
h2 {{ font-size: 17px; margin: 28px 0 8px; }}
.meta {{ color: var(--muted); margin-bottom: 16px; }}
.cards {{ display:grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 12px; }}
.card {{ background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:12px 14px; }}
.card.warn {{ border-color:#8c6224; background:#211c13; }}
.card-title {{ color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.06em; }}
.card-value {{ font-size:19px; font-weight:650; margin:5px 0; }}
.card-detail {{ color:var(--muted); font-size:12px; }}
.muted {{ color:var(--muted); }}
.findings {{ margin:16px 0; }}
.finding {{ border-left:3px solid var(--line); padding:7px 11px; background:var(--panel); margin:6px 0; }}
.finding.warn {{ border-left-color:var(--warn); }}
.finding.info {{ border-left-color:var(--accent); }}
.finding.ok {{ border-left-color:var(--good); }}
.chart-wrap {{ background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:12px; margin:10px 0; position:relative; }}
.chart-head {{ display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; margin-bottom:6px; }}
.chart-title {{ font-weight:650; }}
.chart-note {{ color:var(--muted); font-size:12px; }}
.legend {{ display:flex; flex-wrap:wrap; gap:5px 12px; margin:4px 0 8px; font-size:12px; }}
.legend label {{ cursor:pointer; user-select:none; display:inline-flex; align-items:center; gap:5px; }}
.swatch {{ width:11px; height:11px; border-radius:2px; display:inline-block; }}
canvas {{ width:100%; height:280px; display:block; }}
#touchCanvas {{ height:210px; }}
#touchPath {{ height:320px; }}
.tooltip {{ position:absolute; pointer-events:none; display:none; background:#0d1015f2; border:1px solid var(--line);
  border-radius:8px; padding:8px 10px; font-size:12px; z-index:5; max-width:420px; box-shadow:0 4px 18px #0008; }}
.tooltip .row {{ display:flex; justify-content:space-between; gap:16px; }}
.tooltip .row span:first-child {{ color:var(--muted); }}
table {{ width:100%; border-collapse:collapse; margin:8px 0 16px; background:var(--panel); border:1px solid var(--line); }}
th, td {{ text-align:left; padding:6px 9px; border-bottom:1px solid var(--line); vertical-align:top; }}
th {{ color:var(--muted); font-size:12px; font-weight:600; }}
td.num, th.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
tr.warn-line td {{ color:var(--warn); }}
details {{ margin:12px 0; }}
summary {{ cursor:pointer; color:var(--accent); }}
pre {{ overflow:auto; background:#101318; border:1px solid var(--line); padding:12px; border-radius:8px;
  white-space:pre-wrap; font-size:12px; max-height:520px; }}
.mono {{ font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:12px; }}
.bars {{ background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:12px; }}
.bar-row {{ display:grid; grid-template-columns: 170px minmax(100px, 1fr) 58px minmax(180px, 1.3fr);
  gap:10px; align-items:center; padding:3px 0; }}
.bar-label, .bar-symbol {{ overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
.bar-track {{ background:#101318; height:13px; border-radius:3px; overflow:hidden; }}
.bar-fill {{ background:var(--accent); height:100%; }}
.bar-value {{ text-align:right; font-variant-numeric:tabular-nums; }}
.warn-text {{ color:var(--warn); }}
.links a {{ color:var(--accent); }}
@media (max-width: 900px) {{ .bar-row {{ grid-template-columns: 140px minmax(80px,1fr) 50px; }} .bar-symbol {{ grid-column: 1 / -1; }} }}
</style>
</head>
<body>
<main>
<h1>bigOS Phosh profile</h1>
<div class="meta">{esc(meta["name"])} · {data["duration"]:.2f}s ·
  start {esc(meta.get("start_wall") or "unknown")} · source {esc(meta["path"])}</div>
<div class="cards">{render_cards(data)}</div>
<div class="findings">{render_findings(data)}</div>

<section id="timelineSection">
<h2>Timeline</h2>
<p class="muted">Vertical markers on the CPU view show touch events and journal warnings.
Click thread legend items to hide/show them. Hover charts for values at a point in time.</p>
<div class="chart-wrap">
  <div class="chart-head"><span class="chart-title">CPU usage by thread (%)</span>
  <span class="chart-note">red ticks: TOUCH_DOWN · orange: TOUCH_MOTION · green: TOUCH_UP · dashed: journal warning</span></div>
  <div class="legend" id="cpuLegend"></div>
  <canvas id="cpuChart"></canvas>
  <div class="tooltip" id="cpuTip"></div>
</div>
<div class="chart-wrap">
  <div class="chart-head"><span class="chart-title">CPU frequency (MHz)</span><span class="chart-note">per online CPU</span></div>
  <div class="legend" id="freqLegend"></div>
  <canvas id="freqChart"></canvas>
  <div class="tooltip" id="freqTip"></div>
</div>
<div class="chart-wrap">
  <div class="chart-head"><span class="chart-title">GPU frequency (MHz)</span><span class="chart-note">current vs allowed max, available levels dashed</span></div>
  <div class="legend" id="gpuLegend"></div>
  <canvas id="gpuChart"></canvas>
  <div class="tooltip" id="gpuTip"></div>
</div>
</section>

<section id="touchSection">
<h2>Touch timeline and path</h2>
<div class="chart-wrap">
  <div class="chart-head"><span class="chart-title">Touch events over time</span><span class="chart-note">one lane per seat slot</span></div>
  <canvas id="touchCanvas"></canvas>
  <div class="tooltip" id="touchTip"></div>
</div>
<div class="chart-wrap">
  <div class="chart-head"><span class="chart-title">Touch path (normalized screen coordinates)</span><span class="chart-note">lines connect consecutive samples per touch; circles=down, squares=up</span></div>
  <canvas id="touchPath"></canvas>
</div>
</section>

{render_perf(data)}
{render_thread_table(data)}
{render_cpu_table(data)}
{render_gpu_details(data)}
{render_touch(data)}
{render_journal(data)}
{render_details(data)}

<p class="muted">Interpretation: CPU stacks are sampled by perf; per-thread CPU is from /proc task stats;
GPU info is Panfrost devfreq/DRM fdinfo (this kernel does not expose GPU busy percentage);
touch events are libinput normalized events plus raw evdev in the capture directory.</p>
</main>
<script>
const DATA = {report_data};
const PALETTE = DATA.palette;
const duration = Math.max(DATA.meta.duration || 0, 0.1);

function niceMax(value, fallback) {{
  if (!Number.isFinite(value) || value <= 0) return fallback;
  const p = Math.pow(10, Math.floor(Math.log10(value)));
  const n = value / p;
  let step;
  if (n <= 1) step = 1; else if (n <= 2) step = 2; else if (n <= 5) step = 5; else step = 10;
  return step * p;
}}
function timeTicks() {{
  const raw = duration / 8;
  const p = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 0.001))));
  const n = raw / p;
  const step = (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
  const ticks = [];
  for (let t = 0; t <= duration + step * 0.25; t += step) ticks.push(Math.min(t, duration));
  return ticks;
}}
function setup(canvas) {{
  const rect = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.round(rect.width * dpr));
  canvas.height = Math.max(1, Math.round(rect.height * dpr));
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return {{ctx, w: rect.width, h: rect.height}};
}}
function axes(ctx, w, h, yMax, yLabel) {{
  const m = {{l: 48, r: 14, t: 12, b: 26}};
  const pw = w - m.l - m.r, ph = h - m.t - m.b;
  ctx.clearRect(0, 0, w, h);
  ctx.font = '11px system-ui, sans-serif';
  ctx.fillStyle = '#98a2b3';
  ctx.strokeStyle = '#2b313c';
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {{
    const y = m.t + ph * i / 4;
    ctx.beginPath(); ctx.moveTo(m.l, y); ctx.lineTo(m.l + pw, y); ctx.stroke();
    ctx.fillText((yMax * (1 - i / 4)).toFixed(yMax >= 100 ? 0 : 1), 4, y + 4);
  }}
  for (const t of timeTicks()) {{
    const x = m.l + pw * t / duration;
    ctx.beginPath(); ctx.moveTo(x, m.t); ctx.lineTo(x, m.t + ph); ctx.stroke();
    ctx.fillText(t.toFixed(t < 10 ? 1 : 0) + 's', x - 10, h - 7);
  }}
  if (yLabel) {{
    ctx.save(); ctx.translate(12, m.t + ph / 2); ctx.rotate(-Math.PI / 2);
    ctx.fillText(yLabel, -30, 0); ctx.restore();
  }}
  return {{...m, pw, ph}};
}}
function xToTime(x, m) {{ return (x - m.l) / m.pw * duration; }}
function timeToX(t, m) {{ return m.l + m.pw * t / duration; }}
function nearestSample(samples, t) {{
  if (!samples.length) return [null, null];
  let lo = 0, hi = samples.length - 1;
  while (lo < hi) {{ const mid = (lo + hi) >> 1; if (samples[mid][0] < t) lo = mid + 1; else hi = mid; }}
  let best = lo;
  if (lo > 0 && Math.abs(samples[lo - 1][0] - t) <= Math.abs(samples[lo][0] - t)) best = lo - 1;
  return samples[best];
}}
function drawMarkers(ctx, m, includeTouch = true) {{
  if (includeTouch) {{
    for (const e of DATA.touch.events) {{
      if (!e.type.startsWith('TOUCH_') || e.t < 0 || e.t > duration) continue;
      const x = timeToX(e.t, m);
      ctx.save(); ctx.globalAlpha = 0.7; ctx.strokeStyle = e.type === 'TOUCH_DOWN' ? '#ff6b6b' :
        e.type === 'TOUCH_UP' ? '#5dd39e' : '#ffb454'; ctx.lineWidth = e.type === 'TOUCH_MOTION' ? 1 : 1.5;
      ctx.setLineDash(e.type === 'TOUCH_MOTION' ? [2, 3] : []);
      ctx.beginPath(); ctx.moveTo(x, m.t); ctx.lineTo(x, m.t + m.ph); ctx.stroke();
      ctx.restore();
    }}
  }}
  for (const w of DATA.journal_markers) {{
    if (w.t === null || w.t < 0 || w.t > duration) continue;
    const x = timeToX(w.t, m);
    ctx.save(); ctx.globalAlpha = 0.55; ctx.strokeStyle = '#ff6b6b'; ctx.setLineDash([5, 4]);
    ctx.beginPath(); ctx.moveTo(x, m.t); ctx.lineTo(x, m.t + m.ph); ctx.stroke(); ctx.restore();
  }}
}}
function drawLines(ctx, m, series, colorMap, yMax, step = false) {{
  ctx.save(); ctx.beginPath(); ctx.rect(m.l, m.t, m.pw, m.ph); ctx.clip();
  for (const s of series) {{
    if (!s.visible || !s.points.length) continue;
    ctx.strokeStyle = s.color; ctx.lineWidth = 1.6; ctx.beginPath();
    let first = true;
    for (const [t, v] of s.points) {{
      const x = timeToX(t, m), y = m.t + m.ph * (1 - Math.min(v, yMax) / yMax);
      if (first) {{ ctx.moveTo(x, y); first = false; }}
      else if (step) {{ ctx.lineTo(x, y); }} else {{ ctx.lineTo(x, y); }}
    }}
    ctx.stroke();
  }}
  ctx.restore();
}}
function tooltipAt(tipEl, evt, canvas, html, m) {{
  const rect = canvas.getBoundingClientRect();
  tipEl.innerHTML = html;
  tipEl.style.display = html ? 'block' : 'none';
  const x = evt.clientX - rect.left, y = evt.clientY - rect.top;
  tipEl.style.left = Math.min(rect.width - 260, x + 14) + 'px';
  tipEl.style.top = Math.max(4, y + 14) + 'px';
}}
function setupTooltip(canvas, tip, m, renderer) {{
  canvas.addEventListener('mousemove', evt => {{
    const rect = canvas.getBoundingClientRect();
    const t = xToTime(evt.clientX - rect.left, m);
    if (t < 0 || t > duration) {{ tip.style.display = 'none'; return; }}
    tooltipAt(tip, evt, canvas, renderer(t), m);
  }});
  canvas.addEventListener('mouseleave', () => {{ tip.style.display = 'none'; }});
}}

// CPU threads
const cpuCanvas = document.getElementById('cpuChart');
const cpuTip = document.getElementById('cpuTip');
const cpuThreads = DATA.telemetry.threads.map((t, i) => ({{
  ...t, color: PALETTE[i % PALETTE.length],
  visible: (t.samples.length > 0) && (t.peak_pct >= 0.5 || t.avg_pct >= 0.2 || t.main)
}})).sort((a, b) => (b.peak_pct - a.peak_pct) || (b.avg_pct - a.avg_pct));
const topThreads = cpuThreads.filter(t => t.samples.length).slice(0, 12);
const cpuLegend = document.getElementById('cpuLegend');
if (!DATA.telemetry.threads.some(t => t.samples.length)) {{
  cpuLegend.innerHTML = '<span class="muted">No time-series telemetry.json in this capture (re-run the profile for charts).</span>';
}}
for (const t of topThreads) {{
  const label = document.createElement('label');
  label.innerHTML = `<input type="checkbox" ${{t.visible ? 'checked' : ''}}><span class="swatch" style="background:${{t.color}}"></span>${{t.comm}} <span class="muted">${{t.process}} ${{t.tid}}</span>`;
  label.querySelector('input').addEventListener('change', e => {{ t.visible = e.target.checked; drawCPU(); }});
  cpuLegend.appendChild(label);
}}
function drawCPU() {{
  const {{ctx, w, h}} = setup(cpuCanvas);
  const peak = Math.max(10, ...topThreads.filter(t => t.visible).map(t => t.peak_pct || 0), 5);
  const yMax = niceMax(peak * 1.15, 10);
  const m = axes(ctx, w, h, yMax, 'CPU %');
  drawMarkers(ctx, m);
  drawLines(ctx, m, topThreads.map(t => ({{...t, points: t.samples}})), null, yMax);
  setupTooltip(cpuCanvas, cpuTip, m, t => {{
    const rows = topThreads.filter(s => s.visible).map(s => {{
      const [ts, val] = nearestSample(s.samples, t);
      return val === null ? null : `<div class="row"><span>${{s.comm}} ${{s.process}} ${{s.tid}}</span><span>${{val.toFixed(1)}}%</span></div>`;
    }}).filter(Boolean);
    const touches = DATA.touch.events.filter(e => e.t >= t - 0.06 && e.t <= t + 0.06 && e.type.startsWith('TOUCH_'));
    const tr = touches.slice(0, 4).map(e => `<div class="row"><span>${{e.type}} slot ${{e.seat_slot ?? '?'}}</span><span>${{e.x !== undefined ? e.x.toFixed(1)+'/'+e.y.toFixed(1) : ''}}</span></div>`).join('');
    return `<strong>${{t.toFixed(2)}}s</strong>${{rows.join('')}}${{tr}}`;
  }});
}}
window.addEventListener('resize', () => {{ drawCPU(); drawFreq(); drawGPU(); drawTouch(); drawPath(); }});

drawCPU();

// CPU frequencies
const freqCanvas = document.getElementById('freqChart');
const freqTip = document.getElementById('freqTip');
const cpus = Object.keys(DATA.telemetry.cpu_freq || {{}});
const freqSeries = cpus.map((cpu, i) => ({{
  cpu, color: PALETTE[(i + 3) % PALETTE.length], visible: true,
  points: DATA.telemetry.cpu_freq[cpu].samples
}}));
const freqLegend = document.getElementById('freqLegend');
for (const s of freqSeries) {{
  const label = document.createElement('label');
  label.innerHTML = `<input type="checkbox" checked><span class="swatch" style="background:${{s.color}}"></span>${{s.cpu}}`;
  label.querySelector('input').addEventListener('change', e => {{ s.visible = e.target.checked; drawFreq(); }});
  freqLegend.appendChild(label);
}}
function drawFreq() {{
  const {{ctx, w, h}} = setup(freqCanvas);
  const vals = freqSeries.filter(s => s.visible).flatMap(s => s.points.map(p => p[1]));
  const yMax = niceMax(Math.max(1, ...vals), 1000);
  const m = axes(ctx, w, h, yMax, 'MHz');
  drawLines(ctx, m, freqSeries, null, yMax);
  setupTooltip(freqCanvas, freqTip, m, t => {{
    if (!freqSeries.some(s => s.visible)) return '';
    const rows = freqSeries.filter(s => s.visible).map(s => {{
      const [ts, val] = nearestSample(s.points, t);
      return val === null ? '' : `<div class="row"><span>${{s.cpu}}</span><span>${{val.toFixed(0)}} MHz</span></div>`;
    }}).join('');
    return `<strong>${{t.toFixed(2)}}s</strong>${{rows}}`;
  }});
}}
drawFreq();

// GPU frequency
const gpuCanvas = document.getElementById('gpuChart');
const gpuTip = document.getElementById('gpuTip');
const gpu = DATA.telemetry.gpu || {{}};
const gpuSeries = [
  {{name: 'cur_freq', color: '#5fb3ff', visible: true, points: (gpu.samples || []).map(s => [s[0], s[1]])}},
  {{name: 'max_freq cap', color: '#ffb454', visible: true, points: (gpu.samples || []).map(s => [s[0], s[2]])}}
];
document.getElementById('gpuLegend').innerHTML = gpuSeries.map(s =>
  `<span class="legend"><span class="swatch" style="background:${{s.color}}"></span>${{s.name}}</span>`).join('') +
  `<span class="muted">${{(gpu.available_mhz || []).length ? 'available: ' + gpu.available_mhz.join(' / ') + ' MHz' : ''}}</span>`;
function drawGPU() {{
  const {{ctx, w, h}} = setup(gpuCanvas);
  const vals = [...(gpu.available_mhz || []), ...gpuSeries.flatMap(s => s.points.map(p => p[1]))];
  const yMax = niceMax(Math.max(1, ...vals), 600);
  const m = axes(ctx, w, h, yMax, 'MHz');
  ctx.save(); ctx.strokeStyle = '#596273'; ctx.fillStyle = '#98a2b3'; ctx.setLineDash([4, 4]); ctx.lineWidth = 1;
  for (const f of (gpu.available_mhz || [])) {{
    const y = m.t + m.ph * (1 - f / yMax);
    ctx.beginPath(); ctx.moveTo(m.l, y); ctx.lineTo(m.l + m.pw, y); ctx.stroke();
    ctx.fillText(f + ' MHz', m.l + 4, y - 3);
  }}
  ctx.restore();
  drawLines(ctx, m, gpuSeries, null, yMax);
  setupTooltip(gpuCanvas, gpuTip, m, t => {{
    const rows = gpuSeries.map(s => {{
      const [ts, val] = nearestSample(s.points, t);
      return val === null ? '' : `<div class="row"><span>${{s.name}}</span><span>${{val.toFixed(0)}} MHz</span></div>`;
    }}).join('');
    return `<strong>${{t.toFixed(2)}}s</strong>${{rows}}`;
  }});
}}
drawGPU();

// Touch timeline
const touchCanvas = document.getElementById('touchCanvas');
const touchTip = document.getElementById('touchTip');
const touchEvents = DATA.touch.events || [];
const touchLanes = [...new Set(touchEvents.map(e => e.seat_slot ?? 0))].sort((a, b) => a - b);
function drawTouch() {{
  const {{ctx, w, h}} = setup(touchCanvas);
  const m = {{l: 48, r: 14, t: 12, b: 26, get pw(){{return w - this.l - this.r;}}, get ph(){{return h - this.t - this.b;}}}};
  ctx.clearRect(0, 0, w, h);
  ctx.font = '11px system-ui, sans-serif'; ctx.strokeStyle = '#2b313c'; ctx.fillStyle = '#98a2b3';
  for (const t of timeTicks()) {{
    const x = m.l + m.pw * t / duration;
    ctx.beginPath(); ctx.moveTo(x, m.t); ctx.lineTo(x, m.t + m.ph); ctx.stroke();
    ctx.fillText(t.toFixed(t < 10 ? 1 : 0) + 's', x - 10, h - 7);
  }}
  if (!touchLanes.length) {{
    ctx.fillText('No touch events captured. Run touch or all mode while touching the screen.', m.l + 10, m.t + 24);
    return;
  }}
  const laneH = m.ph / touchLanes.length;
  touchLanes.forEach((slot, i) => {{
    const y = m.t + laneH * (i + 0.5);
    ctx.strokeStyle = '#252b35'; ctx.beginPath(); ctx.moveTo(m.l, y); ctx.lineTo(m.l + m.pw, y); ctx.stroke();
    ctx.fillStyle = '#98a2b3'; ctx.fillText('slot ' + slot, 4, y + 4);
    const evs = touchEvents.filter(e => (e.seat_slot ?? 0) === slot);
    let last = null;
    for (const e of evs) {{
      if (e.t < 0 || e.t > duration) continue;
      const x = timeToX(e.t, m);
      if (last && (e.type === 'TOUCH_MOTION' || e.type === 'TOUCH_DOWN')) {{
        ctx.strokeStyle = '#4e79a7'; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(last.x, y); ctx.lineTo(x, y); ctx.stroke();
      }}
      ctx.fillStyle = e.type === 'TOUCH_DOWN' ? '#ff6b6b' : e.type === 'TOUCH_UP' ? '#5dd39e' :
        e.type === 'TOUCH_CANCEL' ? '#ffb454' : '#5fb3ff';
      ctx.beginPath(); ctx.arc(x, y, e.type === 'TOUCH_DOWN' || e.type === 'TOUCH_UP' ? 4 : 2, 0, Math.PI * 2); ctx.fill();
      last = {{x, e}};
    }}
  }});
  setupTooltip(touchCanvas, touchTip, m, t => {{
    const evs = touchEvents.filter(e => Math.abs(e.t - t) < 0.08).slice(0, 6);
    if (!evs.length) return `<strong>${{t.toFixed(2)}}s</strong><div class="row"><span>no touch event</span></div>`;
    return `<strong>${{t.toFixed(2)}}s</strong>` + evs.map(e =>
      `<div class="row"><span>${{e.type}} slot ${{e.seat_slot ?? '?'}}</span><span>${{e.x !== undefined ? e.x.toFixed(1)+' / '+e.y.toFixed(1) : ''}}</span></div>`).join('');
  }});
}}
drawTouch();

// Touch path (x/y normalized 0..100)
function drawPath() {{
  const canvas = document.getElementById('touchPath');
  const {{ctx, w, h}} = setup(canvas);
  const m = {{l: 48, r: 16, t: 12, b: 26}};
  const pw = w - m.l - m.r, ph = h - m.t - m.b;
  ctx.clearRect(0, 0, w, h); ctx.strokeStyle = '#2b313c'; ctx.fillStyle = '#98a2b3'; ctx.font = '11px system-ui, sans-serif';
  for (let i = 0; i <= 4; i++) {{
    const x = m.l + pw * i / 4, y = m.t + ph * i / 4;
    ctx.beginPath(); ctx.moveTo(x, m.t); ctx.lineTo(x, m.t + ph); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(m.l, y); ctx.lineTo(m.l + pw, y); ctx.stroke();
    ctx.fillText((i * 25) + '', x - 5, h - 7);
    ctx.fillText((100 - i * 25) + '', 4, y + 4);
  }}
  const lanes = [...new Set(touchEvents.map(e => e.seat_slot ?? 0))];
  if (!lanes.length) {{ ctx.fillText('No touch path captured.', m.l + 10, m.t + 24); return; }}
  ctx.save(); ctx.beginPath(); ctx.rect(m.l, m.t, pw, ph); ctx.clip();
  const colors = PALETTE;
  let seq = 0;
  let current = {{}};
  for (const e of touchEvents) {{
    if (e.x === undefined || e.y === undefined) continue;
    const slot = e.seat_slot ?? 0;
    const x = m.l + pw * e.x / 100, y = m.t + ph * e.y / 100;
    if (e.type === 'TOUCH_DOWN') {{ current[slot] = {{x, y, color: colors[seq++ % colors.length]}}; }}
    const cur = current[slot];
    if (!cur) continue;
    ctx.strokeStyle = cur.color; ctx.lineWidth = 1.4;
    ctx.beginPath(); ctx.moveTo(cur.x, cur.y); ctx.lineTo(x, y); ctx.stroke();
    cur.x = x; cur.y = y;
    ctx.fillStyle = e.type === 'TOUCH_DOWN' ? '#ff6b6b' : e.type === 'TOUCH_UP' ? '#5dd39e' : cur.color;
    if (e.type === 'TOUCH_DOWN' || e.type === 'TOUCH_UP') {{
      ctx.beginPath(); ctx.arc(x, y, 4, 0, Math.PI * 2); ctx.fill();
    }} else {{
      ctx.beginPath(); ctx.arc(x, y, 1.6, 0, Math.PI * 2); ctx.fill();
    }}
  }}
  ctx.restore();
}}
drawPath();
</script>
</body>
</html>
'''


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="phosh-profile-report.py",
                                     description="Generate an HTML performance report from a Phosh profile capture.")
    parser.add_argument("profile", nargs="?", help="capture directory (default: newest under build/phosh-profile)")
    parser.add_argument("--output", "-o", help="output HTML path (default: <capture>/report.html)")
    parser.add_argument("--open", action="store_true", help="open the report in the default browser")
    parser.add_argument("--quiet", "-q", action="store_true", help="do not print the output path")
    ns = parser.parse_args(argv)
    dirpath = locate_profile(ns.profile)
    data = make_report_data(dirpath)
    output = Path(ns.output).expanduser() if ns.output else dirpath / "report.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_html(data))
    if not ns.quiet:
        print(output)
    if ns.open:
        subprocess.run(["xdg-open", str(output)], check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
