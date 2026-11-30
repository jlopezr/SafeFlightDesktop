"""POSIX reader checks also runnable without the GUI/vehicle dependencies."""

import os
from pathlib import Path

import pytest

from safeflight.supervisor.exchange import ExchangeReader, ExchangeRejected

EXCHANGE = Path(__file__).resolve().parents[1] / "contract_fixtures/safeflight_mission_v1/exchange"


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory modes and symlinks")
def test_untrusted_posix_writers_and_symlinks_are_rejected(tmp_path):
    (tmp_path / "current.json").symlink_to(EXCHANGE / "planned/current.json")
    reader = ExchangeReader(tmp_path)
    with pytest.raises(ExchangeRejected, match="CURRENT_LINK"):
        reader.read()
    tmp_path.chmod(0o777)
    try:
        with pytest.raises(ExchangeRejected, match="WRITABLE_BY_OTHER"):
            reader.read()
    finally:
        tmp_path.chmod(0o700)


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO must fail without blocking")
def test_named_pipe_is_not_a_snapshot(tmp_path):
    os.mkfifo(tmp_path / "current.json")
    with pytest.raises(ExchangeRejected, match="NOT_REGULAR"):
        ExchangeReader(tmp_path).read()
