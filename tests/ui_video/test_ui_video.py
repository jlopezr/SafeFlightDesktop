"""Real-app video scenarios (see runner.py). Run: .venv/bin/python -m pytest tests/ui_video"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import flet_client_pids

CRASH_DIR = Path.home() / "Library" / "Logs" / "DiagnosticReports"


def flet_crash_reports() -> set:
    return {p.name for p in CRASH_DIR.glob("Flet-*.ips")} if sys.platform == "darwin" else set()


RUNNER = Path(__file__).with_name("runner.py")
CRASH_REPORT_WAIT_S = 12
TIMEOUT_S = 240

pytestmark = pytest.mark.ui_video


def run_scenario(name, out: Path, env) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    before = flet_client_pids()
    crashes_before = flet_crash_reports()
    log_path = out / "runner.log"
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [sys.executable, str(RUNNER), name, str(out)],
            cwd=str(RUNNER.parents[2]),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            proc.wait(timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        finally:
            for pid in flet_client_pids() - before:  # a client left behind by this run
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            subprocess.run(
                ["docker", "start", "safeflight-rtsp-test"], capture_output=True, timeout=60
            )
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    # macOS writes a crash report some seconds after the client dies (seen > 3 s).
    deadline = time.monotonic() + CRASH_REPORT_WAIT_S
    while (
        sys.platform == "darwin"
        and time.monotonic() < deadline
        and not (flet_crash_reports() - crashes_before)
    ):
        time.sleep(0.5)
    result_path = out / "result.json"
    assert result_path.exists(), (
        f"{name}: no result.json (exit {proc.returncode})\n{log_text[-3000:]}"
    )
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["log"] = log_text
    result["crash_reports"] = sorted(flet_crash_reports() - crashes_before)
    return result


def assert_scenario(result: dict) -> None:
    failed = [c for c in result["checks"] if not c["ok"]]
    summary = "\n".join(
        f"  {'ok  ' if c['ok'] else 'FAIL'} {c['name']}: {c['detail']}" for c in result["checks"]
    )
    print(f"\n{result['scenario']} ({result['duration_s']} s)\n{summary}\ninfo: {result['info']}")
    assert not result["error"], result["error"]
    assert result["checks"], "the scenario recorded no checks"
    done = result["log"].find("SCENARIO_DONE")
    closed = result["log"].find("SESIÓN CERRADA")
    assert closed == -1 or closed > done, "the Flet session closed during the scenario"
    assert not result["crash_reports"], (
        f"the Flet client crashed: {result['crash_reports']} (~/Library/Logs/DiagnosticReports)"
    )
    assert not failed, "failed checks:\n" + "\n".join(
        f"  {c['name']}: {c['detail']}" for c in failed
    )


@pytest.mark.parametrize("scenario", ["single", "fleet"])
def test_video_scenario(scenario, rtsp_server, results_dir, scenario_env):
    assert_scenario(run_scenario(scenario, results_dir / scenario, scenario_env))


def test_flet_video_behaviours(rtsp_server, results_dir, scenario_env):
    """Only playback is required; the rest documents the installed Flet (see result.json)."""
    assert_scenario(run_scenario("flet_quirks", results_dir / "flet_quirks", scenario_env))
