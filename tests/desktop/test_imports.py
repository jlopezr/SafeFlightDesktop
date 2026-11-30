"""Import smoke tests: every Desktop module must import on every platform."""

import importlib
import subprocess
import sys

import pytest

from conftest import ROOT


@pytest.mark.parametrize(
    "module",
    [
        "safeflight.config.app_paths",
        "safeflight.config.app_logging",
        "safeflight.config.connection_profiles",
        "safeflight.link.drone_connection",
        "safeflight.link.drone_manager",
        "safeflight.link.heartbeat_monitor",
        "safeflight.link.keyboard_controller",
        "safeflight.mission.trajectory",
        "safeflight.mission.trajectory_controller",
        "safeflight.ui.connection_profiles_panel",
    ],
)
def test_module_imports(module):
    importlib.import_module(module)


def test_application_self_check(tmp_path):
    """Runs ``src/safeflight/app.py --self-check`` in a fresh interpreter."""
    env = {
        "SAFEFLIGHT_CONFIG_DIR": str(tmp_path / "cfg"),
        "SAFEFLIGHT_LOG_DIR": str(tmp_path / "log"),
    }
    import os

    result = subprocess.run(
        [sys.executable, str(ROOT / "src/safeflight/app.py"), "--self-check"],
        cwd=ROOT,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"ok": true' in result.stdout
