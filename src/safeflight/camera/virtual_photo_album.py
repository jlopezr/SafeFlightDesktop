"""Read finite virtual-photo receipts for display; no local session or control API.

Hashes check integrity and association inside the selected album. They do not
authenticate its author, a flight or a physical camera. Imported photographs are
always offline/historical, even when their timestamps happen to be recent.
"""

import io
import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from safeflight.camera.virtual_camera import (
    CameraBinding,
    MapSource,
    Optics,
    PoseSample,
    footprint,
    sha256,
    utc,
    validate_pose,
)
from safeflight.i18n import t


@dataclass(frozen=True)
class VirtualPhoto:
    vehicle_id: str
    system_id: int
    capture_id: str
    state: str
    label: str
    image_bytes: bytes | None
    image_sha256: str | None
    attribution: str


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(t("Propiedad JSON duplicada: ") + key)
        result[key] = value
    return result


def _bytes(path, limit):
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError(t("Archivo de captura demasiado grande"))
    return data


def _decode(data):
    return json.loads(
        data,
        object_pairs_hook=_unique,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError(t("JSON no finito"))),
    )


def _json(path):
    return _decode(_bytes(path, 2 * 1024 * 1024))


def _child(root, value):
    if not isinstance(value, str) or "\\" in value:
        raise ValueError(t("Ruta de captura inválida"))
    relative = PurePosixPath(value)
    if (
        relative.is_absolute()
        or not relative.parts
        or any(p in ("..", ".") for p in relative.parts)
    ):
        raise ValueError(t("Ruta de captura fuera del álbum"))
    target = (root / value).resolve()
    if not target.is_relative_to(root):
        raise ValueError(t("Ruta de captura fuera del álbum"))
    return target


def geometry_matches(actual, expected):
    """Compare identical geometry with a bounded libm rounding allowance.

    At Mercator coordinates this is tens of nanometres, not a positional or
    safety tolerance. Keys, dimensions, labels and finite numeric types remain
    strict. Archived sidecars and their hashes are never rewritten.
    """
    if type(expected) in (int, float):
        return (
            type(actual) in (int, float)
            and math.isfinite(actual)
            and math.isfinite(expected)
            and abs(actual - expected) <= max(1e-12, 32 * max(math.ulp(actual), math.ulp(expected)))
        )
    if isinstance(expected, dict):
        return (
            isinstance(actual, dict)
            and actual.keys() == expected.keys()
            and all(geometry_matches(actual[k], v) for k, v in expected.items())
        )
    if isinstance(expected, (list, tuple)):
        return (
            isinstance(actual, (list, tuple))
            and len(actual) == len(expected)
            and all(geometry_matches(a, b) for a, b in zip(actual, expected, strict=False))
        )
    return type(actual) is type(expected) and actual == expected


def read_photo_report(
    path: Path, expected_sysids: dict[str, int], now=None
) -> dict[str, VirtualPhoto]:
    from PIL import Image

    path = Path(path).resolve()
    root = path.parent
    report = _json(path)
    if (
        not isinstance(report, dict)
        or report.get("schema") != "safeflight.virtual-photo-demo/1"
        or report.get("physical_camera") is not False
        or report.get("flight_commands") is not False
        or type(report.get("completed")) is not bool
    ):
        raise ValueError(t("Contrato de fotografías virtuales no válido"))
    MapSource(**report["source"]).validate()
    sample_bytes = _bytes(_child(root, "input-samples.json"), 2 * 1024 * 1024)
    if sha256(sample_bytes) != report.get("samples_sha256"):
        raise ValueError(t("Hash de muestras del álbum no coincide"))
    samples = _decode(sample_bytes)
    rows = report.get("results")
    if (
        not isinstance(rows, list)
        or not 1 <= len(rows) <= 64
        or not isinstance(samples, list)
        or len(rows) != len(samples)
    ):
        raise ValueError(t("Lista de fotografías/muestras inválida"))
    prepared, capture_ids, systems = {}, set(), set()
    now = now or datetime.now(UTC)
    for row, raw_sample in zip(rows, samples, strict=False):
        sample = PoseSample(**raw_sample)
        key, system, capture = row["vehicle_id"], sample.system_id, row["capture_id"]
        if (
            key in prepared
            or system in systems
            or capture in capture_ids
            or key != sample.vehicle_id
            or key not in expected_sysids
            or expected_sysids[key] != system
            or not isinstance(capture, str)
            or not re.fullmatch(r"[0-9a-f]{32}", capture)
        ):
            raise ValueError(t("Identidad/SYSID de fotografía desconocida o duplicada"))
        # Structure is checked at the observation time; an archived sample is
        # not rejected just for being old, and is never promoted to live data.
        validate_pose(
            sample,
            {key: CameraBinding(system, sample.connection_id, sample.component_id)},
            utc(sample.timestamp_utc),
            30,
        )
        if (utc(sample.timestamp_utc) - now).total_seconds() > 30:
            raise ValueError(t("Fotografía con timestamp futuro"))
        systems.add(system)
        capture_ids.add(capture)
        state = row["state"]
        if state not in ("OK", "REJECTED", "TIMEOUT", "UNAVAILABLE"):
            raise ValueError(t("Estado de fotografía desconocido"))
        title = f"{key} · SYSID {system} · {state}"
        label = title + t(
            "\nHISTÓRICA · OFFLINE · pose {source_kind}", source_kind=sample.source_kind
        )
        if sample.recorded_source_kind:
            label += t(" · origen ") + sample.recorded_source_kind
        label += f"\n{sample.timestamp_utc}\nAGL {sample.altitude_m:g} m · {sample.agl_source}"
        image_bytes, digest = None, None
        if state == "OK":
            meta = _json(_child(root, row["metadata_path"]))
            if (
                meta.get("schema") != "safeflight.virtual-photograph/1"
                or meta.get("state") != "OK"
                or meta.get("capture_id") != capture
                or meta.get("sample") != raw_sample
                or meta.get("physical_camera") is not False
                or meta.get("photogrammetric_validated") is not False
                or meta.get("source") != report["source"]
            ):
                raise ValueError(t("El sidecar no corresponde a la captura y a sus muestras"))
            optics = Optics(**{k: meta["optics"][k] for k in ("width_px", "height_px", "hfov_deg")})
            optics.validate()
            if not geometry_matches(meta.get("geometry"), footprint(sample, optics)):
                raise ValueError(t("Huella del sidecar incoherente con su pose"))
            image_bytes = _bytes(_child(root, row["image_path"]), 10 * 1024 * 1024)
            digest = sha256(image_bytes)
            if digest != meta.get("image_sha256"):
                raise ValueError(t("SHA-256 de fotografía no coincide"))
            with Image.open(io.BytesIO(image_bytes)) as image:
                if image.format != "PNG" or image.size != (optics.width_px, optics.height_px):
                    raise ValueError(t("Formato o dimensiones de fotografía no coinciden"))
                image.verify()
            label += t(
                "\nCapture ID {capture}\nIntegridad SHA-256 comprobada · sin autenticación del emisor",
                capture=capture,
            )
            label += "\n" + report["source"]["attribution"]
        else:
            if row.get("image_path") is not None:
                raise ValueError(t("Una captura fallida no puede suministrar una imagen"))
            label += t("\nImagen no disponible · ") + str(row.get("reason", ""))[:300]
        prepared[key] = VirtualPhoto(
            key, system, capture, state, label, image_bytes, digest, report["source"]["attribution"]
        )
    if report["completed"] != all(p.state == "OK" for p in prepared.values()):
        raise ValueError(t("El resultado del álbum contradice sus capturas"))
    return prepared
