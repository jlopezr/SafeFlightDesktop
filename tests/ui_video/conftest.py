"""Fixtures for the UI video tests (real app, real window, RTSP test server).

Not part of the default ``pytest`` run (see pytest.ini testpaths); run them with

    .venv/bin/python -m pytest tests/ui_video

They need a desktop session (the Flet window opens on screen), Docker for the
RTSP test server (scripts/rtsp-test-server) and, for the picture checks, macOS
(window captures). Results and captures go to build/ui-video/<timestamp>/.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "scripts" / "rtsp-test-server" / "docker-compose.yml"
CONTAINER = "safeflight-rtsp-test"
RTSP_PORT = 18554


def _docker_ok() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True, timeout=30).returncode == 0


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


@pytest.fixture(scope="session")
def rtsp_server():
    """Starts (or reuses) the RTSP test server; left running afterwards."""
    if not _docker_ok():
        pytest.skip("Docker is not available: the RTSP test server cannot start")
    subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE), "up", "-d"], capture_output=True, timeout=300
    )
    subprocess.run(["docker", "start", CONTAINER], capture_output=True, timeout=60)
    deadline = time.monotonic() + 60
    while not _port_open(RTSP_PORT):
        if time.monotonic() > deadline:
            pytest.fail(f"RTSP test server not listening on {RTSP_PORT}")
        time.sleep(1)
    time.sleep(2)  # the ffmpeg publisher starts with the server
    return f"rtsp://127.0.0.1:{RTSP_PORT}/test"


@pytest.fixture(scope="session")
def results_dir():
    path = ROOT / "build" / "ui-video" / time.strftime("%Y%m%d-%H%M%S")
    path.mkdir(parents=True, exist_ok=True)
    return path


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def flet_client_pids() -> set:
    """PIDs of running Flet desktop clients (macOS/Linux)."""
    if sys.platform.startswith("win"):
        return set()
    pattern = "Flet.app/Contents/MacOS/Flet" if sys.platform == "darwin" else "flet/flet"
    out = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True)
    return {int(p) for p in out.stdout.split()}


@pytest.fixture
def scenario_env(tmp_path):
    env = dict(os.environ)
    env.update(
        {
            "SAFEFLIGHT_CONFIG_DIR": str(tmp_path / "config"),
            "SAFEFLIGHT_LOG_DIR": str(tmp_path / "logs"),
            "SIM_conn_str": f"udpin:0.0.0.0:{free_udp_port()}",
            "UI_VIDEO_UDP_BASE": str(free_udp_port()),
            "ENV_MODE": "dev",
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env
