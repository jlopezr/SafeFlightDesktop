"""Read-only planning checks and measured-speed diagnostics. Values are not
physical safety certification. Automatic autopilot failsafes are never blocked.
"""

import math
from dataclasses import asdict, dataclass

from safeflight.i18n import t

PARAMETERS = (
    "RTL_ALT_M",
    "RTL_ALT",
    "RTL_CLIMB_MIN_M",
    "RTL_CLIMB_MIN",
    "RTL_ALT_TYPE",
    "RTL_CONE_SLOPE",
    "RALLY_TOTAL",
    "FENCE_ENABLE",
    "FENCE_TYPE",
    "FENCE_ALT_MAX",
    "FENCE_MARGIN",
    "WP_SPD",
    "WPNAV_SPEED",
    "WP_SPD_UP",
    "WPNAV_SPEED_UP",
    "WP_SPD_DN",
    "WPNAV_SPEED_DN",
    "WP_ACC",
    "WPNAV_ACCEL",
    "RTL_SPEED_MS",
    "RTL_SPEED",
    "FS_GCS_ENABLE",
    "FS_GCS_TIMEOUT",
    "FS_OPTIONS",
)


def finite(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def converted(parameters, modern, legacy, scale=0.01):
    a, b = parameters.get(modern), parameters.get(legacy)
    if (a is not None and not finite(a)) or (b is not None and not finite(b)):
        raise ValueError(t("Parámetro no finito: ") + modern + "/" + legacy)
    if a is not None and b is not None and abs(a - b * scale) > 0.02:
        raise ValueError(t("Parámetros incompatibles: ") + modern + "/" + legacy)
    return a if a is not None else b * scale if b is not None else None


@dataclass
class ReturnForecast:
    known: bool = False
    relative_target_m: float | None = None
    conservative_upper_m: float | None = None
    climb_m: float | None = None
    ceiling_m: float | None = None
    compatible: bool = False
    reason: str = ""
    fence: str = "desconocida"
    reference: str = t("HOME relativa; no altitud absoluta MSL")

    def to_dict(self):
        return asdict(self)


def forecast(parameters, current_m, navigation_m=0, distance_home_m=None, validated_ceiling_m=None):
    result = ReturnForecast(ceiling_m=validated_ceiling_m)
    try:
        rtl = converted(parameters, "RTL_ALT_M", "RTL_ALT")
        climb = converted(parameters, "RTL_CLIMB_MIN_M", "RTL_CLIMB_MIN")
        if rtl is None or climb is None:
            raise ValueError(t("Altura RTL o ascenso mínimo desconocidos"))
        if rtl < 0 or climb < 0:
            raise ValueError(t("Parámetros RTL negativos"))
        if parameters.get("RTL_ALT_TYPE") != 0:
            raise ValueError(
                t("Referencia RTL desconocida o terreno: no se estima como altura HOME")
            )
        if parameters.get("RALLY_TOTAL") != 0:
            raise ValueError(t("Rally points presentes o desconocidos: destino RTL no acreditado"))
        if not finite(current_m) or not finite(navigation_m):
            raise ValueError(t("Altura relativa actual o de navegación desconocida"))
        # A forecast is conditional on home-relative RTL with no rally points.
        # The upper estimate deliberately does not rely on fence clipping or
        # a cone to authorise an otherwise incompatible new flight.
        result.conservative_upper_m = max(0.3, rtl, max(current_m, navigation_m) + climb)
        target = max(0.3, rtl, current_m + climb)
        slope = parameters.get("RTL_CONE_SLOPE")
        if slope is None or not finite(slope) or slope < 0:
            raise ValueError(t("Cono RTL desconocido o inválido"))
        if slope >= 0.5 and finite(distance_home_m):
            target = min(target, max(distance_home_m * slope, max(0.3, current_m + climb)))
        enabled = parameters.get("FENCE_ENABLE")
        types = parameters.get("FENCE_TYPE")
        if enabled == 0:
            result.fence = t("desactivada; no constituye límite validado")
        elif enabled == 1 and finite(types):
            maximum = parameters.get("FENCE_ALT_MAX")
            margin = parameters.get("FENCE_MARGIN")
            result.fence = t(
                "activa: tipos {int}, máximo {maximum} m, margen {margin} m",
                int=int(types),
                maximum=maximum,
                margin=margin,
            )
            if int(types) & 1 and finite(maximum) and finite(margin):
                target = min(target, maximum - margin)
        result.relative_target_m = max(current_m, target)  # RTL must not forecast a descent first
        result.climb_m = max(0, result.relative_target_m - current_m)
        result.known = True
        if validated_ceiling_m is not None:
            if not finite(validated_ceiling_m) or validated_ceiling_m <= 0:
                raise ValueError(t("Techo validado inválido"))
            result.compatible = result.conservative_upper_m <= validated_ceiling_m
            result.reason = (
                t("Compatible con techo relativo validado")
                if result.compatible
                else t(
                    "RTL puede alcanzar {conservative_upper_m:.1f} m y supera techo validado {validated_ceiling_m:.1f} m",
                    conservative_upper_m=result.conservative_upper_m,
                    validated_ceiling_m=validated_ceiling_m,
                )
            )
        else:
            result.compatible = True
            result.reason = t(
                "Sin techo de ensayo validado; la estimación no garantiza seguridad física"
            )
    except (ValueError, TypeError) as exc:
        result.known = False
        result.compatible = False
        result.reason = str(exc)
    return result


class SpeedMonitor:
    def __init__(self, clock):
        self.clock = clock
        self.maximum_mps = 0.0
        self.guided_maximum_mps = 0.0
        self.excess_since = None

    def observe(self, velocity, requested_mps, active=False, fresh=True):
        if not fresh or not velocity or len(velocity) != 3 or not all(finite(v) for v in velocity):
            self.excess_since = None
            return dict(
                horizontal_mps=None,
                vertical_up_mps=None,
                maximum_mps=self.maximum_mps,
                guided_maximum_mps=self.guided_maximum_mps,
                excess=False,
                sustained=False,
            )
        horizontal = math.hypot(velocity[0], velocity[1])
        self.maximum_mps = max(self.maximum_mps, horizontal)
        if active:
            self.guided_maximum_mps = max(self.guided_maximum_mps, horizontal)
        excess = bool(
            active
            and finite(requested_mps)
            and horizontal > requested_mps + max(0.3, 0.2 * requested_mps)
        )
        if not excess:
            self.excess_since = None
        elif self.excess_since is None:
            self.excess_since = self.clock()
        return dict(
            horizontal_mps=horizontal,
            vertical_up_mps=-velocity[2],
            maximum_mps=self.maximum_mps,
            guided_maximum_mps=self.guided_maximum_mps,
            requested_mps=requested_mps,
            excess=excess,
            sustained=excess and self.clock() - self.excess_since >= 2,
            note=t("Consigna solicitada; no es un límite físico garantizado"),
        )
