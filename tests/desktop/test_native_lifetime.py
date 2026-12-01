"""The window lifetime watchdog (safeflight.config.native_lifetime), without a GUI.

A plain sleeping process stands in for the Flet client, so these run on Windows,
macOS and Linux alike, also in CI.
"""

import subprocess
import sys
import time

import pytest

from safeflight.config import native_lifetime as nl

SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]


def start_watchdog():
    return subprocess.Popen(
        [sys.executable, "-m", "safeflight.config.native_lifetime"], stdin=subprocess.PIPE
    )


def wait_exit(process, timeout=10):
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        pytest.fail("process still running")


@pytest.fixture
def client():
    process = subprocess.Popen(SLEEPER)
    yield process
    if process.poll() is None:
        process.kill()
        process.wait()


def test_backend_end_closes_reported_client(client):
    watchdog = start_watchdog()
    watchdog.stdin.write(f"pid {client.pid}\n".encode())
    watchdog.stdin.close()  # what the OS does when the backend dies
    assert wait_exit(watchdog) == 0
    wait_exit(client)


def test_client_pid_read_from_flet_pid_file(client, tmp_path):
    # macOS starts the client through `open`: the real PID is only in Flet's PID file.
    pid_file = tmp_path / "flet.pid"
    pid_file.write_text(str(client.pid))
    launcher = subprocess.Popen([sys.executable, "-c", "pass"])
    launcher.wait()
    watchdog = start_watchdog()
    watchdog.stdin.write(f"pid {launcher.pid}\nfile {pid_file}\n".encode())
    watchdog.stdin.close()
    assert wait_exit(watchdog) == 0
    wait_exit(client)


def test_gone_client_and_missing_pid_file_are_ignored(tmp_path):
    # A clean shutdown: Flet closed the client and removed its PID file first.
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    watchdog = start_watchdog()
    watchdog.stdin.write(f"pid {gone.pid}\nfile {tmp_path / 'removed.pid'}\nnoise\n".encode())
    watchdog.stdin.close()
    assert wait_exit(watchdog) == 0


def test_watchdog_keeps_waiting_while_the_backend_lives(client):
    watchdog = start_watchdog()
    watchdog.stdin.write(f"pid {client.pid}\n".encode())
    watchdog.stdin.flush()
    time.sleep(1)
    assert watchdog.poll() is None and client.poll() is None
    watchdog.stdin.close()
    wait_exit(watchdog)
    wait_exit(client)


def test_killed_backend_closes_client(client, tmp_path):
    # The real case: a backend that binds the lifetime and is then killed outright.
    script = tmp_path / "backend.py"
    script.write_text(
        "import sys, time\n"
        "from safeflight.config import native_lifetime as nl\n"
        "nl._report_flet_clients = lambda: None  # no Flet here\n"
        "nl.bind_frontend_lifetime()\n"
        f"nl.watch_client({client.pid})\n"
        "print(nl._watchdog.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    backend = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True)
    watchdog_pid = int(backend.stdout.readline())
    backend.kill()  # SIGKILL / TerminateProcess: no cleanup code runs
    backend.wait()
    wait_exit(client)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and nl._alive(watchdog_pid) and sys.platform != "win32":
        time.sleep(0.1)
    if sys.platform != "win32":
        assert not nl._alive(watchdog_pid), "watchdog outlived its work"


def test_bind_wraps_flet_launchers_once(monkeypatch):
    import flet_desktop

    reported = []
    monkeypatch.setattr(
        nl, "watch_client", lambda pid, pid_file=None: reported.append((pid, pid_file))
    )
    monkeypatch.setattr(flet_desktop, "_safeflight_lifetime", False, raising=False)

    class Started:
        pid = 4242

    started = Started()
    monkeypatch.setattr(flet_desktop, "open_flet_view", lambda *a, **k: (started, "/tmp/x.pid"))
    # Restored after the test: the wrapper must not leak into other tests.
    monkeypatch.setattr(flet_desktop, "open_flet_view_async", flet_desktop.open_flet_view_async)
    nl._report_flet_clients()
    wrapped = flet_desktop.open_flet_view
    nl._report_flet_clients()  # idempotent: not wrapped twice
    assert flet_desktop.open_flet_view is wrapped
    assert wrapped("url", None, False) == (started, "/tmp/x.pid")  # passes through unchanged
    assert reported == [(4242, "/tmp/x.pid")]
