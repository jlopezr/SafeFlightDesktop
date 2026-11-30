"""Inspect pinned historical camera inputs; never open a vehicle or render without AGL."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from safeflight.camera.camera_telemetry import replay_registry
from safeflight.camera.virtual_camera import CaptureError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument(
        "--registry-sha256",
        required=True,
        help="Digest obtained independently from reviewed evidence",
    )
    parser.add_argument("--at", required=True, help="Replay cut in UTC, not current live time")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        rows = replay_registry(args.registry, args.registry_sha256, at_utc=args.at)
    except (CaptureError, OSError, ValueError, KeyError) as exc:
        parser.exit(2, "Replay rechazado: " + str(exc) + "\n")
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(
            dict(schema="safeflight.camera-replay-result/1", snapshots=rows),
            stream,
            indent=2,
            allow_nan=False,
        )
        stream.write("\n")
    print(
        json.dumps(
            dict(
                vehicles=len(rows),
                valid_at_cut=sum(r["valid_at_replay_cut"] for r in rows),
                capture_ready=sum(r["capture_ready"] for r in rows),
                commands_sent=0,
            )
        )
    )


if __name__ == "__main__":
    main()
