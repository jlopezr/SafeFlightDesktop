"""Fixtures shared by the fleet tests."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from test_fleet import port, wait

from safeflight.fleet.fleet import Fleet, VehicleConfig
from safeflight.link.isolated_connection import Endpoint
from scripts.mavlink.fleet_synthetic import SyntheticPeer


@pytest.fixture
def pair(tmp_path):
    configs, peers = [], []
    for i in (1, 2):
        remote, local = port(), port()
        configs.append(
            VehicleConfig(
                f"drone_0{i}",
                f"Dron {i}",
                i,
                Endpoint("udp", "127.0.0.1", remote, local),
                f"sim:{i}",
            )
        )
        peers.append(SyntheticPeer(i, remote, local).start())
    fleet = Fleet(configs, log_dir=tmp_path)
    fleet.start()
    try:
        with ThreadPoolExecutor(2) as pool:
            assert all(pool.map(fleet.connect, fleet.vehicles))
        assert wait(lambda: all(s.manager.identity for s in fleet.vehicles.values()))
        yield fleet, peers
    finally:
        fleet.close()
        for peer in peers:
            peer.stop()
