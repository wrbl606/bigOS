import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "scripts/dev/phosh-profile-report.py"


class PhoshProfileReportTests(unittest.TestCase):
    def _write_capture(self, root: Path) -> None:
        (root / "telemetry.json").write_text(json.dumps({
            "version": 1,
            "duration": 4.0,
            "start_monotonic": 1000.0,
            "start_wall": "2026-12-26T10:00:00+01:00",
            "processes": {"phosh": [100], "phoc": [200]},
            "threads": [{
                "key": "phosh:100:100", "process": "phosh", "pid": 100, "tid": 100,
                "comm": "phosh", "main": True, "avg_pct": 12.0, "peak_pct": 55.0,
                "samples": [{"t": 0.2, "pct": 10.0}, {"t": 0.4, "pct": 55.0},
                            {"t": 0.6, "pct": 20.0}],
            }],
            "process_samples": {"phosh": [{"t": 0.2, "pct": 10.0}], "phoc": []},
            "cpu_freq": {
                "cpu0": {"avg_mhz": 1150, "min_mhz": 650, "max_mhz": 1800,
                         "samples": [{"t": 0.2, "mhz": 1150.0}]},
                "cpu4": {"avg_mhz": 1500, "min_mhz": 400, "max_mhz": 2700,
                         "samples": [{"t": 0.2, "mhz": 2700.0}]},
            },
            "gpu": {
                "name": "17500000.gpu", "governor": "simple_ondemand",
                "available_mhz": [260, 455, 572], "max_freq_seen_mhz": [260],
                "capped": True,
                "samples": [{"t": 0.0, "cur_mhz": 260.0, "max_mhz": 260.0},
                            {"t": 0.2, "cur_mhz": 260.0, "max_mhz": 260.0}],
            },
            "drm_clients": [{
                "client_id": "1", "process": "phoc", "pid": 200,
                "device": "/dev/dri/renderD128", "total_memory_kib": 100,
                "shared_memory_kib": 0, "resident_memory_kib": 50,
                "cur_freq_fragment_mhz": 260.0,
                "cur_freq_vertex_tiler_mhz": 260.0,
            }],
        }))
        (root / "touch-events.txt").write_text(
            "-event2   DEVICE_ADDED                 s6sy761\n"
            "-event2   TOUCH_DOWN                 0 (0) +4294967.293s\t0 (0)  30.00/ 70.00 ( 30.00/ 70.00mm)\n"
            " event2   TOUCH_MOTION               +0.150s\t0 (0)  35.00/ 60.00 ( 35.00/ 60.00mm)\n"
            " event2   TOUCH_UP                   +0.250s\t0 (0)\n")
        (root / "journal.txt").write_text(
            "2026-12-26T10:00:03.400+01:00 bigos phoc[200]: [libinput] event2 - s6sy761: "
            "client bug: event processing lagging behind by 35ms, your system is too slow\n")
        (root / "perf.txt").write_text(
            "# Samples: 10  of event 'cycles'\n"
            "# Event count (approx.): 1000\n"
            "    50.00%  phosh     100:phosh    [.] phosh_shell_gesture    libphosh-0.45.so   - -\n"
            "    25.00%  phoc      200:phoc     [k] panfrost_job_run       [kernel.kallsyms]  - -\n")

    def test_report_from_json_touch_perf_and_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_capture(root)
            out = subprocess.run([sys.executable, str(REPORT), str(root)],
                                 capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            report = root / "report.html"
            self.assertTrue(report.exists())
            text = report.read_text()
            for needle in ("bigOS Phosh profile", "GPU maximum frequency capped",
                           "libinput event-processing lag", "phosh_shell_gesture",
                           "TOUCH_DOWN", "cpuChart", "touchPath", "const DATA ="):
                self.assertIn(needle, text)
            self.assertEqual(out.stdout.strip(), str(report))

    def test_fallback_old_telemetry_still_renders(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "telemetry.txt").write_text(
                "== Phosh telemetry (2.0s, 100 Hz ticks)\n"
                "-- phosh (pid 10): total 5.0% CPU\n"
                "    5.0     20.0  10/10   phosh (main)\n"
                "  cpu0: avg 1150, min 650, max 1800\n"
                "-- GPU (gpu)\n"
                "  governor: simple_ondemand\n"
                "  available MHz: 260 455 572\n"
                "  max_freq seen (MHz): 260\n"
                "  WARNING: GPU max_freq (260 MHz) is below the top available frequency (572 MHz); the GPU cannot boost above that cap.\n")
            out = subprocess.run([sys.executable, str(REPORT), str(root)],
                                 capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (root / "report.html").read_text()
            self.assertIn("GPU maximum frequency capped", text)
            self.assertIn("No time-series telemetry.json", text)


if __name__ == "__main__":
    unittest.main()
