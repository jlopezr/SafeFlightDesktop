#!/usr/bin/env python3
"""WSL coordinator for the actual TFG producer and native Windows Flet reader.

Only the pinned export command is invoked. No executors, simulators or vehicle
links are started. All output is in explicitly selected exchange/validation dirs.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2]
PIN = json.loads((ROOT / "tests/contract_fixtures/safeflight_mission_v1/SOURCE.json").read_bytes())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tfg-root", type=Path, required=True)
    p.add_argument("--windows-python", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--exchange", type=Path, required=True)
    p.add_argument(
        "--mission",
        default="evaluation/first_agent_sitl_review_20261128/proposal/real-sitl-mission",
    )
    p.add_argument(
        "--run",
        default="evaluation/first_agent_sitl_flight_20261128/runs/SUP-20261128T143626Z-cfd65e71bf__EXE-240672bc97e8",
    )
    p.add_argument("--approvals", default="evaluation/first_agent_sitl_flight_20261128/approvals")
    args = p.parse_args()
    tfg = args.tfg_root.resolve()
    out = args.output.resolve()
    exchange = args.exchange.resolve()
    if out.is_relative_to(tfg) or exchange.is_relative_to(tfg):
        p.error("Output and exchange must be outside the read-only TFG repository")
    producer = "multiagent/supervisor/safeflight_mission.py"
    expected = next(x["sha256"] for x in PIN["source_files"] if x["source_path"] == producer)
    if hashlib.sha256((tfg / producer).read_bytes()).hexdigest() != expected:
        p.error(
            "Producer code differs from the reviewed contract pin; review the new version first"
        )
    out.mkdir(parents=True, exist_ok=False)
    exchange.mkdir(parents=True, exist_ok=False)
    records = []

    def win(path):
        return subprocess.check_output(["wslpath", "-w", str(path)], text=True).strip()

    def produce(completed):
        kind = "completed" if completed else "planned"
        command = [
            str(tfg / ".venv/bin/python"),
            "-B",
            "-m",
            "multiagent.supervisor.safeflight_mission",
            "export",
            "--mission",
            args.mission,
        ]
        if completed:
            command += ["--run", args.run, "--approvals", args.approvals]
        command += ["--out", str(exchange / (kind + ".json"))]
        start = time.time()
        result = subprocess.run(
            command,
            cwd=tfg,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True,
            text=True,
            timeout=90,
        )
        record = dict(
            stage=kind,
            command=command,
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            observed_started_at=start,
            observed_finished_at=time.time(),
        )
        records.append(record)
        (out / "producer-records.json").write_text(json.dumps(records, indent=2) + "\n")
        if result.returncode:
            raise RuntimeError("Actual producer refused " + kind + "; see producer-records.json")
        raw = (exchange / (kind + ".json")).read_bytes()
        document = json.loads(raw)
        reference = ROOT / (
            "tests/contract_fixtures/safeflight_mission_v1/"
            + ("completed_real_sitl.json" if completed else "planned.json")
        )
        record.update(
            snapshot_sha256=hashlib.sha256(raw).hexdigest(),
            fixture_sha256=hashlib.sha256(reference.read_bytes()).hexdigest(),
            json_matches_reference=document == json.loads(reference.read_bytes()),
            state=document["mission"]["state"],
        )
        (out / "producer-records.json").write_text(json.dumps(records, indent=2) + "\n")
        if not record["json_matches_reference"] or record["state"] != (
            "COMPLETED" if completed else "PLANNED"
        ):
            raise RuntimeError(
                "Actual historical evidence differs from the reference; do not relabel it"
            )
        print(
            json.dumps(dict(stage=kind, state=record["state"], sha256=record["snapshot_sha256"])),
            flush=True,
        )

    produce(False)
    shutil.copyfile(
        ROOT / "tests/contract_fixtures/safeflight_mission_v1/rejected_missing_field.json",
        exchange / "invalid.json",
    )
    command = [
        str(args.windows_python.resolve()),
        win(ROOT / "tests/gui/desktop_readonly_views_windows.py"),
        "--source",
        win(ROOT / "src/safeflight/app.py"),
        "--output",
        win(out / "native-gui"),
        "--mission-directory",
        win(exchange),
    ]
    with (out / "native-gui.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
        )
        deadline = time.monotonic() + 240
        completed = False
        while process.poll() is None and time.monotonic() < deadline:
            if not completed and (exchange / "request-completed").exists():
                produce(True)
                completed = True
            time.sleep(0.2)
        if process.poll() is None:
            raise TimeoutError("Native test remains active; inspect its owned process and log")
        if process.returncode or not completed:
            raise RuntimeError(
                "Native test did not complete; see native-gui.log and native-gui/report.json"
            )
    report = json.loads((out / "native-gui/report.json").read_bytes())
    if not report["completed"] or report["mavlink_connections"] or report["mavlink_frames"]:
        raise RuntimeError("Read-only invariants failed")
    print(
        json.dumps(
            dict(
                completed=True,
                producer_states=[r["state"] for r in records],
                mavlink_connections=0,
                mavlink_frames=0,
            )
        )
    )


if __name__ == "__main__":
    main()
