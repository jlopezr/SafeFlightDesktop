"""Real WSL publisher -> periodic current.json reader in native Windows Flet.

Uses an explicit isolated exchange directory, never a TFG worktree as output.
Only the pinned publisher is run; no executors, live MAVLink or simulators.
"""

import argparse
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PIN = ROOT / "tests/contract_fixtures/safeflight_mission_v1/exchange/SOURCE.json"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tfg-root", type=Path, required=True)
    parser.add_argument("--windows-python", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--exchange", type=Path, required=True)
    parser.add_argument("--executable", type=Path)
    args = parser.parse_args()
    tfg = args.tfg_root.resolve()
    out = args.output.resolve()
    exchange = args.exchange.resolve()
    if out.is_relative_to(tfg) or exchange.is_relative_to(tfg):
        parser.error("Outputs must be outside the read-only TFG repository")
    pin = json.loads(PIN.read_bytes())
    module = "multiagent/supervisor/safeflight_exchange.py"
    expected = next(p["sha256"] for p in pin["files"] if p["source_path"] == module)
    reviewed = {expected} | {p["sha256"] for p in pin.get("reviewed_publishers", [])}
    if hashlib.sha256((tfg / module).read_bytes()).hexdigest() not in reviewed:
        parser.error("Publisher changed; review source before running")
    out.mkdir(parents=True, exist_ok=False)
    exchange.mkdir(parents=True, exist_ok=False, mode=0o700)
    records = []
    snapshots = {}

    def win(p):
        return subprocess.check_output(["wslpath", "-w", str(p)], text=True).strip()

    def publish(stage, completed=False, refused=False):
        command = [
            str(tfg / ".venv/bin/python"),
            "-B",
            "-m",
            "multiagent.supervisor.safeflight_exchange",
            "publish",
            "--exchange-dir",
            str(exchange),
            "--mission",
            "evaluation/first_agent_sitl_review_20261128/proposal/real-sitl-mission",
        ]
        if completed:
            command += [
                "--run",
                "evaluation/first_agent_sitl_flight_20261128/runs/SUP-20261128T143626Z-cfd65e71bf__EXE-240672bc97e8",
                "--approvals",
                "evaluation/first_agent_sitl_flight_20261128/approvals",
            ]
        started = time.time()
        p = subprocess.run(
            command,
            cwd=tfg,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True,
            text=True,
            timeout=90,
        )
        record = dict(
            stage=stage,
            command=command,
            started_at=started,
            finished_at=time.time(),
            returncode=p.returncode,
            stdout=p.stdout,
            stderr=p.stderr,
        )
        records.append(record)
        (out / "producer-records.json").write_text(json.dumps(records, indent=2) + "\n")
        if refused:
            assert p.returncode == 3 and "OLDER_THAN_PUBLISHED" in p.stdout
            return
        assert p.returncode == 0, p.stderr + p.stdout
        raw = (exchange / "current.json").read_bytes()
        reference = (
            ROOT
            / "tests/contract_fixtures/safeflight_mission_v1/exchange"
            / ("completed" if completed else "planned")
            / "current.json"
        )
        assert raw == reference.read_bytes(), (
            "Publisher bytes differ from the real pinned fixture; do not relabel evidence"
        )
        snapshots[stage] = raw
        (out / (stage + ".current.json")).write_bytes(raw)
        record.update(file_sha256=hashlib.sha256(raw).hexdigest(), matches_reference_bytes=True)
        (out / "producer-records.json").write_text(json.dumps(records, indent=2) + "\n")
        print(json.dumps(dict(stage=stage, sha256=record["file_sha256"])), flush=True)

    publish("planned")
    entry = (
        ["--executable", win(args.executable.resolve())]
        if args.executable
        else ["--source", win(ROOT / "src/safeflight/app.py")]
    )
    command = [
        str(args.windows_python.resolve()),
        win(ROOT / "tests/gui/desktop_readonly_views_windows.py"),
        *entry,
        "--output",
        win(out / "native-gui"),
        "--exchange-directory",
        win(exchange),
    ]
    completed = corrupted = False
    with (out / "native-gui.log").open("w", encoding="utf-8") as log:
        p = subprocess.Popen(
            command,
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
        )
        deadline = time.monotonic() + 240
        try:
            while p.poll() is None and time.monotonic() < deadline:
                if not completed and (exchange / "request-completed").exists():
                    publish("completed", True)
                    publish("older-refused", refused=True)
                    completed = True
                if completed and not corrupted and (exchange / "request-corrupt").exists():
                    document = json.loads(snapshots["completed"])
                    document["mission"]["scenario_id"] = "CORRUPT_TEST_ONLY"
                    raw = json.dumps(document, indent=2).encode()
                    (out / "corrupt.current.json").write_bytes(raw)
                    temporary = exchange / ".current.json.fault-test.tmp"
                    temporary.write_bytes(raw)
                    os.replace(temporary, exchange / "current.json")
                    records.append(
                        dict(
                            stage="fault-injection",
                            kind="TEST_ONLY_NOT_PRODUCER",
                            at=time.time(),
                            file_sha256=hashlib.sha256(raw).hexdigest(),
                        )
                    )
                    (out / "producer-records.json").write_text(json.dumps(records, indent=2) + "\n")
                    corrupted = True
                time.sleep(0.2)
            if p.poll() is None:
                raise TimeoutError(
                    "Native GUI test timed out; its owned process must close before retry"
                )
            assert p.returncode == 0 and completed and corrupted, (
                "Native GUI test failed; inspect captured report/log"
            )
        finally:
            if p.poll() is None:
                p.terminate()
                p.wait(20)
    report = json.loads((out / "native-gui/report.json").read_bytes())
    assert (
        report["completed"]
        and report["automatic_exchange"]
        and not report["mavlink_connections"]
        and not report["mavlink_frames"]
    )
    publish("restored-completed", True)
    print(
        json.dumps(
            dict(completed=True, automatic_exchange=True, mavlink_connections=0, mavlink_bytes=0)
        )
    )


if __name__ == "__main__":
    main()
