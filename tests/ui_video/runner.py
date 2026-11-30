"""Runs one UI video scenario in the real Flet app and writes its results.

    python tests/ui_video/runner.py <scenario> <output_dir>

Started by test_ui_video.py in its own process (a Flet app owns the process).
Each step waits for an expected state with a deadline instead of sleeping a
fixed time, and records a check: {"name", "ok", "detail", "at"}. The scenario
ends by writing ``result.json`` in ``output_dir`` (with the window captures)
and printing SCENARIO_DONE, then closes its window.

Scenarios:
  single       main view: RTSP live, map/video swap without restarting the
               player, refused source, no video, server outage and recovery.
  fleet        fleet view: RTSP <-> synthetic switches on both cards (the
               synthetic picture must be visible again after RTSP) and an
               outage of the RTSP server.
  flet_quirks  flet_video behaviours the design depends on (or avoids), to
               re-check when Flet is upgraded. Only playback itself is
               required; the other results are reported.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import flet as ft  # noqa: E402
import screen  # noqa: E402

RTSP_URL = os.environ.get("UI_VIDEO_RTSP_URL", "rtsp://127.0.0.1:18554/test")
CONTAINER = os.environ.get("UI_VIDEO_RTSP_CONTAINER", "safeflight-rtsp-test")
REFUSED_URL = "rtsp://127.0.0.1:18599/nada"  # nothing listens there


class Run:
    def __init__(self, name: str, out: Path):
        self.name, self.out = name, out
        self.t0 = time.monotonic()
        self.checks: list = []
        self.info: dict = {}
        self.shots: dict = {}
        # Flet clients that existed before this scenario (their windows are not ours).
        self.other_clients = screen.flet_client_pids() if screen.supported() else set()

    def now(self) -> float:
        return round(time.monotonic() - self.t0, 2)

    def log(self, *parts) -> None:
        print(f"[UI {self.now():6.1f}s]", *parts, flush=True)

    def check(self, name: str, ok: bool, detail="") -> bool:
        self.checks.append({"name": name, "ok": bool(ok), "detail": str(detail), "at": self.now()})
        self.log("PASS" if ok else "FAIL", name, detail)
        return bool(ok)

    async def ensure_visible(self) -> None:
        """Restore the window if someone minimized it: a minimized window is not redrawn
        either (no picture, no new players), which would fail checks for no app reason."""
        page = _PAGE
        if page is None or not page.window.minimized:
            return
        self.info["window_restored"] = self.info.get("window_restored", 0) + 1
        self.log("window was minimized during the test: restoring it")
        try:
            await asyncio.wait_for(page.window.to_front(), 3)
            await asyncio.sleep(1.0)
        except Exception as exc:
            self.log("could not restore the window:", exc)

    async def wait_for(self, name: str, predicate, timeout: float, detail=lambda: "") -> bool:
        """Poll ``predicate`` until true or ``timeout`` s; record how long it took."""
        start = time.monotonic()
        while True:
            await self.ensure_visible()
            try:
                ok = bool(predicate())
            except Exception as exc:  # a predicate must not end the scenario
                ok, error = False, f"{type(exc).__name__}: {exc}"
            else:
                error = ""
            elapsed = time.monotonic() - start
            if ok or elapsed >= timeout:
                return self.check(
                    name, ok, f"{elapsed:.1f}s/{timeout:.0f}s {detail()} {error}".strip()
                )
            await asyncio.sleep(0.2)

    async def picture(
        self,
        name: str,
        label: str,
        predicate,
        low=None,
        high=None,
        settle: float = 1.0,
        timeout: float = 5.0,
    ) -> None:
        """Capture until the share of ``predicate`` pixels is in [low, high] or ``timeout`` s pass.

        The window may repaint a moment after the state changed (a loaded machine
        delays the client), so one capture after a fixed wait is not enough."""
        await asyncio.sleep(settle)
        deadline = time.monotonic() + timeout
        while True:
            await self.ensure_visible()
            path = screen.capture(
                self.out / f"{len(self.shots) + 1:02d}_{label}.png", self.other_clients
            )
            value = screen.fraction(path, predicate) if path else None
            ok = (
                value is not None
                and (low is None or value >= low)
                and (high is None or value <= high)
            )
            if ok or path is None or time.monotonic() >= deadline:
                break
            path.unlink(missing_ok=True)
            await asyncio.sleep(0.5)
        self.shots[label] = str(path) if path else None
        if path is None:
            self.log(
                "capture unavailable:",
                label,
                "windows:",
                screen.flet_windows() if screen.supported() else "-",
                "other clients:",
                self.other_clients,
            )
        self.colour_check(name, path, predicate, low, high)

    def colour_check(self, name: str, path, predicate, low=None, high=None) -> None:
        """Share of pixels matching ``predicate``; skipped (info) when there is no capture."""
        if path is None:
            if screen.supported():  # on macOS a missing capture is a failure, not a skip
                self.check(name, False, "the app window could not be captured")
            else:
                self.info.setdefault("skipped_colour_checks", []).append(name)
            return
        value = screen.fraction(path, predicate)
        ok = (low is None or value >= low) and (high is None or value <= high)
        self.check(name, ok, f"{value:.4f} (expected {low}..{high}) {Path(path).name}")

    def write(self, error: str = "") -> None:
        result = {
            "scenario": self.name,
            "checks": self.checks,
            "info": self.info,
            "shots": self.shots,
            "error": error,
            "duration_s": self.now(),
        }
        (self.out / "result.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8"
        )


def rtsp_server(action: str) -> None:
    subprocess.run(["docker", action, CONTAINER], capture_output=True, timeout=60)


# -- single vehicle view ------------------------------------------------------------
def run_single(run: Run) -> None:
    sys.argv = ["safeflight"]
    import safeflight.app as A

    holder = {}
    original_init = A.SafeFlightApp.__init__

    def init(self, page):
        original_init(self, page)
        holder["app"] = self
        keep_visible(page, 1100, 720)
        page.run_task(scenario)

    async def scenario():
        app = holder["app"]
        lv = app.live_video
        snap = lv.snapshot
        state = lambda: snap().state  # noqa: E731
        desc = lambda: f"state={snap().label} attempts={snap().attempts} reason={snap().reason}"  # noqa: E731
        try:
            lv.set_source(RTSP_URL, "tcp", 1.0, 2.0)
            await run.wait_for("live: RTSP plays", lambda: state() == "live", 20, desc)
            await run.picture(
                "picture: test pattern in the mini video",
                "map_main_video_mini",
                screen.is_test_pattern,
                low=0.002,
                high=0.08,
                settle=1.5,
            )

            for target in ("video", "map"):
                before = snap()
                app._toggle_view()
                await asyncio.sleep(2.0)
                after = snap()
                run.check(
                    f"swap to {target}: player not restarted",
                    after.state == "live"
                    and after.attempts == before.attempts
                    and (after.live_for_s or 0) > (before.live_for_s or 0),
                    f"attempts {before.attempts}->{after.attempts} live {before.live_for_s}->{after.live_for_s}",
                )
                if target == "video":
                    await run.picture(
                        "picture: test pattern fills the main view",
                        "video_main",
                        screen.is_test_pattern,
                        low=0.05,
                        settle=0.5,
                    )

            lv.set_source(REFUSED_URL, "tcp", 1.0, 2.0)
            await run.wait_for(
                "refused source: error with reason",
                lambda: state() == "error" and "rechazada" in (snap().reason or ""),
                8,
                desc,
            )
            lv.set_source(RTSP_URL, "tcp", 1.0, 2.0)
            await run.wait_for("back to the good source: live", lambda: state() == "live", 15, desc)

            lv.set_source(None)
            await run.wait_for("no video: disabled", lambda: state() == "disabled", 3, desc)
            await run.picture(
                "picture: no test pattern without video",
                "no_video",
                screen.is_test_pattern,
                high=0.0005,
                settle=2.0,
            )
            lv.set_source(RTSP_URL, "tcp", 1.0, 2.0)
            await run.wait_for("video again: live", lambda: state() == "live", 15, desc)

            rtsp_server("stop")
            await run.wait_for("server stopped: not live", lambda: state() != "live", 8, desc)
            await asyncio.sleep(3)
            rtsp_server("start")
            await run.wait_for("server back: live again", lambda: state() == "live", 25, desc)
            run.info["final"] = desc()
            run.write()
        except Exception:
            run.write(traceback.format_exc())
        finally:
            rtsp_server("start")
            # Same path as the window's close button (disposes the player first).
            await finish(app.page, app._on_window_event(CLOSE_EVENT))

    A.SafeFlightApp.__init__ = init
    ft.context.disable_auto_update()
    ft.run(A.main)


# -- fleet view -----------------------------------------------------------------------
def run_fleet(run: Run) -> None:
    from safeflight.fleet.fleet import Fleet, VehicleConfig
    from safeflight.link.isolated_connection import Endpoint
    from safeflight.ui.fleet_app import FleetApp

    base = int(os.environ.get("UI_VIDEO_UDP_BASE", "15860"))
    fleet = Fleet(
        [
            VehicleConfig(
                "drone_01", "Dron 1", 1, Endpoint("udp", "127.0.0.1", base, base + 10), RTSP_URL
            ),
            VehicleConfig(
                "drone_02",
                "Dron 2",
                2,
                Endpoint("udp", "127.0.0.1", base + 1, base + 11),
                "sim:drone_02",
            ),
        ],
        log_dir=run.out / "fleet-logs",
    )

    def main(page):
        ui = FleetApp(page, fleet)
        keep_visible(page, 1100, 1000)  # tall enough for drone_02's card

        def video_line(key):
            return next(
                (line for line in ui.labels[key].value.split("\n") if line.startswith("Vídeo")), ""
            )

        def live_state(key):
            live = ui.live.get(key)
            return live.snapshot().state if live and live.playing_source else None

        def sim_frame(key):
            return ui.images[key].src

        async def frames_advance(name, key):
            first = sim_frame(key)
            await run.wait_for(
                name, lambda: sim_frame(key) != first and sim_frame(key) != ui.placeholder, 4
            )

        async def scenario():
            d = lambda k: lambda: f"{video_line(k)}"  # noqa: E731
            try:
                await run.wait_for(
                    "drone_01 RTSP live",
                    lambda: live_state("drone_01") == "live",
                    20,
                    d("drone_01"),
                )
                await run.wait_for(
                    "drone_02 synthetic",
                    lambda: "SIMULADO" in video_line("drone_02"),
                    5,
                    d("drone_02"),
                )
                await frames_advance("drone_02 synthetic frames advance", "drone_02")
                await run.picture(
                    "picture: drone_02 synthetic video visible",
                    "drone02_sim_start",
                    screen.is_drone02_sim,
                    low=0.005,
                    settle=1.0,
                )

                ui.attach_video("drone_02", RTSP_URL)
                await run.wait_for(
                    "drone_02 switched to RTSP: live",
                    lambda: live_state("drone_02") == "live",
                    20,
                    d("drone_02"),
                )
                await run.picture(
                    "picture: no synthetic video while drone_02 plays RTSP",
                    "drone02_rtsp",
                    screen.is_drone02_sim,
                    high=0.002,
                    settle=1.0,
                )

                ui.attach_video("drone_02", "sim:vuelta")
                await run.wait_for(
                    "drone_02 back to synthetic: status",
                    lambda: "SIMULADO · sim:vuelta" in video_line("drone_02"),
                    5,
                    d("drone_02"),
                )
                await frames_advance("drone_02 back to synthetic: frames advance", "drone_02")
                await run.picture(
                    "picture: drone_02 synthetic video visible again after RTSP",
                    "drone02_sim_again",
                    screen.is_drone02_sim,
                    low=0.005,
                    settle=1.0,
                )

                rtsp_server("stop")
                await run.wait_for(
                    "server stopped: drone_01 not live",
                    lambda: live_state("drone_01") != "live",
                    8,
                    d("drone_01"),
                )
                run.check(
                    "server stopped: drone_02 synthetic unaffected",
                    "SIMULADO" in video_line("drone_02"),
                    video_line("drone_02"),
                )
                await asyncio.sleep(3)
                rtsp_server("start")
                await run.wait_for(
                    "server back: drone_01 live again",
                    lambda: live_state("drone_01") == "live",
                    25,
                    d("drone_01"),
                )

                ui.attach_video("drone_01", "sim:uno")
                await run.wait_for(
                    "drone_01 to synthetic",
                    lambda: "SIMULADO · sim:uno" in video_line("drone_01"),
                    5,
                    d("drone_01"),
                )
                ui.attach_video("drone_01", RTSP_URL)
                await run.wait_for(
                    "drone_01 back to RTSP: live",
                    lambda: live_state("drone_01") == "live",
                    20,
                    d("drone_01"),
                )
                run.write()
            except Exception:
                run.write(traceback.format_exc())
            finally:
                rtsp_server("start")
                # Same path as the window's close button (disposes the players first).
                await finish(page, ui.window_event(CLOSE_EVENT))

        page.run_task(scenario)

    ft.context.disable_auto_update()
    ft.run(main)


# -- flet_video behaviours --------------------------------------------------------------
def run_flet_quirks(run: Run) -> None:
    import flet_video as fv

    def make_video(tag):
        hide = (
            {"controls": None}
            if "controls" in fv.Video.__dataclass_fields__
            else {"show_controls": False}
        )
        return fv.Video(
            playlist=[fv.VideoMedia(RTSP_URL)],
            autoplay=True,
            muted=True,
            wakelock=False,
            expand=True,
            fit=ft.BoxFit.COVER,
            configuration=fv.VideoConfiguration(
                mpv_properties={
                    "profile": "low-latency",
                    "cache": "no",
                    "untimed": True,
                    "rtsp-transport": "tcp",
                }
            ),
            **hide,
        )

    async def advancing(video, seconds=6.0) -> bool:
        first, end = None, time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                pos = (
                    await asyncio.wait_for(video.get_current_position(), 1.5)
                ).in_microseconds / 1e6
            except Exception:
                pos = None
            if pos is not None:
                if first is None:
                    first = pos
                elif pos > first + 0.5:
                    return True
            await asyncio.sleep(0.3)
        return False

    async def main(page: ft.Page):
        closes = []
        page.on_disconnect = lambda e: closes.append(run.now())
        a = ft.Container(width=320, height=180, bgcolor="black")
        b = ft.Container(width=320, height=180, bgcolor="black")
        c = ft.Container(width=200, height=40)
        page.add(ft.Row([a, b]), c)
        keep_visible(page, 700, 300)
        info = run.info
        try:
            try:
                c.content = ft.Text("x")
                c.update()
                c.content = None
                c.update()
                c.content = ft.Text("y")
                c.update()
                info["container_none_to_control"] = "ok"
            except RecursionError:
                info["container_none_to_control"] = "RecursionError"

            v1 = make_video("v1")
            a.content = v1
            a.update()
            run.check("a single player plays RTSP", await advancing(v1, 10))

            try:
                a.content = ft.Container()
                b.content = v1
                page.update()
                info["move_to_other_parent"] = "plays" if await advancing(v1) else "stopped"
            except RecursionError:
                info["move_to_other_parent"] = "RecursionError"

            b.content = ft.Container()
            page.update()
            played = 0
            for i in range(4):
                v = make_video(f"r{i}")
                a.content = v
                a.update()
                played += await advancing(v)
            info["recreated_players_that_play"] = f"{played}/4"
        except Exception:
            info["exception"] = traceback.format_exc()
        info["session_closes"] = len(closes)
        from importlib.metadata import version

        info["flet"], info["flet_video"] = version("flet"), version("flet-video")
        run.write()
        a.content = b.content = None  # dispose the players before the client exits
        page.update()
        await asyncio.sleep(0.7)
        await finish(page)

    ft.run(main)


_PAGE = None  # page of the running scenario (Run.ensure_visible)


def keep_visible(page, width: int, height: int) -> None:
    """Keep the window on top for the whole scenario: macOS stops redrawing a
    covered window, so a covered Flutter client neither paints the video nor
    builds new players, and window captures return the last painted frame.
    Always-on-top does not stop someone minimizing it: Run.ensure_visible
    restores it."""
    global _PAGE
    _PAGE = page
    page.window.width, page.window.height = width, height
    page.window.top, page.window.left = 40, 40
    page.window.always_on_top = True
    page.update()


CLOSE_EVENT = SimpleNamespace(type=ft.WindowEventType.CLOSE)


async def finish(page, close=None) -> None:
    """Close the window (with ``close``, the app's own close handler) and exit."""
    print("SCENARIO_DONE", flush=True)
    try:
        await asyncio.wait_for(close if close is not None else page.window.destroy(), 5)
    except Exception:
        traceback.print_exc()
    await asyncio.sleep(0.5)
    os._exit(0)


SCENARIOS = {"single": run_single, "fleet": run_fleet, "flet_quirks": run_flet_quirks}

if __name__ == "__main__":
    scenario, out = sys.argv[1], Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    SCENARIOS[scenario](Run(scenario, out))
