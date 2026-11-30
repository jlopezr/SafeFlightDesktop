"""Actual WSL observation_replay play -> native Windows SafeFlight, no simulators.

Uses the real sealed three-vehicle recording at speed 0.5 and interval 1 s.
Snapshots are archived as received; deliberate corruption is labelled TEST_ONLY.
"""

import argparse
import hashlib
import json
import os
import signal
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests/contract_fixtures/safeflight_observation_replay_v1"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tfg-root", type=Path, required=True)
    parser.add_argument("--windows-python", type=Path, required=True)
    parser.add_argument("--exchange", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--executable", type=Path)
    args = parser.parse_args()
    tfg = args.tfg_root.resolve()
    exchange = args.exchange.resolve()
    out = args.output.resolve()
    if exchange.is_relative_to(tfg) or out.is_relative_to(tfg):
        parser.error("Output must be outside the read-only TFG repository")
    original = json.loads((FIX / "SOURCE.json").read_bytes())
    related = json.loads((FIX / "RELATION_SOURCE.json").read_bytes())
    for module in (
        "multiagent/supervisor/live_observation.py",
        "multiagent/supervisor/observation_replay.py",
    ):
        hashes = {
            e["sha256"]
            for pin in (original, related)
            for e in pin["files"]
            if e["source_path"] == module
        }
        if hashlib.sha256((tfg / module).read_bytes()).hexdigest() not in hashes:
            parser.error("Producer source changed; review before running: " + module)
    out.mkdir(parents=True, exist_ok=False)
    exchange.mkdir(parents=True, exist_ok=False, mode=0o700)
    frames = out / "published"
    frames.mkdir()
    records = []
    last = None
    producer = None
    final = None
    fault = False
    restored = False
    transient_reads = 0

    def win(p):
        return subprocess.check_output(["wslpath", "-w", str(p)], text=True).strip()

    entry = (
        ["--executable", win(args.executable.resolve())]
        if args.executable
        else ["--source", win(ROOT / "src/safeflight/app.py")]
    )
    gui_command = [
        str(args.windows_python.resolve()),
        win(ROOT / "tests/gui/desktop_readonly_views_windows.py"),
        *entry,
        "--output",
        win(out / "native-gui"),
        "--replay-directory",
        win(exchange),
    ]
    publish_command = [
        str(tfg / ".venv/bin/python"),
        "-B",
        "-m",
        "multiagent.supervisor.observation_replay",
        "play",
        "--flight",
        "evaluation/first_agent_sitl_flight_20261128",
        "--execution",
        "EXE-240672bc97e8",
        "--mission",
        "evaluation/first_agent_sitl_review_20261128/proposal/real-sitl-mission",
        "--exchange-dir",
        str(exchange),
        "--speed",
        "0.5",
        "--interval",
        "1",
        "--with-mission",
        "--report",
        str(out / "producer-report.json"),
    ]
    (out / "commands.json").write_text(
        json.dumps(dict(gui=gui_command, producer=publish_command), indent=2) + "\n"
    )
    with (out / "native-gui.log").open("w") as log, (out / "producer.log").open("w") as plog:
        gui = subprocess.Popen(
            gui_command,
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
        )
        try:
            deadline = time.monotonic() + 480
            while gui.poll() is None and time.monotonic() < deadline:
                if producer is None and (exchange / "request-play").exists():
                    producer = subprocess.Popen(
                        publish_command,
                        cwd=tfg,
                        stdout=plog,
                        stderr=subprocess.STDOUT,
                        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                    )
                p = exchange / "observation.json"
                if p.exists():
                    try:
                        raw = p.read_bytes()
                    except FileNotFoundError:
                        transient_reads += 1
                        time.sleep(0.05)
                        continue
                    digest = hashlib.sha256(raw).hexdigest()
                    if digest != last:
                        name = f"{len(records):04d}.json"
                        (frames / name).write_bytes(raw)
                        row = dict(file=name, file_sha256=digest, observed_at=time.time())
                        row["origin"] = (
                            "TEST_ONLY_CORRUPTION"
                            if fault and not restored
                            else "RESTORED_ORIGINAL_BYTES"
                            if restored
                            else "PRODUCER"
                        )
                        try:
                            d = json.loads(raw)
                            row.update(
                                event_utc=(d["observation"].get("replay_clock") or {}).get(
                                    "event_utc"
                                ),
                                timestamp=d["timestamp"],
                                states={
                                    e["vehicle_id"]: e["task_state"]["value"]
                                    for e in d["observation"]["vehicles"]
                                },
                            )
                        except ValueError, KeyError:
                            row["classification"] = "TEST_ONLY_CORRUPTION"
                        records.append(row)
                        last = digest
                if producer is not None and producer.poll() is not None and final is None:
                    assert producer.returncode == 0, "Actual replay refused; inspect producer.log"
                    final = p.read_bytes()
                    (out / "final.observation.json").write_bytes(final)
                    (out / "current.json").write_bytes((exchange / "current.json").read_bytes())
                    (exchange / "producer-finished").write_text(
                        "producer exited 0", encoding="utf-8"
                    )
                if final and not fault and (exchange / "request-replay-corrupt").exists():
                    d = json.loads(final)
                    d["observation"]["mission_id"] = "CORRUPT_TEST_ONLY"
                    raw = json.dumps(d).encode()
                    tmp = exchange / ".observation.json.fault.tmp"
                    tmp.write_bytes(raw)
                    os.replace(tmp, p)
                    (out / "corrupt.observation.json").write_bytes(raw)
                    fault = True
                if fault and not restored and (exchange / "restore-replay").exists():
                    tmp = exchange / ".observation.json.restore.tmp"
                    tmp.write_bytes(final)
                    os.replace(tmp, p)
                    restored = True
                time.sleep(0.1)
            if gui.poll() is None:
                raise TimeoutError("Native GUI test timed out")
            assert gui.returncode == 0 and producer is not None and final and fault and restored, (
                "Native replay test did not complete"
            )
        finally:
            if producer is not None and producer.poll() is None:
                producer.send_signal(signal.SIGTERM)
                producer.wait(20)
            if gui.poll() is None:
                (exchange / "abort-replay").write_text(
                    "coordinator aborted; close owned test app", encoding="utf-8"
                )
                try:
                    gui.wait(20)
                except subprocess.TimeoutExpired:
                    gui.terminate()
                    gui.wait(20)
            (out / "published-index.json").write_text(json.dumps(records, indent=2) + "\n")
            (out / "archiver-io.json").write_text(
                json.dumps(dict(transient_file_not_found_retries=transient_reads)) + "\n"
            )
    report = json.loads((out / "native-gui/report.json").read_bytes())
    assert (
        report["completed"] and not report["mavlink_connections"] and not report["mavlink_frames"]
    )
    print(
        json.dumps(
            dict(
                completed=True,
                published_snapshots=len(records),
                mavlink_connections=0,
                mavlink_bytes=0,
            )
        )
    )


if __name__ == "__main__":
    main()
