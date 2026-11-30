"""Small typed boundary around pymavlink's generated constants."""

from __future__ import annotations

from typing import Protocol, cast

from pymavlink import mavutil


class MavlinkConstants(Protocol):
    MAV_DATA_STREAM_ALL: int
    MAV_CMD_NAV_TAKEOFF: int
    MAV_CMD_CONDITION_YAW: int
    MAV_CMD_REQUEST_MESSAGE: int
    MAVLINK_MSG_ID_AUTOPILOT_VERSION: int
    MAV_FRAME_BODY_NED: int
    MAV_FRAME_GLOBAL_RELATIVE_ALT_INT: int
    POSITION_TARGET_TYPEMASK_VX_IGNORE: int
    POSITION_TARGET_TYPEMASK_VY_IGNORE: int
    POSITION_TARGET_TYPEMASK_VZ_IGNORE: int
    POSITION_TARGET_TYPEMASK_AX_IGNORE: int
    POSITION_TARGET_TYPEMASK_AY_IGNORE: int
    POSITION_TARGET_TYPEMASK_AZ_IGNORE: int
    POSITION_TARGET_TYPEMASK_YAW_IGNORE: int
    POSITION_TARGET_TYPEMASK_YAW_RATE_IGNORE: int


def mavlink_constants() -> MavlinkConstants:
    """Return the generated dialect constants, failing clearly if unavailable."""
    constants = mavutil.mavlink
    if constants is None:
        raise RuntimeError("pymavlink dialect constants are unavailable")
    return cast(MavlinkConstants, constants)
