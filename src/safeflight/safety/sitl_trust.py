"""HMAC-SHA256 receipts that authenticate SITL results (``safeflight.sitl-receipt`` v1).

The trusted SITL executor writes ``result.receipt.json`` next to ``result.json``
with an HMAC computed with a 32-byte key shared with this installation. A valid
receipt proves that someone holding the key vouched for those exact
``result.json`` bytes. It does NOT prove that Gazebo ran the mission, and anyone
with the key can produce receipts. Contract: ``shared/protocols/sitl-result-contract.md``.

Authenticated bytes (UTF-8, ``\\n`` = 0x0A, no BOM, no trailing spaces)::

    safeflight.sitl-receipt/1\\n<run_id>\\n<sha256 hex of result.json bytes>\\n

The key is never logged, stored by this module or embedded in the application:
it is read from ``SAFEFLIGHT_SITL_KEY_FILE`` or ``<config dir>/sitl-trust.key``.

Pure logic (no Flet), so it can be unit-tested.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from pathlib import Path

from safeflight.config.app_paths import user_config_dir
from safeflight.i18n import t

RECEIPT_SCHEMA = "safeflight.sitl-receipt"
RECEIPT_VERSION = 1
ALGORITHM = "HMAC-SHA256"
RECEIPT_FILE = "result.receipt.json"
KEY_FILE = "sitl-trust.key"
KEY_FILE_ENV = "SAFEFLIGHT_SITL_KEY_FILE"
KEY_BYTES = 32

RECEIPT_FIELDS = {
    "schema",
    "schema_version",
    "algorithm",
    "key_id",
    "run_id",
    "result_sha256",
    "hmac_sha256",
}
RUN_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX16 = re.compile(r"^[0-9a-f]{16}$")

# Public key of the documented test vector (bytes 0x00..0x1f). It is published,
# so it authenticates nothing: refused as a configured key.
TEST_VECTOR_KEY = bytes(range(32))


class KeyFileError(ValueError):
    """Key file problem. Messages never contain key material."""


# -- primitives -------------------------------------------------------------------
def message(run_id: str, result_sha256: str) -> bytes:
    """Exact bytes covered by the HMAC."""
    return f"{RECEIPT_SCHEMA}/{RECEIPT_VERSION}\n{run_id}\n{result_sha256}\n".encode()


def key_id(key: bytes) -> str:
    """Public fingerprint used to tell keys apart (not secret, not the key)."""
    return hashlib.sha256(f"{RECEIPT_SCHEMA}/key-id\n".encode("ascii") + key).hexdigest()[:16]


def sign(key: bytes, run_id: str, result_sha256: str) -> str:
    return hmac.new(key, message(run_id, result_sha256), hashlib.sha256).hexdigest()


def make_receipt(key: bytes, run_id: str, result_bytes: bytes) -> dict:
    """Reference implementation of what the executor must write (also used by tests)."""
    if not RUN_ID.match(run_id):
        raise ValueError("run_id must match [A-Za-z0-9._:-]{1,128}")
    digest = hashlib.sha256(result_bytes).hexdigest()
    return {
        "schema": RECEIPT_SCHEMA,
        "schema_version": RECEIPT_VERSION,
        "algorithm": ALGORITHM,
        "key_id": key_id(key),
        "run_id": run_id,
        "result_sha256": digest,
        "hmac_sha256": sign(key, run_id, digest),
    }


# -- key ---------------------------------------------------------------------------
def default_key_path() -> Path:
    override = os.environ.get(KEY_FILE_ENV)
    return Path(override).expanduser() if override else user_config_dir() / KEY_FILE


def parse_key(text: str) -> bytes:
    """64 hex characters (any case), surrounding whitespace allowed."""
    value = text.strip()
    if not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise KeyFileError(
            t(
                "la clave debe tener exactamente {value} caracteres hexadecimales",
                value=KEY_BYTES * 2,
            )
        )
    key = bytes.fromhex(value)
    if key == TEST_VECTOR_KEY:
        raise KeyFileError(t("es la clave pública del vector de prueba; genera una clave propia"))
    return key


def load_key(path: os.PathLike | None = None) -> tuple[bytes | None, str]:
    """(key, note). Without a usable key returns (None, reason): results stay unverified."""
    path = Path(path) if path else default_key_path()
    if not path.is_file():
        return None, t("sin clave SITL configurada ({path})", path=path)
    try:
        key = parse_key(path.read_text(encoding="ascii"))
    except (OSError, UnicodeDecodeError) as exc:
        return None, t("clave SITL ilegible ({name__})", name__=type(exc).__name__)
    except KeyFileError as exc:
        return None, t("clave SITL no válida: {exc}", exc=exc)
    return key, t("clave SITL {key_id}", key_id=key_id(key))


# -- verification --------------------------------------------------------------------
def verify_receipt(
    key: bytes, receipt_bytes: bytes, run_id: str, result_bytes: bytes
) -> tuple[bool, str]:
    try:
        r = json.loads(receipt_bytes.decode("utf-8"))
    except UnicodeDecodeError, ValueError:
        return False, t("recibo ilegible")
    if not isinstance(r, dict) or set(r) != RECEIPT_FIELDS:
        return False, t("recibo mal formado (campos distintos de los del formato v1)")
    if (
        r["schema"] != RECEIPT_SCHEMA
        or r["schema_version"] != RECEIPT_VERSION
        or r["algorithm"] != ALGORITHM
    ):
        return False, t("formato o algoritmo de recibo no soportado")
    if not (
        isinstance(r["run_id"], str)
        and RUN_ID.match(r["run_id"])
        and all(
            isinstance(r[k], str) and _HEX64.match(r[k]) for k in ("result_sha256", "hmac_sha256")
        )
        and isinstance(r["key_id"], str)
        and _HEX16.match(r["key_id"])
    ):
        return False, t("recibo mal formado")
    if r["run_id"] != run_id:
        return False, t("el recibo es de otra ejecución (run_id distinto)")
    if r["result_sha256"] != hashlib.sha256(result_bytes).hexdigest():
        return False, t("result.json no coincide con el recibo (modificado tras emitirlo)")
    if r["key_id"] != key_id(key):
        return False, t("recibo emitido con otra clave")
    if not hmac.compare_digest(sign(key, run_id, r["result_sha256"]), r["hmac_sha256"]):
        return False, t("HMAC no válido")
    return True, t("recibo HMAC válido (clave {key_id})", key_id=r["key_id"])


def make_verifier(key: bytes | None):
    """ProvenanceVerifier for safeflight.mission.sitl_result.assess; None key -> never verifies."""

    def verify(assessment, result_bytes: bytes, base_dir: Path | None) -> tuple[bool, str]:
        if key is None:
            return False, t("sin clave SITL configurada")
        if base_dir is None:
            return False, t("sin acceso al directorio del resultado")
        receipt = Path(base_dir) / RECEIPT_FILE
        if not receipt.is_file():
            return False, t("sin recibo {RECEIPT_FILE}", RECEIPT_FILE=RECEIPT_FILE)
        try:
            data = receipt.read_bytes()
        except OSError:
            return False, t("recibo ilegible")
        return verify_receipt(key, data, assessment.run_id, result_bytes)

    return verify
