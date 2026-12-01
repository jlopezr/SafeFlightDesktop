"""Bind the Flet window to the backend's lifetime, the same way on Windows, macOS and Linux.

The Flet client is a separate process. After a hard backend crash (killed, out of
memory) it would stay open showing an old control display. To prevent that, the
backend starts a small watchdog process at launch and keeps the only write end of
a pipe to it. Whenever Flet opens a client, the backend writes down the pipe the PID
it started and the client's PID file, where the client writes its own PID (Flet's
own close_flet_view uses it: on macOS the started process is `open`, not the
client). However the backend ends, even SIGKILL, the operating system closes that
pipe; the watchdog then reads end-of-file and ends the clients it was told about.

This cannot retain flight authority or replace autopilot failsafes.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time

WATCHDOG_FLAG = "--frontend-watchdog"

_lock = threading.Lock()
_watchdog: subprocess.Popen | None = None


def _watchdog_command() -> list[str]:
    if getattr(sys, "frozen", False):
        # The packaged app runs itself; packaging/desktop/launch.py dispatches the flag.
        return [sys.executable, WATCHDOG_FLAG]
    return [sys.executable, "-m", "safeflight.config.native_lifetime"]


def bind_frontend_lifetime() -> None:
    """Start the watchdog and report every Flet client to it. Call once, before ft.run."""
    global _watchdog
    with _lock:
        if _watchdog is not None:
            return
        options: dict = dict(
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,  # the write end must stay with the backend alone
        )
        if sys.platform == "win32":
            options["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            )
        else:
            # Its own session: a signal to the backend's process group (Ctrl+C,
            # a closed terminal) must not take the watchdog down first.
            options["start_new_session"] = True
        _watchdog = subprocess.Popen(_watchdog_command(), **options)
    _report_flet_clients()


def watch_client(pid: int, pid_file: str | None = None) -> None:
    """Tell the watchdog to end this client if the backend dies."""
    with _lock:
        if _watchdog is None or _watchdog.stdin is None:
            return
        lines = f"pid {pid}\n" + (f"file {pid_file}\n" if pid_file else "")
        _watchdog.stdin.write(lines.encode("utf-8"))
        _watchdog.stdin.flush()


def _report_flet_clients() -> None:
    """Report the PID of each client Flet starts. Flet offers no hook, so wrap its launchers.

    flet.app imports these from flet_desktop at call time, so the wrappers are the
    ones it uses. Only the PID is read; arguments and results pass through unchanged.
    """
    import flet_desktop

    if getattr(flet_desktop, "_safeflight_lifetime", False):
        return
    launch_async = flet_desktop.open_flet_view_async
    launch = flet_desktop.open_flet_view

    async def open_flet_view_async(*args, **kwargs):
        process, pid_file = await launch_async(*args, **kwargs)
        watch_client(process.pid, pid_file)
        return process, pid_file

    def open_flet_view(*args, **kwargs):
        process, pid_file = launch(*args, **kwargs)
        watch_client(process.pid, pid_file)
        return process, pid_file

    flet_desktop.open_flet_view_async = open_flet_view_async
    flet_desktop.open_flet_view = open_flet_view
    flet_desktop._safeflight_lifetime = True  # pyright: ignore[reportAttributeAccessIssue]  (our marker)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def watchdog_main() -> int:
    """The watchdog: collect clients from stdin; at end-of-file, end those clients."""
    for name in ("SIGINT", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
    pids, pid_files = set(), []
    for raw in sys.stdin.buffer:
        kind, _, value = raw.decode("utf-8", "replace").strip().partition(" ")
        if kind == "pid" and value.isdigit():
            pids.add(int(value))
        elif kind == "file" and value:
            pid_files.append(value)
    # The backend has gone, cleanly or not. A client it closed itself is already gone,
    # and Flet removed its PID file then.
    for path in pid_files:
        try:
            with open(path, encoding="utf-8") as handle:
                pids.add(int(handle.read().strip()))
        except OSError, ValueError:
            pass
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)  # TerminateProcess on Windows
        except OSError:
            continue
    if sys.platform != "win32":
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and any(_alive(p) for p in pids):
            time.sleep(0.1)
        for pid in pids:
            if _alive(pid):
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
    return 0


if __name__ == "__main__":
    sys.exit(watchdog_main())
