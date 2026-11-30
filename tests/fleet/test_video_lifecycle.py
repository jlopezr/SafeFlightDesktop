from PIL import Image
from test_fleet import authorize, wait

from safeflight.fleet.fleet_video import FleetVideo


def test_old_picture_is_removed_and_identical_frames_are_only_possible_freeze():
    clock = [0.0]
    video = FleetVideo("drone_01", "sim:test", clock=lambda: clock[0])
    assert video.snapshot()["stale"] and video.display_frame() is None
    video._publish(Image.new("RGB", (30, 20), "red"))
    clock[0] = 1
    assert video.display_frame() and not video.snapshot()["stale"]
    clock[0] = 3
    assert video.snapshot()["stale"] and video.display_frame() is None
    video._publish(Image.new("RGB", (30, 20), "red"))
    clock[0] = 6
    video._publish(Image.new("RGB", (30, 20), "red"))
    assert video.snapshot()["frozen"] and not video.snapshot()["stale"]
    video._publish(Image.new("RGB", (30, 20), "blue"))
    assert not video.snapshot()["frozen"]


def test_one_video_loss_does_not_revoke_mavlink_or_other_video(pair):
    fleet, _ = pair
    authorize(fleet, "drone_01")
    authorize(fleet, "drone_02")
    videos = [FleetVideo(k, "sim:" + k, stale_s=0.1).start() for k in fleet.vehicles]
    try:
        assert wait(lambda: all(v.frame_count > 1 for v in videos))
        videos[1].paused.set()
        assert wait(lambda: videos[1].snapshot()["stale"])
        previous = videos[0].frame_count
        assert wait(lambda: videos[0].frame_count > previous)
        assert all(s.manager.guard.state == "AUTHORIZED" for s in fleet.vehicles.values())
        assert all(s.manager.snapshot().heartbeat_age_s < 1 for s in fleet.vehicles.values())
    finally:
        for v in videos:
            v.close()


def test_synthetic_source_after_rtsp_shows_its_frames_again(tmp_path, monkeypatch):
    """A card that played RTSP keeps its (paused) native player; switching back to a
    synthetic source must show the synthetic frames and status, not the player's."""
    import asyncio
    import base64
    import importlib
    from types import SimpleNamespace

    from safeflight.fleet.fleet import Fleet, default_configs

    module = importlib.import_module("safeflight.ui.fleet_app")
    frame = base64.b64encode(b"synthetic-frame").decode()

    class Video:
        def __init__(self, key, source):
            self.source = source

        def start(self):
            return self

        def snapshot(self):
            return dict(status="SIMULADO", source=self.source)

        def display_frame(self):
            return frame

        def close(self):
            pass

    monkeypatch.setattr(module, "FleetVideo", Video)
    fleet = Fleet(default_configs(), log_dir=tmp_path / "logs")
    monkeypatch.setattr(fleet, "start", lambda: None)
    holder = {}
    page = SimpleNamespace(
        web=True,
        add=lambda *args: None,
        run_task=lambda *_: None,
        update=lambda: setattr(holder["ui"], "closed", True),
    )  # one refresh pass
    ui = module.FleetApp(page, fleet)
    holder["ui"] = ui
    ui.attach_video("drone_02", "rtsp://127.0.0.1:18554/test")
    assert "drone_02" in ui.live and not ui.image_layers["drone_02"].visible
    ui.attach_video("drone_02", "sim:vuelta")
    asyncio.run(ui.refresh())
    assert ui.image_layers["drone_02"].visible
    assert ui.images["drone_02"].src == b"synthetic-frame"
    assert "Vídeo: SIMULADO · sim:vuelta" in ui.labels["drone_02"].value


def test_window_close_releases_native_players_before_destroying_the_window():
    """A client that exits with live players can crash in libmpv (LiveVideo.release)."""
    import asyncio
    from types import SimpleNamespace

    import flet as ft

    from safeflight.ui.fleet_app import FleetApp

    order = []

    class Live:
        def __init__(self, key):
            self.key = key

        async def release(self):
            order.append("release " + self.key)

    async def destroy():
        order.append("destroy")

    app = object.__new__(FleetApp)
    app.fleet = SimpleNamespace(vehicles={})
    app.live = {"drone_01": Live("drone_01"), "drone_02": Live("drone_02")}
    app.close = lambda: order.append("close")
    app.page = SimpleNamespace(window=SimpleNamespace(destroy=destroy))
    asyncio.run(app.window_event(SimpleNamespace(type=ft.WindowEventType.CLOSE)))
    assert order == ["close", "release drone_01", "release drone_02", "destroy"]
