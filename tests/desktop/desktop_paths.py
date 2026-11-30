"""Paths shared by the desktop tests (import this, not conftest)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VECTORS_PATH = ROOT / "shared" / "protocols" / "mavlink-test-vectors.json"
