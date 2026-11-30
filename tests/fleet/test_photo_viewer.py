import asyncio
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
ALBUM = ROOT / "docs/evaluation/virtual-camera-20261129/orthophoto"
BINDINGS = {"drone_01": 1, "drone_02": 2}


def make_viewer(tmp_path):
    from safeflight.fleet.fleet import Fleet, default_configs
    from safeflight.ui.fleet_app import FleetApp

    fleet = Fleet(default_configs(), log_dir=tmp_path / "logs")
    fleet.active_id = "drone_02"
    ui = object.__new__(FleetApp)
    ui.fleet = fleet
    ui.closed = False
    ui.photo_load_generation = 0
    ui.photo_data = {}
    ui.photo_images = {key: SimpleNamespace(src=b"placeholder") for key in BINDINGS}
    ui.photo_labels = {key: SimpleNamespace(value="") for key in BINDINGS}
    ui.photo_attributions = {key: SimpleNamespace(value="") for key in BINDINGS}
    ui.photo_detail_buttons = {key: SimpleNamespace(disabled=True) for key in BINDINGS}
    ui.photo_path = SimpleNamespace(value=str(ALBUM / "report.json"))
    ui.photo_status = SimpleNamespace(value="")
    ui.placeholder = b"placeholder"
    ui.page = SimpleNamespace(update=lambda: None)
    return ui, fleet


def fingerprint(fleet):
    return dict(
        active=fleet.active_id,
        vehicles={
            key: dict(
                config=asdict(s.config),
                connection=s.connection_id,
                manager=id(s.manager),
                guard=s.manager.guard.state,
                session=id(s.manager.guard.session),
                sent=list(s.manager.guard.sent_control),
                trajectory=[asdict(p) for p in s.trajectory.points],
            )
            for key, s in fleet.vehicles.items()
        },
    )


def test_import_callback_does_not_select_connect_authorize_or_send(tmp_path, monkeypatch):
    ui, fleet = make_viewer(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("No local operation may be called by photo import")

    for name in ("connect", "authorize", "select", "configure", "set_trajectory"):
        monkeypatch.setattr(fleet, name, forbidden)
    for session in fleet.vehicles.values():
        monkeypatch.setattr(session.manager.guard, "request", forbidden)
    before = fingerprint(fleet)
    asyncio.run(ui.load_photos())
    assert fingerprint(fleet) == before
    assert len(ui.photo_data) == 2 and "importadas" in ui.photo_status.value
    assert ui.photo_images["drone_01"].src != ui.photo_images["drone_02"].src
    ui.photo_path.value = str(tmp_path / "missing.json")
    asyncio.run(ui.load_photos())
    assert not ui.photo_data and all(i.src == ui.placeholder for i in ui.photo_images.values())
    assert "RECHAZADO" in ui.photo_status.value and fingerprint(fleet) == before


def test_configuration_change_invalidates_only_the_mismatched_photo(tmp_path):
    from dataclasses import replace

    ui, fleet = make_viewer(tmp_path)
    asyncio.run(ui.load_photos())
    fleet.vehicles["drone_01"].config = replace(fleet.vehicles["drone_01"].config, system_id=9)
    ui.render_photos()
    assert ui.photo_images["drone_01"].src == ui.placeholder
    assert ui.photo_images["drone_02"].src != ui.placeholder
