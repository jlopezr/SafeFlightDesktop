"""HMAC-SHA256 receipts (safeflight.sitl-receipt v1) for SITL results.

Keys used here are either the PUBLIC test vector key (0x00..0x1f), which the
application refuses as a configured key, or random keys created per test. All
results are SYNTHETIC fixtures or copies of them; none comes from Gazebo/SITL.
"""

import json
import os
import shutil
from pathlib import Path

import pytest

from safeflight.mission import mission_plan as mp
from safeflight.mission import sitl_result as sr
from safeflight.safety import sitl_trust as st

FIXTURES = Path(__file__).parent / "fixtures"
COPTER_PLAN = FIXTURES / "missions" / "arducopter_agent_export.plan"
VECTOR = Path(__file__).parents[2] / "shared" / "examples" / "sitl-receipt.test-vector.json"


@pytest.fixture
def copter():
    return mp.load_plan(COPTER_PLAN)


@pytest.fixture
def key():
    return os.urandom(32)


@pytest.fixture
def run(tmp_path, key):
    """Real-looking (synthetic: false) copy of the passing fixture, receipted with ``key``.
    Returns (dir, sign) where sign(doc=None, key=key) rewrites result.json and its receipt."""
    d = tmp_path / "run"
    shutil.copytree(FIXTURES / "sitl" / "arducopter_pass", d)
    doc = json.loads((d / "result.json").read_text(encoding="utf-8"))
    doc["synthetic"] = False
    doc["run_id"] = "run-0001"

    def sign(document=None, with_key=None):
        document = document or doc
        data = json.dumps(document, indent=2).encode()
        (d / "result.json").write_bytes(data)
        receipt = st.make_receipt(with_key or key, document["run_id"], data)
        (d / st.RECEIPT_FILE).write_text(json.dumps(receipt), encoding="utf-8")
        return d / "result.json"

    sign()
    return d, sign, doc


def check(path, plan, key):
    return sr.load_result(path, plan, st.make_verifier(key))


def receipt_of(d):
    return json.loads((d / st.RECEIPT_FILE).read_text(encoding="utf-8"))


def write_receipt(d, receipt):
    (d / st.RECEIPT_FILE).write_text(json.dumps(receipt), encoding="utf-8")


# 1. authentic result, correct key --------------------------------------------------------
def test_authentic_result_with_correct_key_validates(run, copter, key):
    d, _sign, _doc = run
    a = check(d / "result.json", copter, key)
    assert a.provenance_verified and "recibo HMAC válido" in a.provenance_note
    assert a.outcome == sr.VALIDATED
    assert sr.mission_status(copter, a) == mp.SIM_VALIDATED


def test_authentic_failing_result_rejects_the_mission(tmp_path, copter, key):
    d = tmp_path / "fail"
    shutil.copytree(FIXTURES / "sitl" / "arducopter_fail", d)
    doc = json.loads((d / "result.json").read_text(encoding="utf-8"))
    doc["synthetic"] = False
    data = json.dumps(doc).encode()
    (d / "result.json").write_bytes(data)
    write_receipt(d, st.make_receipt(key, doc["run_id"], data))
    a = check(d / "result.json", copter, key)
    assert a.outcome == sr.FAILED and sr.mission_status(copter, a) == mp.REJECTED


# 2. wrong key ---------------------------------------------------------------------------------
def test_wrong_key_is_not_verified(run, copter):
    d, _sign, _doc = run
    a = check(d / "result.json", copter, os.urandom(32))
    assert not a.provenance_verified and "otra clave" in a.provenance_note
    assert a.outcome == sr.UNTRUSTED_PASS and sr.mission_status(copter, a) == mp.PENDING


def test_forged_key_id_with_wrong_key_still_fails_hmac(run, copter, key):
    d, _sign, doc = run
    other = os.urandom(32)
    r = st.make_receipt(other, doc["run_id"], (d / "result.json").read_bytes())
    r["key_id"] = st.key_id(key)  # pretend it was made with the trusted key
    write_receipt(d, r)
    a = check(d / "result.json", copter, key)
    assert not a.provenance_verified and "HMAC no válido" in a.provenance_note


# 3. result.json modified after the receipt --------------------------------------------------------
@pytest.mark.parametrize(
    "edit",
    [
        lambda b: b.replace(b'"pass"', b'"fail"', 1),
        lambda b: b + b" ",  # one trailing byte
        lambda b: b.replace(b"\n", b"\r\n"),  # line endings
    ],
)
def test_modified_result_is_not_verified(run, copter, key, edit):
    d, _sign, _doc = run
    (d / "result.json").write_bytes(edit((d / "result.json").read_bytes()))
    a = check(d / "result.json", copter, key)
    assert not a.provenance_verified
    assert sr.mission_status(copter, a) != mp.SIM_VALIDATED


def test_resigning_requires_the_key(run, copter, key):
    """Editing the result and recomputing result_sha256 without the key does not help."""
    d, _sign, _doc = run
    data = (d / "result.json").read_bytes().replace(b"run-0001", b"run-0001", 1) + b"\n"
    (d / "result.json").write_bytes(data)
    r = receipt_of(d)
    r["result_sha256"] = __import__("hashlib").sha256(data).hexdigest()
    write_receipt(d, r)
    a = check(d / "result.json", copter, key)
    assert not a.provenance_verified and "HMAC no válido" in a.provenance_note


# 4. tampered receipt -----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "tamper,reason",
    [
        (lambda r: r.update(hmac_sha256="0" * 64), "HMAC no válido"),
        (lambda r: r.update(hmac_sha256=r["hmac_sha256"].upper()), "mal formado"),
        (lambda r: r.update(schema_version=2), "no soportado"),
        (lambda r: r.update(algorithm="HMAC-SHA1"), "no soportado"),
        (lambda r: r.update(extra="x"), "mal formado"),
        (lambda r: r.pop("key_id"), "mal formado"),
        (lambda r: r.update(result_sha256="f" * 64), "no coincide"),
        (lambda r: r.update(key_id="nothex"), "mal formado"),
    ],
)
def test_tampered_receipt_is_not_verified(run, copter, key, tamper, reason):
    d, _sign, _doc = run
    r = receipt_of(d)
    tamper(r)
    write_receipt(d, r)
    a = check(d / "result.json", copter, key)
    assert not a.provenance_verified and reason in a.provenance_note


@pytest.mark.parametrize("data", [b"", b"not json", b"[]", b"\xff\xfe"])
def test_unreadable_receipt_is_not_verified(run, copter, key, data):
    d, _sign, _doc = run
    (d / st.RECEIPT_FILE).write_bytes(data)
    assert not check(d / "result.json", copter, key).provenance_verified


# 5. different run_id -----------------------------------------------------------------------------------
def test_receipt_of_another_run_is_not_verified(run, copter, key):
    d, sign, doc = run
    receipt_run_0001 = receipt_of(d)
    doc["run_id"] = "run-0002"
    sign()  # new result and receipt for run-0002
    write_receipt(d, receipt_run_0001)  # ... but the receipt of run-0001 next to it
    a = check(d / "result.json", copter, key)
    assert not a.provenance_verified and "otra ejecución" in a.provenance_note


def test_run_id_with_newline_cannot_be_receipted():
    with pytest.raises(ValueError):
        st.make_receipt(os.urandom(32), "run\nx", b"{}")


# 6. modified evidence --------------------------------------------------------------------------------------
def test_modified_evidence_rejects_even_with_valid_receipt(run, copter, key):
    d, _sign, _doc = run
    with open(d / "evidence" / "executor.log", "ab") as f:
        f.write(b"edited\n")
    a = check(d / "result.json", copter, key)
    assert a.outcome == sr.RESULT_REJECTED and not a.provenance_verified
    assert sr.mission_status(copter, a) == mp.PENDING


# 7. synthetic result with a valid HMAC --------------------------------------------------------------------------
def test_synthetic_result_with_valid_receipt_never_validates(copter):
    """The shipped synthetic fixture carries a receipt made with the public test key."""
    d = FIXTURES / "sitl" / "arducopter_pass"
    ok, _ = st.verify_receipt(
        st.TEST_VECTOR_KEY,
        (d / st.RECEIPT_FILE).read_bytes(),
        "synthetic-arducopter_pass",
        (d / "result.json").read_bytes(),
    )
    assert ok  # the receipt itself is authentic...
    a = check(d / "result.json", copter, st.TEST_VECTOR_KEY)
    assert a.outcome == sr.SYNTHETIC_PASS  # ...but synthetic never validates
    assert sr.mission_status(copter, a) == mp.PENDING


# 8. no key / no receipt -------------------------------------------------------------------------------------------
def test_without_key_the_result_stays_unverified(run, copter):
    d, _sign, _doc = run
    a = check(d / "result.json", copter, None)
    assert not a.provenance_verified and "sin clave" in a.provenance_note
    assert a.outcome == sr.UNTRUSTED_PASS and sr.mission_status(copter, a) == mp.PENDING


def test_without_receipt_the_result_stays_unverified(run, copter, key):
    d, _sign, _doc = run
    (d / st.RECEIPT_FILE).unlink()
    a = check(d / "result.json", copter, key)
    assert not a.provenance_verified and "sin recibo" in a.provenance_note
    assert sr.mission_status(copter, a) == mp.PENDING


def test_web_mode_cannot_verify(run, copter, key):
    d, _sign, _doc = run
    a = sr.assess(
        (d / "result.json").read_bytes(), copter, None, "result.json", st.make_verifier(key)
    )
    assert not a.provenance_verified


# -- key file -----------------------------------------------------------------------------------------------------------
def test_key_file_is_read_from_env_or_config_dir(tmp_path, monkeypatch, key):
    path = tmp_path / "k.key"
    path.write_text(key.hex().upper() + "\r\n", encoding="ascii")
    monkeypatch.setenv(st.KEY_FILE_ENV, str(path))
    loaded, note = st.load_key()
    assert loaded == key and note == f"clave SITL {st.key_id(key)}"
    monkeypatch.delenv(st.KEY_FILE_ENV)
    monkeypatch.setenv("SAFEFLIGHT_CONFIG_DIR", str(tmp_path))
    assert st.default_key_path() == tmp_path / st.KEY_FILE


@pytest.mark.parametrize("content", ["", "abc", "zz" * 32, "00" * 31, "00" * 33, "00" * 32 + " 00"])
def test_malformed_key_files_are_refused(tmp_path, content):
    path = tmp_path / "k.key"
    path.write_text(content, encoding="ascii")
    key, note = st.load_key(path)
    assert key is None and "no válida" in note


def test_missing_key_file(tmp_path):
    key, note = st.load_key(tmp_path / "absent.key")
    assert key is None and "sin clave" in note


def test_public_test_vector_key_cannot_be_configured(tmp_path):
    path = tmp_path / "k.key"
    path.write_text(st.TEST_VECTOR_KEY.hex(), encoding="ascii")
    key, note = st.load_key(path)
    assert key is None and "vector de prueba" in note


def test_key_material_never_appears_in_notes(run, copter, key, tmp_path):
    d, _sign, _doc = run
    notes = [
        check(d / "result.json", copter, k).provenance_note for k in (key, os.urandom(32), None)
    ]
    path = tmp_path / "k.key"
    path.write_text(key.hex(), encoding="ascii")
    notes.append(st.load_key(path)[1])
    path.write_text(key.hex() + "zz", encoding="ascii")
    notes.append(st.load_key(path)[1])
    for note in notes:
        assert key.hex() not in note.lower() and key.hex()[:16] not in note.lower()


def test_no_key_files_are_tracked():
    root = Path(__file__).parents[2]
    assert not list(root.glob("**/sitl-trust.key"))
    gitignore = (root / ".gitignore").read_text(encoding="utf-8")
    assert "*.key" in gitignore.splitlines()


# -- shared test vector ------------------------------------------------------------------------------------------------
def test_published_vector_is_reproduced():
    v = json.loads(VECTOR.read_text(encoding="utf-8"))
    k = bytes.fromhex(v["key_hex"])
    assert k == st.TEST_VECTOR_KEY
    result = bytes.fromhex(v["result_bytes_hex"])
    assert __import__("hashlib").sha256(result).hexdigest() == v["result_sha256"]
    assert st.message(v["run_id"], v["result_sha256"]).hex() == v["message_hex"]
    assert st.message(v["run_id"], v["result_sha256"]) == (
        b"safeflight.sitl-receipt/1\n"
        + v["run_id"].encode()
        + b"\n"
        + v["result_sha256"].encode()
        + b"\n"
    )
    assert st.sign(k, v["run_id"], v["result_sha256"]) == v["hmac_sha256"]
    assert st.key_id(k) == v["key_id"]
    assert st.make_receipt(k, v["run_id"], result) == v["receipt"]
    ok, _ = st.verify_receipt(k, json.dumps(v["receipt"]).encode(), v["run_id"], result)
    assert ok


def test_trust_module_has_no_link_dependencies():
    source = Path(st.__file__).read_text(encoding="utf-8")
    for forbidden in ("dronekit", "pymavlink", "DroneManager", "CommandGuard"):
        assert f"import {forbidden}" not in source and f"models.{forbidden}" not in source
