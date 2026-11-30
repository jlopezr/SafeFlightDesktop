"""Integration contract checks: offline compatibility tool and documentation kept in sync with code.

Everything here is offline and synthetic: no simulator, no vehicle, no real key.
"""

import importlib.util
import json
import os
import re
import shutil
from pathlib import Path

import pytest

from safeflight.mission import mission_plan as mp
from safeflight.safety import sitl_trust as st

ROOT = Path(__file__).parents[2]
FIXTURES = Path(__file__).parent / "fixtures"
COPTER = FIXTURES / "missions" / "arducopter_agent_export.plan"
ROVER = FIXTURES / "missions" / "ardurover_waypoints.plan"

_spec = importlib.util.spec_from_file_location(
    "check_mission_compat", ROOT / "scripts" / "mission" / "check_mission_compat.py"
)
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)


def run(*args):
    return cli.main([str(a) for a in args])


@pytest.fixture
def no_key(monkeypatch, tmp_path):
    monkeypatch.setenv(st.KEY_FILE_ENV, str(tmp_path / "absent.key"))


# -- plans -------------------------------------------------------------------------------
def test_rover_plan_is_accepted_as_rover(capsys):
    assert run(ROVER, "--expect-vehicle", "ArduRover") == 0
    assert mp.load_plan(ROVER).sha256 in capsys.readouterr().out


def test_copter_plan_is_not_accepted_as_rover():
    assert run(COPTER, "--expect-vehicle", "ArduRover") == 1
    assert run(COPTER, "--expect-vehicle", "ArduCopter") == 0


@pytest.mark.parametrize(
    "field,value", [("firmwareType", 12), ("vehicleType", 1), ("vehicleType", 20)]
)
def test_incompatible_firmware_or_vehicle_fails(tmp_path, capsys, field, value):
    doc = json.loads(ROVER.read_bytes())
    doc["mission"][field] = value
    path = tmp_path / "bad.plan"
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert run(path) == 1
    assert "unsupported" in capsys.readouterr().out


def test_missing_file_is_reported_without_traceback(tmp_path, capsys):
    assert run(tmp_path / "absent.plan") == 1
    assert "no se puede leer" in capsys.readouterr().out


# -- results -----------------------------------------------------------------------------
def test_synthetic_result_does_not_validate(no_key, capsys):
    assert run(COPTER, "--result", FIXTURES / "sitl" / "arducopter_pass" / "result.json") == 2
    assert "[SYNTHETIC_PASS]" in capsys.readouterr().out


def authentic_rover_run(tmp_path, key):
    """Non-synthetic copy of the rover fixture with a receipt (offline test, no simulator)."""
    d = tmp_path / "run"
    shutil.copytree(FIXTURES / "sitl" / "ardurover_pass", d)
    doc = json.loads((d / "result.json").read_text(encoding="utf-8"))
    doc.update(synthetic=False, run_id="offline-test")
    data = json.dumps(doc).encode()
    (d / "result.json").write_bytes(data)
    (d / st.RECEIPT_FILE).write_text(
        json.dumps(st.make_receipt(key, "offline-test", data)), encoding="utf-8"
    )
    key_file = tmp_path / "k.key"
    key_file.write_text(key.hex(), encoding="ascii")
    return d, key_file


def test_authentic_result_validates_and_key_is_not_printed(tmp_path, capsys):
    key = os.urandom(32)
    d, key_file = authentic_rover_run(tmp_path, key)
    assert run(ROVER, "--result", d / "result.json", "--key-file", key_file) == 0
    out = capsys.readouterr().out
    assert "[VALIDATED]" in out and key.hex() not in out


@pytest.mark.parametrize(
    "tamper,code",
    [
        (lambda d: (d / "result.json").write_bytes((d / "result.json").read_bytes() + b" "), 2),
        (lambda d: (d / "evidence" / "executor.log").write_bytes(b"edited"), 1),
        (lambda d: (d / st.RECEIPT_FILE).unlink(), 2),
    ],
)
def test_tampered_result_does_not_validate(tmp_path, tamper, code):
    d, key_file = authentic_rover_run(tmp_path, os.urandom(32))
    tamper(d)
    assert run(ROVER, "--result", d / "result.json", "--key-file", key_file) == code


def test_result_against_another_plan_is_rejected(tmp_path):
    d, key_file = authentic_rover_run(tmp_path, os.urandom(32))
    assert run(COPTER, "--result", d / "result.json", "--key-file", key_file) == 1


# -- HMAC vector --------------------------------------------------------------------------
def test_vector_reproduces(capsys):
    assert run("--vector") == 0
    assert (
        json.loads((ROOT / "shared/examples/sitl-receipt.test-vector.json").read_text())[
            "hmac_sha256"
        ]
        in capsys.readouterr().out
    )


def test_contract_reference_function_reproduces_the_vector(tmp_path):
    """The write_receipt() block copied from the producer contract must match the vector."""
    doc = (ROOT / "shared/protocols/sitl-result-contract.md").read_text(encoding="utf-8")
    block = re.search(r"Referencia en Python.*?```python\n(.*?)```", doc, re.S).group(1)
    ns = {}
    exec(block, ns)
    v = json.loads(
        (ROOT / "shared/examples/sitl-receipt.test-vector.json").read_text(encoding="utf-8")
    )
    (tmp_path / "result.json").write_bytes(bytes.fromhex(v["result_bytes_hex"]))
    ns["write_receipt"](tmp_path, v["run_id"], bytes.fromhex(v["key_hex"]))
    assert (
        json.loads((tmp_path / "result.receipt.json").read_text(encoding="utf-8")) == v["receipt"]
    )


# -- documentation in sync with the importer -----------------------------------------------
def test_documented_command_table_matches_the_importer():
    doc = (ROOT / "docs/integration/qgc-plan-compatibility.md").read_text(encoding="utf-8")
    rows = re.findall(
        r"^\| (\d+) \| `(\w+)` \| (sí|no) \| (sí|no) \| (obligatoria|opcional|—) \|$", doc, re.M
    )
    documented = {int(c): (n, cop == "sí", rov == "sí", pos) for c, n, cop, rov, pos in rows}
    expected = {
        code: (
            name,
            code in mp.COPTER_COMMANDS,
            code in mp.ROVER_COMMANDS,
            "obligatoria"
            if code in mp.POSITION_REQUIRED
            else "opcional"
            if code in mp.POSITION_OPTIONAL
            else "—",
        )
        for code, name in mp.COMMAND_NAMES.items()
    }
    assert documented == expected


def test_documented_vehicle_types_match_the_importer():
    doc = (ROOT / "docs/integration/qgc-plan-compatibility.md").read_text(encoding="utf-8")
    copter = re.search(r"`([\d, ]+)` → \*\*ArduCopter\*\*", doc).group(1)
    rover = re.search(r"`([\d, ]+)` → \*\*ArduRover\*\*", doc).group(1)
    assert {int(x) for x in copter.split(",")} == mp.COPTER_TYPES
    assert {int(x) for x in rover.split(",")} == mp.ROVER_TYPES
