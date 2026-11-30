"""SITL flight console (scripts/sitl/console_flight.py): logic without pynput or a vehicle."""

import importlib.util
from types import SimpleNamespace

from desktop_paths import ROOT

spec = importlib.util.spec_from_file_location(
    "console_flight", ROOT / "scripts" / "sitl" / "console_flight.py"
)
console = importlib.util.module_from_spec(spec)
spec.loader.exec_module(console)


class Guard:
    def __init__(self):
        self.calls = []

    def authorize_simulation(self, confirmations, typed):
        self.calls.append(("sim", list(confirmations), typed))
        return (
            SimpleNamespace(reason="ok", __bool__=lambda self: True) if typed == "1" else _denied()
        )

    def authorize(self, *args, **kwargs):  # the hardware path must never be used
        raise AssertionError("hardware authorisation requested")


def _denied():
    class Denied:
        reason = "El SYSID escrito no coincide"

        def __bool__(self):
            return False

    return Denied()


def manager(verified=True, armed=False):
    verdict = SimpleNamespace(
        verified=verified,
        system=(1, 1),
        reasons=[] if verified else ["origen remoto"],
        status="SITL_VERIFIED" if verified else "UNVERIFIED",
    )
    evidence = SimpleNamespace(sim_speedup=1.0, prearm_ok=True, fs_gcs_enable=1.0)
    return SimpleNamespace(
        guard=Guard(),
        provenance=lambda: (verdict, evidence),
        snapshot=lambda: SimpleNamespace(armed=armed),
    )


def answers(*values):
    it = iter(values)
    return lambda prompt: next(it)


def test_pynput_keys_map_to_the_app_keyboard_controller_names():
    key = lambda name: SimpleNamespace(name=name)  # noqa: E731
    char = lambda c: SimpleNamespace(char=c)  # noqa: E731
    assert [console.key_name(key(n)) for n in ("up", "down", "left", "right", "esc")] == [
        "up",
        "down",
        "left",
        "right",
        "esc",
    ]
    assert [console.key_name(char(c)) for c in "adwsADWS"] == list("adwsadws")
    assert console.key_name(char("x")) is None and console.key_name(key("space")) is None


def test_authorisation_uses_only_the_sitl_path_with_every_item_and_the_sysid():
    m = manager()
    said = []
    assert console.authorize(m, answers(*["s"] * len(console.SITL_CHECKLIST), "1"), said.append)
    assert m.guard.calls == [("sim", [True] * len(console.SITL_CHECKLIST), "1")]


def test_a_declined_item_cancels_before_asking_the_guard():
    m = manager()
    assert not console.authorize(m, answers("s", "n"), lambda s: None)
    assert m.guard.calls == []


def test_unverified_vehicle_stays_in_monitoring():
    m = manager(verified=False)
    said = []
    assert not console.authorize(m, answers(), said.append)
    assert m.guard.calls == [] and "solo monitorización" in said[0]


def test_wrong_sysid_is_refused_by_the_guard():
    m = manager()
    assert not console.authorize(
        m, answers(*["s"] * len(console.SITL_CHECKLIST), "7"), lambda s: None
    )


def test_exit_while_armed_needs_an_explicit_word():
    assert console.exit_allowed(manager(armed=False), answers(), lambda s: None)
    assert not console.exit_allowed(manager(armed=True), answers("s"), lambda s: None)
    assert not console.exit_allowed(manager(armed=None), answers(""), lambda s: None)
    assert console.exit_allowed(manager(armed=True), answers("SALIR"), lambda s: None)


def test_checklist_matches_the_app_dialog():
    source = (ROOT / "src/safeflight/app.py").read_text(encoding="utf-8")
    assert all(item in source for item in console.SITL_CHECKLIST)
