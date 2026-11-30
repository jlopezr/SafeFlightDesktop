"""Finite, read-only virtual photographs. No GUI, vehicle links or flight commands.

The external renderer is deliberately not bundled. Camera/body convention:
fixed nadir, image right = body right, image top = body forward; body FRD,
attitude in radians, aerospace body-to-NED yaw/pitch/roll.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit
from uuid import uuid4

UPSTREAM_COMMIT = "f814059d8dabe4ffa02aedc064b3b6b50d924754"
UPSTREAM_SCRIPT_SHA256 = "c8e5183efc92ed58085dfaf8ec96bc63dd129725561f9e174bd84d4120609853"
EARTH_RADIUS_M = 6378137.0


class CaptureError(ValueError):
    pass


class CaptureTimeout(CaptureError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise CaptureError("Timestamp must include its UTC offset")
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class CameraBinding:
    system_id: int
    connection_id: str
    component_id: int = 1


@dataclass(frozen=True)
class PoseSample:
    vehicle_id: str
    system_id: int
    connection_id: str
    timestamp_utc: str
    source_kind: str
    latitude_deg: float
    longitude_deg: float
    altitude_m: float
    altitude_reference: str
    agl_source: str
    roll_rad: float
    pitch_rad: float
    yaw_rad: float
    component_id: int = 1
    attitude_frame: str = "NED_FRD_RADIANS"
    camera_mount: str = "FIXED_NADIR"
    mission_id: str | None = None
    run_id: str | None = None
    plan_sha256: str | None = None
    replay_sha256: str | None = None
    source_reference: str | None = None
    recorded_source_kind: str | None = None


@dataclass(frozen=True)
class Optics:
    width_px: int = 640
    height_px: int = 480
    hfov_deg: float = 70.0

    def validate(self):
        if (
            type(self.width_px) is not int
            or type(self.height_px) is not int
            or not 32 <= self.width_px <= 4096
            or not 32 <= self.height_px <= 4096
            or self.width_px * self.height_px > 2_000_000
            or not math.isfinite(self.hfov_deg)
            or not 5 <= self.hfov_deg <= 110
        ):
            raise CaptureError("Unsupported optics or image dimensions")


@dataclass(frozen=True)
class MapSource:
    url: str
    layer: str
    attribution: str
    license_url: str
    image_kind: str = "VIRTUAL_ORTHOPHOTO"
    acquisition_epoch: str | None = None

    def validate(self):
        p = urlsplit(self.url)
        local_fixture = (
            p.scheme == "http"
            and p.hostname == "127.0.0.1"
            and self.image_kind == "VIRTUAL_SYNTHETIC_GRID"
        )
        if (
            not p.hostname
            or (p.scheme != "https" and not local_fixture)
            or p.username
            or p.password
            or p.query
            or p.fragment
            or not self.layer
            or not self.attribution
            or not self.license_url
            or self.image_kind not in ("VIRTUAL_ORTHOPHOTO", "VIRTUAL_SYNTHETIC_GRID")
        ):
            raise CaptureError(
                "Map source must be attributed and contain no URL credentials or query"
            )


@dataclass(frozen=True)
class CaptureResult:
    state: str
    capture_id: str
    vehicle_id: str
    image_path: str | None
    metadata_path: str | None
    reason: str = ""


class CameraProvider(Protocol):
    def capture(self, sample: PoseSample) -> CaptureResult: ...


def validate_pose(
    sample: PoseSample, bindings: dict[str, CameraBinding], now: datetime, max_age_s: float
):
    binding = bindings.get(sample.vehicle_id)
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", sample.vehicle_id)
        or type(sample.system_id) is not int
        or not 1 <= sample.system_id <= 255
        or binding is None
        or binding.system_id != sample.system_id
        or binding.component_id != sample.component_id
        or binding.connection_id != sample.connection_id
        or type(sample.component_id) is not int
        or not 1 <= sample.component_id <= 255
        or not sample.connection_id
    ):
        raise CaptureError("Vehicle/SYSID/connection identity mismatch")
    values = (
        sample.latitude_deg,
        sample.longitude_deg,
        sample.altitude_m,
        sample.roll_rad,
        sample.pitch_rad,
        sample.yaw_rad,
    )
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
        raise CaptureError("Pose must contain finite numeric measurements")
    if not -85 < sample.latitude_deg < 85 or not -180 <= sample.longitude_deg <= 180:
        raise CaptureError("Coordinates outside supported WGS84/Web Mercator area")
    if (
        sample.altitude_reference != "AGL"
        or not sample.agl_source
        or not 0.5 <= sample.altitude_m <= 500
    ):
        raise CaptureError("An explicit positive AGL is required; HOME/MSL is not AGL")
    if (
        sample.attitude_frame != "NED_FRD_RADIANS"
        or sample.camera_mount != "FIXED_NADIR"
        or abs(sample.roll_rad) > math.radians(40)
        or abs(sample.pitch_rad) > math.radians(40)
        or abs(sample.yaw_rad) > 2 * math.pi
    ):
        raise CaptureError("Unsupported attitude units, frame, mount or inclination")
    if sample.source_kind not in ("SYNTHETIC", "REPLAY"):
        raise CaptureError("This provider accepts explicit synthetic or pinned replay samples only")
    if not isinstance(sample.timestamp_utc, str):
        raise CaptureError("Timestamp must be an ISO-8601 string")
    for value in (sample.mission_id, sample.run_id):
        if value is not None and (not isinstance(value, str) or not value or len(value) > 128):
            raise CaptureError("Mission/run identifiers must be explicit bounded strings")
    age = (now - utc(sample.timestamp_utc)).total_seconds()
    if age < -5 or (sample.source_kind == "SYNTHETIC" and age > max_age_s):
        raise CaptureError("Pose timestamp is future or stale")
    if sample.source_kind == "REPLAY" and (
        not sample.source_reference or not re.fullmatch(r"[0-9a-f]{64}", sample.replay_sha256 or "")
    ):
        raise CaptureError("Replay needs a verified source reference and SHA-256")
    if sample.plan_sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", sample.plan_sha256):
        raise CaptureError("Malformed plan SHA-256")


def ground_offset(sample: PoseSample, optics: Optics, u: float, v: float) -> tuple[float, float]:
    """Ray-plane intersection in local east/north metres, using FRD -> NED.

    This independent analytical calculation checks the external engine, whose
    public stdout is experimental rather than a stable machine-readable API.
    """
    focal = optics.width_px / (2 * math.tan(math.radians(optics.hfov_deg) / 2))
    forward, right, down = (
        -(v - optics.height_px / 2) / focal,
        (u - optics.width_px / 2) / focal,
        1.0,
    )
    sr, cr = math.sin(sample.roll_rad), math.cos(sample.roll_rad)
    sp, cp = math.sin(sample.pitch_rad), math.cos(sample.pitch_rad)
    sy, cy = math.sin(sample.yaw_rad), math.cos(sample.yaw_rad)
    north = cp * cy * forward + (sr * sp * cy - cr * sy) * right + (cr * sp * cy + sr * sy) * down
    east = cp * sy * forward + (sr * sp * sy + cr * cy) * right + (cr * sp * sy - sr * cy) * down
    ray_down = -sp * forward + sr * cp * right + cr * cp * down
    if ray_down <= 0.05:
        raise CaptureError("Camera ray does not safely intersect flat ground")
    east, north = sample.altitude_m * east / ray_down, sample.altitude_m * north / ray_down
    if math.hypot(east, north) > 1000:
        raise CaptureError("Footprint exceeds the supported local 1 km radius")
    return east, north


def footprint(sample: PoseSample, optics: Optics) -> dict:
    optics.validate()
    lat = math.radians(sample.latitude_deg)
    scale = 1 / math.cos(lat)
    cx = EARTH_RADIUS_M * math.radians(sample.longitude_deg)
    cy = EARTH_RADIUS_M * math.log(math.tan(math.pi / 4 + lat / 2))
    pixels = (
        (0, 0),
        (optics.width_px - 1, 0),
        (optics.width_px - 1, optics.height_px - 1),
        (0, optics.height_px - 1),
    )
    en = [ground_offset(sample, optics, *pixel) for pixel in pixels]
    xy = [(cx + e * scale, cy + n * scale) for e, n in en]
    lonlat = [
        (
            math.degrees(x / EARTH_RADIUS_M),
            math.degrees(2 * math.atan(math.exp(y / EARTH_RADIUS_M)) - math.pi / 2),
        )
        for x, y in xy
    ]
    if any(not -180 <= lon <= 180 or not -85 < latitude < 85 for lon, latitude in lonlat):
        raise CaptureError("Footprint crosses the supported map boundary")
    return dict(
        corner_order="TL,TR,BR,BL (pixel centres 0..width-1)",
        local_east_north_m=en,
        epsg3857_xy=xy,
        epsg4326_lonlat=lonlat,
        local_mercator_scale=scale,
        renderer_altitude_parameter_m=sample.altitude_m * scale,
        physical_altitude_agl_m=sample.altitude_m,
        approximation="Local spherical Mercator scale; flat terrain, radius <= 1 km; not survey grade",
    )


def load_pinned_replay(path: Path, trusted_sha256: str) -> list[PoseSample]:
    """The caller must obtain the expected digest independently from trusted evidence.

    A digest verifies bytes, not a flight, the author, or current telemetry.
    The source remains REPLAY, irrespective of capture time.
    """
    data = path.read_bytes()
    if not re.fullmatch(r"[0-9a-f]{64}", trusted_sha256) or sha256(data) != trusted_sha256:
        raise CaptureError("Replay digest differs from the independently pinned source")
    rows = json.loads(data)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise CaptureError("Replay must be a list of explicit pose records")
    samples = []
    for row in rows:
        row = dict(row)
        if not {"component_id", "attitude_frame", "camera_mount", "source_kind"} <= row.keys():
            raise CaptureError(
                "Replay must explicitly record component, frame, mount and original source"
            )
        row["recorded_source_kind"] = row.get("source_kind")
        row.update(source_kind="REPLAY", replay_sha256=trusted_sha256, source_reference=path.name)
        samples.append(PoseSample(**row))
    return samples


class NadirCamProvider:
    """Per-vehicle photographs through a hash-pinned external script, without shell.

    All state is in the caller-selected output directory. The cache never
    supplies an old photograph after a rejected or unavailable new request.
    """

    def __init__(
        self,
        script: Path,
        interpreter: Path,
        output: Path,
        bindings: dict[str, CameraBinding],
        source: MapSource,
        optics: Optics = Optics(),
        *,
        timeout_s: float = 45,
        max_pose_age_s: float = 30,
        cache_ttl_s: float = 3600,
        script_sha256: str = UPSTREAM_SCRIPT_SHA256,
        clock=None,
        process_runner=None,
    ):
        source.validate()
        optics.validate()
        if (
            not 0 < timeout_s <= 120
            or not 0 < max_pose_age_s <= 120
            or not 0 <= cache_ttl_s <= 86400
        ):
            raise CaptureError("Invalid capture, freshness or cache limits")
        if (
            not bindings
            or any(
                not isinstance(b, CameraBinding)
                or type(b.system_id) is not int
                or not 1 <= b.system_id <= 255
                or type(b.component_id) is not int
                or not 1 <= b.component_id <= 255
                or not isinstance(b.connection_id, str)
                or not b.connection_id
                for b in bindings.values()
            )
            or len({b.system_id for b in bindings.values()}) != len(bindings)
            or len({b.connection_id for b in bindings.values()}) != len(bindings)
        ):
            raise CaptureError(
                "Each configured camera needs an independent SYSID and connection identity"
            )
        # Resolving a venv's Python symlink would silently run the system
        # interpreter without the isolated renderer dependencies.
        self.script, self.interpreter, self.output = (
            Path(script).resolve(),
            Path(interpreter).absolute(),
            Path(output).resolve(),
        )
        self.bindings, self.source, self.optics = dict(bindings), source, optics
        self.timeout_s, self.max_pose_age_s, self.cache_ttl_s = (
            timeout_s,
            max_pose_age_s,
            cache_ttl_s,
        )
        self.script_sha256 = script_sha256
        self.clock = clock or (lambda: datetime.now(UTC))
        self._run = process_runner or subprocess.run
        self._lock = threading.Lock()

    def capture(self, sample: PoseSample) -> CaptureResult:
        capture_id = uuid4().hex
        queued_at = time.monotonic()
        try:
            validate_pose(sample, self.bindings, self.clock(), self.max_pose_age_s)
            geometry = footprint(sample, self.optics)
        except (CaptureError, ValueError, TypeError, OverflowError) as exc:
            return CaptureResult("REJECTED", capture_id, sample.vehicle_id, None, None, str(exc))
        # A changed script is rejected even if a previous image is cached.
        try:
            if sha256(self.script.read_bytes()) != self.script_sha256:
                raise CaptureError("External engine hash mismatch")
        except (OSError, CaptureError) as exc:
            return CaptureResult("REJECTED", capture_id, sample.vehicle_id, None, None, str(exc))
        if not self._lock.acquire(timeout=self.timeout_s):
            return CaptureResult(
                "TIMEOUT", capture_id, sample.vehicle_id, None, None, "Capture worker remained busy"
            )
        try:
            try:
                validate_pose(sample, self.bindings, self.clock(), self.max_pose_age_s)
            except (CaptureError, ValueError, TypeError) as exc:
                return CaptureResult(
                    "REJECTED", capture_id, sample.vehicle_id, None, None, str(exc)
                )
            budget = self.timeout_s - (time.monotonic() - queued_at)
            if budget <= 0:
                return CaptureResult(
                    "TIMEOUT",
                    capture_id,
                    sample.vehicle_id,
                    None,
                    None,
                    "Capture deadline expired in queue",
                )
            try:
                return self._capture(sample, capture_id, geometry, budget)
            except OSError:
                return CaptureResult(
                    "UNAVAILABLE",
                    capture_id,
                    sample.vehicle_id,
                    None,
                    None,
                    "Capture storage is unavailable",
                )
        finally:
            self._lock.release()

    def _capture(
        self, sample: PoseSample, capture_id: str, geometry: dict, budget_s: float
    ) -> CaptureResult:
        from PIL import Image

        started = time.monotonic()
        requested = self.clock()
        sample_data = asdict(sample)
        identity = dict(
            sample=sample_data,
            optics=asdict(self.optics),
            source=asdict(self.source),
            script_sha256=self.script_sha256,
            geometry_version=1,
        )
        key = sha256(json.dumps(identity, sort_keys=True, allow_nan=False).encode())
        target = self.output / sample.vehicle_id / capture_id
        target.mkdir(parents=True, exist_ok=False)
        cache = self.output / "cache" / key
        cache.mkdir(parents=True, exist_ok=True)
        image_path, metadata_path = target / "image.png", target / "metadata.json"
        cache_png, cache_info = cache / "image.png", cache / "receipt.json"
        metadata: dict[str, Any] = dict(
            schema="safeflight.virtual-photograph/1",
            capture_id=capture_id,
            sample=sample_data,
            optics={**asdict(self.optics), "calibrated": False},
            source=asdict(self.source),
            geometry=geometry,
            requested_at_utc=requested.isoformat(),
            backend=dict(
                script_sha256=self.script_sha256,
                upstream_commit=UPSTREAM_COMMIT
                if self.script_sha256 == UPSTREAM_SCRIPT_SHA256
                else None,
            ),
            physical_camera=False,
            photogrammetric_validated=False,
            cache_hit=False,
            warnings=[
                "Virtual view derived from map imagery, not a physical camera photograph",
                "Flat ground, fixed nadir mount, no DEM/occlusion/lens calibration",
                "Map acquisition epoch unknown"
                if not self.source.acquisition_epoch
                else "Map epoch supplied by configuration",
            ],
        )
        try:
            cached = False
            cached_data: bytes | None = None
            receipt: dict[str, str] | None = None
            if cache_png.is_file() and cache_info.is_file():
                try:
                    raw_receipt = json.loads(cache_info.read_text(encoding="utf-8"))
                    if not isinstance(raw_receipt, dict):
                        raise ValueError("Invalid cache receipt")
                    rendered_at = raw_receipt.get("rendered_at_utc")
                    image_sha256 = raw_receipt.get("image_sha256")
                    if not isinstance(rendered_at, str) or not isinstance(image_sha256, str):
                        raise ValueError("Invalid cache receipt")
                    receipt = {
                        "rendered_at_utc": rendered_at,
                        "image_sha256": image_sha256,
                    }
                    age = (requested - utc(receipt["rendered_at_utc"])).total_seconds()
                    cached_data = cache_png.read_bytes()
                    cached = (
                        0 <= age <= self.cache_ttl_s
                        and self.cache_ttl_s > 0
                        and sha256(cached_data) == receipt["image_sha256"]
                    )
                except ValueError, OSError, KeyError:
                    cached = False
            if cached and cached_data is not None and receipt is not None:
                image_path.write_bytes(cached_data)
                metadata.update(cache_hit=True, rendered_at_utc=receipt["rendered_at_utc"])
            else:
                # The physical AGL remains untouched in the sample. The external
                # XY plane uses Mercator units, so its vertical parameter needs
                # the same explicit LOCAL scale. Both values are recorded.
                args = [
                    str(self.interpreter),
                    str(self.script),
                    "--wms-url",
                    self.source.url,
                    "--layer",
                    self.source.layer,
                    "--lat",
                    str(sample.latitude_deg),
                    "--lon",
                    str(sample.longitude_deg),
                    "--alt",
                    str(geometry["renderer_altitude_parameter_m"]),
                    "--roll",
                    str(math.degrees(sample.roll_rad)),
                    "--pitch",
                    str(math.degrees(sample.pitch_rad)),
                    "--yaw",
                    str(math.degrees(sample.yaw_rad) % 360),
                    "--hfov",
                    str(self.optics.hfov_deg),
                    "--width",
                    str(self.optics.width_px),
                    "--height",
                    str(self.optics.height_px),
                    "--out",
                    str(image_path),
                    "--timeout",
                    str(min(20, budget_s)),
                    "--margin",
                    "1.15",
                ]
                proc = self._run(
                    args,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=budget_s,
                    check=False,
                )
                if proc.returncode:
                    # No raw service response is copied into public metadata.
                    if re.search(r"\b(?:ReadTimeout|ConnectTimeout|TimeoutError)\b", proc.stderr):
                        raise CaptureTimeout("WMS request exceeded its network timeout")
                    raise CaptureError(f"External WMS renderer failed (exit {proc.returncode})")
                corners = re.findall(r"corner_([0-3]): x=([-+\d.eE]+), y=([-+\d.eE]+)", proc.stdout)
                if len(corners) != 4 or [int(c[0]) for c in corners] != list(range(4)):
                    raise CaptureError(
                        "External renderer did not report four ordered footprint corners"
                    )
                for (_, x, y), expected in zip(corners, geometry["epsg3857_xy"], strict=False):
                    if any(
                        not math.isfinite(float(a)) or abs(float(a) - b) > 0.002
                        for a, b in zip((x, y), expected, strict=False)
                    ):
                        raise CaptureError(
                            "External footprint disagrees with independent FRD/NED geometry"
                        )
                metadata["rendered_at_utc"] = self.clock().isoformat()
            if image_path.stat().st_size > 10 * 1024 * 1024:
                raise CaptureError("Rendered image exceeds 10 MiB")
            with Image.open(image_path) as image:
                if image.format != "PNG" or image.size != (
                    self.optics.width_px,
                    self.optics.height_px,
                ):
                    raise CaptureError("Renderer returned unexpected image format or dimensions")
                image.verify()
            digest = sha256(image_path.read_bytes())
            if not cached:
                shutil.copyfile(image_path, cache_png)
                cache_info.write_text(
                    json.dumps(
                        dict(image_sha256=digest, rendered_at_utc=metadata["rendered_at_utc"])
                    ),
                    encoding="utf-8",
                )
            metadata.update(state="OK", image_sha256=digest, image_file="image.png")
            result = CaptureResult(
                "OK", capture_id, sample.vehicle_id, str(image_path), str(metadata_path)
            )
        except (subprocess.TimeoutExpired, CaptureTimeout) as exc:
            metadata.update(
                state="TIMEOUT",
                reason=str(exc)
                if isinstance(exc, CaptureTimeout)
                else "External renderer exceeded its capture deadline",
            )
            result = CaptureResult(
                "TIMEOUT",
                capture_id,
                sample.vehicle_id,
                None,
                str(metadata_path),
                str(metadata["reason"]),
            )
        except (OSError, ValueError, CaptureError) as exc:
            metadata.update(state="UNAVAILABLE", reason=str(exc))
            result = CaptureResult(
                "UNAVAILABLE", capture_id, sample.vehicle_id, None, str(metadata_path), str(exc)
            )
        metadata["elapsed_s"] = time.monotonic() - started
        metadata_path.write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        return result
