"""Proof that the connected vehicle is an ArduPilot SITL simulator, never a physical autopilot.

A SITL control session replaces ONLY the physical checklist items (RC pilot present, propellers and airframe
inspected) by explicit simulation items. It is offered only when ALL the evidence below agrees; anything missing,
contradictory or physical-looking means "not a simulation" and the normal hardware session (unchanged) applies.

Evidence (all read from the MAVLink link, read-only requests only):
  * AUTOPILOT_VERSION: board_version, vendor_id, product_id and uid are 0 (SITL board). A Cube Orange reports its
    board id, the CubePilot vendor/product and a hardware serial.
  * Parameter SIM_SPEEDUP exists: SIM_* parameters are compiled only into SITL firmware.
  * Every packet of this link came from a loopback address (the simulator runs on this computer, through Docker
    Desktop or locally). A Raspberry Pi / radio / network path arrives from a non-loopback address.
  * Exactly one autopilot (SYSID/COMPID) on the link, the one being authorised.
Pre-conditions of the simulated autopilot itself are checked as well (disarmed, pre-arm bit healthy in SYS_STATUS,
GCS failsafe enabled), because a SITL session must not be weaker than what the autopilot already enforces.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field

from safeflight.i18n import t

VERIFIED = "SITL_VERIFIED"
NOT_SIMULATION = "NOT_SIMULATION"
INCOMPLETE = "INCOMPLETE"

MAV_SYS_STATUS_PREARM_CHECK = 0x10000000


@dataclass
class SimEvidence:
    board_version: int | None = None
    vendor_id: int | None = None
    product_id: int | None = None
    uid: int | None = None
    sim_speedup: float | None = None  # value of SIM_SPEEDUP when the parameter exists
    source_hosts: set[str] = field(default_factory=set)
    autopilots: set[tuple[int, int]] = field(default_factory=set)
    prearm_ok: bool | None = None
    fs_gcs_enable: float | None = None


@dataclass
class Verdict:
    status: str
    reasons: list
    system: tuple[int, int] | None = None

    @property
    def verified(self) -> bool:
        return self.status == VERIFIED


def _loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def assess(ev: SimEvidence) -> Verdict:
    """Simulation provenance only. Physical-looking evidence -> NOT_SIMULATION; missing evidence -> INCOMPLETE."""
    physical, missing = [], []
    ids = (ev.board_version, ev.vendor_id, ev.product_id, ev.uid)
    if None in ids:
        missing.append(t("AUTOPILOT_VERSION no recibido"))
    elif any(ids):
        physical.append(
            t(
                "AUTOPILOT_VERSION de hardware (board {board_version}, vendor {vendor_id}, product {product_id}, uid {uid})",
                board_version=ev.board_version,
                vendor_id=ev.vendor_id,
                product_id=ev.product_id,
                uid=ev.uid,
            )
        )
    if ev.sim_speedup is None:
        missing.append(t("parámetro SIM_SPEEDUP no recibido (solo existe en SITL)"))
    if not ev.source_hosts:
        missing.append(t("sin dirección de origen de los paquetes"))
    else:
        remote = sorted(h for h in ev.source_hosts if not _loopback(h))
        if remote:
            physical.append(t("paquetes desde direcciones no locales {remote}", remote=remote))
    if len(ev.autopilots) > 1:
        physical.append(t("varios autopilotos en el enlace {sorted}", sorted=sorted(ev.autopilots)))
    elif not ev.autopilots:
        missing.append(t("ningún autopiloto identificado"))
    if physical:
        return Verdict(NOT_SIMULATION, physical + missing)
    if missing:
        return Verdict(INCOMPLETE, missing)
    return Verdict(VERIFIED, [], next(iter(ev.autopilots)))


def session_preconditions(ev: SimEvidence, *, armed: bool | None) -> list:
    """Autopilot-side conditions a SITL session still requires (reasons; empty = all met)."""
    reasons = []
    if armed is not False:
        reasons.append(t("el vehículo simulado debe estar desarmado"))
    if ev.prearm_ok is not True:
        reasons.append(t("pre-arm del autopiloto simulado no superado (SYS_STATUS)"))
    if not ev.fs_gcs_enable:
        reasons.append(t("failsafe de estación de tierra (FS_GCS_ENABLE) desactivado"))
    return reasons
