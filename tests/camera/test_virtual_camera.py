"""Analytical geometry, identity/failure tests, and opt-in real external rendering.

FixtureRunner is only a subprocess test double; it does not validate projection.
The external tests independently check geographic colour axes in rendered pixels.
"""

import contextlib
import json
import math
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from safeflight.camera.virtual_camera import (  # noqa: E402
    CameraBinding,
    CaptureError,
    MapSource,
    NadirCamProvider,
    Optics,
    PoseSample,
    footprint,
    ground_offset,
    load_pinned_replay,
    sha256,
)

NOW = datetime(2026, 11, 29, 12, tzinfo=UTC)
BINDINGS = {"drone_01": CameraBinding(1, "link-one"), "drone_02": CameraBinding(2, "link-two")}
SOURCE = MapSource(
    "http://127.0.0.1:12345",
    "synthetic-grid",
    "Synthetic grid fixture",
    "test-data",
    image_kind="VIRTUAL_SYNTHETIC_GRID",
    acquisition_epoch="synthetic",
)


def sample(**changes):
    return replace(
        PoseSample(
            "drone_01",
            1,
            "link-one",
            NOW.isoformat(),
            "SYNTHETIC",
            0.0,
            0.0,
            60.0,
            "AGL",
            "synthetic flat terrain",
            0.0,
            0.0,
            0.0,
            mission_id="test-mission",
            run_id="synthetic-run",
        ),
        **changes,
    )


class FixtureRunner:
    """Only fabricates process output for parser/cache/identity unit tests."""

    def __init__(self):
        self.calls = []
        self.behavior = "ok"

    def __call__(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if self.behavior == "timeout":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if self.behavior == "error":
            return SimpleNamespace(returncode=1, stdout="", stderr="WMS exception fixture")
        if self.behavior == "network-timeout":
            return SimpleNamespace(
                returncode=1, stdout="", stderr="requests.exceptions.ReadTimeout"
            )
        opts = dict(zip(args[2::2], args[3::2], strict=False))
        width, height = int(opts["--width"]), int(opts["--height"])
        latitude, longitude = float(opts["--lat"]), float(opts["--lon"])
        pose = sample(
            latitude_deg=latitude,
            longitude_deg=longitude,
            altitude_m=float(opts["--alt"]) * math.cos(math.radians(latitude)),
            roll_rad=math.radians(float(opts["--roll"])),
            pitch_rad=math.radians(float(opts["--pitch"])),
            yaw_rad=math.radians(float(opts["--yaw"])),
        )
        geo = footprint(pose, Optics(width, height, float(opts["--hfov"])))
        if self.behavior == "invalid-png":
            Path(opts["--out"]).write_bytes(b"not a PNG")
        else:
            Image.new("RGB", (width, height), (int(abs(latitude) * 10000) % 255, 70, 90)).save(
                opts["--out"]
            )
        stdout = "\n".join(
            f"  corner_{i}: x={x:.3f}, y={y:.3f}" for i, (x, y) in enumerate(geo["epsg3857_xy"])
        )
        if self.behavior == "wrong-footprint":
            stdout = stdout.replace("corner_0:", "corner_9:")
        if self.behavior == "shifted-footprint":
            stdout = "\n".join(
                f"corner_{i}: x={x + 10:.3f}, y={y:.3f}"
                for i, (x, y) in enumerate(geo["epsg3857_xy"])
            )
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")


@pytest.fixture
def setup_provider(tmp_path):
    script = tmp_path / "fixture-engine.py"
    script.write_text("test fixture only, not the external renderer\n")
    runner = FixtureRunner()
    clock = [NOW]

    def make(**changes):
        kwargs = dict(
            script=script,
            interpreter=Path(sys.executable),
            output=tmp_path / "captures",
            bindings=BINDINGS,
            source=SOURCE,
            optics=Optics(128, 96, 70),
            script_sha256=sha256(script.read_bytes()),
            clock=lambda: clock[0],
            process_runner=runner,
        )
        kwargs.update(changes)
        return NadirCamProvider(**kwargs)

    return make, runner, clock, script


def test_analytical_nadir_pixel_centres():
    optics = Optics(400, 200, 90)
    pose = sample(altitude_m=100)
    assert ground_offset(pose, optics, 0, 0) == pytest.approx((-100, 50))
    assert ground_offset(pose, optics, 399, 199) == pytest.approx((99.5, -49.5))
    assert ground_offset(pose, optics, 200, 100) == pytest.approx((0, 0))


@pytest.mark.parametrize(
    "yaw,expected", [(0, (0, 50)), (90, (50, 0)), (180, (0, -50)), (270, (-50, 0))]
)
def test_image_top_cardinal_reference(yaw, expected):
    assert ground_offset(
        sample(altitude_m=100, yaw_rad=math.radians(yaw)), Optics(400, 200, 90), 200, 0
    ) == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize(
    "roll,pitch,expected",
    [(10, 0, (-60 * math.tan(math.radians(10)), 0)), (0, 10, (0, 60 * math.tan(math.radians(10))))],
)
def test_centre_ray_roll_pitch_signs(roll, pitch, expected):
    assert ground_offset(
        sample(roll_rad=math.radians(roll), pitch_rad=math.radians(pitch)),
        Optics(400, 200, 90),
        200,
        100,
    ) == pytest.approx(expected)


@pytest.mark.parametrize("latitude,scale", [(0, 1), (45, math.sqrt(2)), (60, 2)])
def test_mercator_scale_is_explicit_and_agl_unchanged(latitude, scale):
    pose = sample(latitude_deg=latitude, altitude_m=50)
    geometry = footprint(pose, Optics(400, 200, 90))
    assert geometry["renderer_altitude_parameter_m"] == pytest.approx(50 * scale)
    assert geometry["physical_altitude_agl_m"] == pose.altitude_m == 50
    assert geometry["local_east_north_m"][0] == pytest.approx((-50, 25))


@pytest.mark.parametrize(
    "change",
    [
        {"system_id": 2},
        {"system_id": True},
        {"component_id": 2},
        {"connection_id": "old-connection"},
        {"vehicle_id": "drone_02"},
        {"vehicle_id": "../escape"},
        {"latitude_deg": 90},
        {"longitude_deg": 181},
        {"latitude_deg": float("nan")},
        {"altitude_m": float("inf")},
        {"altitude_m": 0},
        {"altitude_reference": "RELATIVE_HOME"},
        {"altitude_reference": "MSL"},
        {"agl_source": ""},
        {"attitude_frame": "ENU"},
        {"camera_mount": "GIMBAL_UNKNOWN"},
        {"roll_rad": 30},
        {"timestamp_utc": "2026-11-29T12:00:00"},
        {"timestamp_utc": None},
        {"timestamp_utc": (NOW - timedelta(seconds=31)).isoformat()},
        {"timestamp_utc": (NOW + timedelta(seconds=6)).isoformat()},
        {"source_kind": "LIVE"},
        {"source_kind": "REPLAY"},
        {"plan_sha256": "bad-hash"},
    ],
)
def test_invalid_or_unbound_samples_never_start_renderer(setup_provider, change):
    make, runner, _, _ = setup_provider
    result = make().capture(sample(**change))
    assert result.state == "REJECTED" and result.image_path is None
    assert runner.calls == []


@pytest.mark.parametrize(
    "optics",
    [
        Optics(1, 480, 70),
        Optics(640, True, 70),
        Optics(4096, 4096, 70),
        Optics(640, 480, 179),
        Optics(640, 480, float("nan")),
    ],
)
def test_optical_limits(optics):
    with pytest.raises(CaptureError):
        optics.validate()


def test_horizon_is_rejected_before_execution(setup_provider):
    make, runner, _, _ = setup_provider
    result = make(optics=Optics(400, 400, 110)).capture(
        sample(roll_rad=math.radians(40), pitch_rad=math.radians(40))
    )
    assert result.state == "REJECTED" and not runner.calls


def test_two_concurrent_vehicles_keep_their_own_sidecars_and_hashes(setup_provider):
    make, runner, _, _ = setup_provider
    provider = make()
    a = sample()
    b = sample(
        vehicle_id="drone_02",
        system_id=2,
        connection_id="link-two",
        latitude_deg=0.001,
        yaw_rad=math.pi / 2,
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(provider.capture, (a, b)))
    assert len(runner.calls) == 2 and all(r.state == "OK" for r in results)
    for pose, result in zip((a, b), results, strict=False):
        d = json.loads(Path(result.metadata_path).read_text())
        assert d["sample"] == asdict(pose)
        assert d["capture_id"] == result.capture_id and d["image_sha256"] == sha256(
            Path(result.image_path).read_bytes()
        )
        assert pose.vehicle_id in Path(result.image_path).parts
        assert not d["physical_camera"] and not d["photogrammetric_validated"]
        assert (
            d["backend"]["upstream_commit"] is None
        )  # test double is never identified as upstream
    assert results[0].capture_id != results[1].capture_id


def test_frame_conversion_and_process_are_bounded_without_shell(setup_provider):
    make, runner, _, _ = setup_provider
    assert make().capture(sample(roll_rad=0.1, pitch_rad=-0.2, yaw_rad=math.pi / 2)).state == "OK"
    args, kwargs = runner.calls[0]
    opts = dict(zip(args[2::2], args[3::2], strict=False))
    assert float(opts["--roll"]) == pytest.approx(math.degrees(0.1))
    assert float(opts["--pitch"]) == pytest.approx(math.degrees(-0.2))
    assert float(opts["--yaw"]) == pytest.approx(90)
    assert 44 < kwargs["timeout"] <= 45 and not kwargs.get("shell", False)


def test_venv_interpreter_path_is_not_resolved_away(setup_provider, tmp_path):
    make, runner, _, _ = setup_provider
    alias = tmp_path / "venv-python"
    try:
        alias.symlink_to(sys.executable)
    except OSError:
        pytest.skip("Host does not permit creating symlinks")
    assert make(interpreter=alias).capture(sample()).state == "OK"
    assert runner.calls[0][0][0] == str(alias.absolute())


@pytest.mark.parametrize(
    "behavior,state",
    [
        ("timeout", "TIMEOUT"),
        ("network-timeout", "TIMEOUT"),
        ("error", "UNAVAILABLE"),
        ("invalid-png", "UNAVAILABLE"),
        ("wrong-footprint", "UNAVAILABLE"),
        ("shifted-footprint", "UNAVAILABLE"),
    ],
)
def test_timeout_service_and_geometry_errors_never_return_a_photo(setup_provider, behavior, state):
    make, runner, _, _ = setup_provider
    runner.behavior = behavior
    result = make().capture(sample())
    assert result.state == state and result.image_path is None
    assert json.loads(Path(result.metadata_path).read_text())["state"] == state


def test_cache_preserves_ownership_and_expires(setup_provider):
    make, runner, clock, _ = setup_provider
    provider = make(cache_ttl_s=1)
    first = provider.capture(sample())
    second = provider.capture(sample())
    assert first.state == second.state == "OK" and len(runner.calls) == 1
    d = json.loads(Path(second.metadata_path).read_text())
    assert d["cache_hit"]
    clock[0] += timedelta(seconds=2)
    assert provider.capture(sample()).state == "OK" and len(runner.calls) == 2
    # Identical pose in another vehicle still has its own cache namespace.
    assert (
        provider.capture(sample(vehicle_id="drone_02", system_id=2, connection_id="link-two")).state
        == "OK"
    )
    assert len(runner.calls) == 3


def test_changed_engine_is_rejected_even_with_cached_photo(setup_provider):
    make, runner, _, script = setup_provider
    provider = make()
    assert provider.capture(sample()).state == "OK"
    script.write_text("changed fixture engine")
    result = provider.capture(sample())
    assert result.state == "REJECTED" and result.image_path is None and len(runner.calls) == 1


def test_corrupt_cache_is_not_reused(setup_provider):
    make, runner, _, _ = setup_provider
    provider = make()
    assert provider.capture(sample()).state == "OK"
    next((provider.output / "cache").glob("*/image.png")).write_bytes(b"corrupt")
    result = provider.capture(sample())
    assert result.state == "OK" and len(runner.calls) == 2
    assert not json.loads(Path(result.metadata_path).read_text())["cache_hit"]


def test_replay_requires_independently_pinned_bytes_and_retains_origin(tmp_path, setup_provider):
    path = tmp_path / "synthetic-replay.json"
    path.write_text(json.dumps([asdict(sample(timestamp_utc="2020-01-01T00:00:00Z"))]))
    with pytest.raises(CaptureError):
        load_pinned_replay(path, "a" * 64)
    poses = load_pinned_replay(path, sha256(path.read_bytes()))
    assert poses[0].source_kind == "REPLAY" and poses[0].recorded_source_kind == "SYNTHETIC"
    make, _, _, _ = setup_provider
    result = make().capture(poses[0])
    assert result.state == "OK"
    d = json.loads(Path(result.metadata_path).read_text())
    assert d["sample"]["timestamp_utc"] == "2020-01-01T00:00:00Z"


def test_replay_does_not_fill_in_unrecorded_camera_frames(tmp_path):
    row = asdict(sample())
    del row["camera_mount"]
    p = tmp_path / "incomplete.json"
    p.write_text(json.dumps([row]))
    with pytest.raises(CaptureError):
        load_pinned_replay(p, sha256(p.read_bytes()))


def test_plan_and_mission_identity_are_retained_and_separate_cache_entries(setup_provider):
    make, runner, _, _ = setup_provider
    provider = make()
    for digest in ("a" * 64, "b" * 64):
        pose = sample(plan_sha256=digest, mission_id="versioned-demo", run_id="offline-run")
        result = provider.capture(pose)
        assert result.state == "OK"
        assert json.loads(Path(result.metadata_path).read_text())["sample"] == asdict(pose)
    assert len(runner.calls) == 2


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/wms?token=fixture",
        "https://user:example@host/wms",
        "http://example.org/wms",
    ],
)
def test_unsafe_map_configuration_rejected(url):
    with pytest.raises(CaptureError):
        replace(SOURCE, url=url).validate()


def test_duplicate_bindings_rejected(setup_provider):
    make, _, _, _ = setup_provider
    with pytest.raises(CaptureError):
        make(bindings={"a": CameraBinding(1, "a"), "b": CameraBinding(1, "b")})


@pytest.mark.parametrize(
    "binding",
    [
        CameraBinding(True, "a"),
        CameraBinding(0, "a"),
        CameraBinding(1, "a", 0),
        CameraBinding(1, ""),
        CameraBinding(1, None),
    ],
)
def test_malformed_bindings_rejected(setup_provider, binding):
    make, _, _, _ = setup_provider
    with pytest.raises(CaptureError):
        make(bindings={"drone_01": binding})


def test_busy_worker_has_a_bounded_deadline(setup_provider):
    make, runner, _, _ = setup_provider
    provider = make(timeout_s=0.02)
    provider._lock.acquire()
    try:
        result = provider.capture(sample())
    finally:
        provider._lock.release()
    assert result.state == "TIMEOUT" and not runner.calls and result.image_path is None


def test_unwritable_capture_root_returns_unavailable(setup_provider, tmp_path):
    make, runner, _, _ = setup_provider
    bad = tmp_path / "not-a-directory"
    bad.write_text("fixture")
    result = make(output=bad).capture(sample())
    assert result.state == "UNAVAILABLE" and result.image_path is None and not runner.calls


def test_import_has_no_vehicle_or_gui_dependencies():
    code = "import safeflight.camera.virtual_camera,sys; assert not any(n in sys.modules for n in ('pymavlink','dronekit','flet'))"
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True, timeout=10)


@pytest.fixture(scope="module")
def external_engine():
    value = os.environ.get("SAFEFLIGHT_NADIR_SCRIPT")
    if not value:
        pytest.skip("Opt-in external renderer is not installed/bundled with SafeFlight")
    from scripts.camera.virtual_camera_demo import start_grid_wms

    server = start_grid_wms()
    try:
        yield Path(value), server
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.camera_external
@pytest.mark.parametrize("yaw,channel,sign", [(0, 1, 1), (90, 0, 1), (180, 1, -1), (270, 0, -1)])
def test_actual_external_renderer_has_geographic_cardinal_orientation(
    external_engine, tmp_path, yaw, channel, sign
):
    script, server = external_engine
    source = replace(SOURCE, url=f"http://127.0.0.1:{server.server_port}")
    provider = NadirCamProvider(
        script,
        Path(os.environ.get("SAFEFLIGHT_NADIR_PYTHON", sys.executable)),
        tmp_path,
        BINDINGS,
        source,
        Optics(128, 96, 90),
        clock=lambda: NOW,
    )
    result = provider.capture(sample(yaw_rad=math.radians(yaw)))
    assert result.state == "OK", result.reason
    with Image.open(result.image_path) as image:
        top = image.getpixel((64, 35))[channel]
        bottom = image.getpixel((64, 60))[channel]
    assert sign * (top - bottom) > 5


@pytest.mark.camera_external
@pytest.mark.parametrize("roll,pitch,channel,sign", [(10, 0, 0, -1), (0, 10, 1, 1)])
def test_actual_external_tilt_displaces_centre_in_expected_direction(
    external_engine, tmp_path, roll, pitch, channel, sign
):
    script, server = external_engine
    source = replace(SOURCE, url=f"http://127.0.0.1:{server.server_port}")
    provider = NadirCamProvider(
        script,
        Path(os.environ.get("SAFEFLIGHT_NADIR_PYTHON", sys.executable)),
        tmp_path,
        BINDINGS,
        source,
        Optics(128, 96, 90),
        clock=lambda: NOW,
    )
    result = provider.capture(sample(roll_rad=math.radians(roll), pitch_rad=math.radians(pitch)))
    assert result.state == "OK", result.reason
    with Image.open(result.image_path) as image:
        value = image.getpixel((64, 48))[channel]
    assert sign * (value - 128) > 4


@pytest.mark.camera_external
@pytest.mark.parametrize("slow", [False, True])
def test_actual_external_wms_error_and_deadline(external_engine, tmp_path, slow):
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    contacted = threading.Event()

    class ErrorWms(BaseHTTPRequestHandler):
        def do_GET(self):
            contacted.set()
            if slow:
                time.sleep(3)
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            self.end_headers()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(
                    b"<ServiceExceptionReport>Test WMS failure</ServiceExceptionReport>"
                )

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), ErrorWms)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    script, _ = external_engine
    source = replace(SOURCE, url=f"http://127.0.0.1:{server.server_port}")
    provider = NadirCamProvider(
        script,
        Path(os.environ.get("SAFEFLIGHT_NADIR_PYTHON", sys.executable)),
        tmp_path,
        BINDINGS,
        source,
        Optics(128, 96, 90),
        clock=lambda: NOW,
        timeout_s=2 if slow else 10,
    )
    try:
        result = provider.capture(sample())
    finally:
        server.shutdown()
        server.server_close()
    assert contacted.is_set()
    assert result.state == ("TIMEOUT" if slow else "UNAVAILABLE") and result.image_path is None
