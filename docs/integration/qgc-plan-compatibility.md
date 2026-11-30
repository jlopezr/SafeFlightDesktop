# Compatibilidad de los `.plan` del planificador con SafeFlight

Comprobación hecha el 22/11/2026 con `src/safeflight/mission/mission_plan.py` sobre `Agentic_Drone_Mission_Control/missions` (solo lectura; el otro repositorio no se ha modificado).

## Contrato de importación (lo que Desktop acepta hoy)

Fuente de verdad: `src/safeflight/mission/mission_plan.py`. `tests/desktop/test_mission_compat.py` comprueba que esta tabla coincide con el código.

**Estructura:**
- `fileType: "Plan"`, `version: 1`.
- `mission.version: 2` y `mission.items` no vacío, solo con ítems `SimpleItem` de `params` de 7 valores.
- `mission.plannedHomePosition = [lat, lon, alt]` en rango y distinto de (0, 0).

**Firmware y vehículo:**
- `mission.firmwareType`: `3` (ArduPilot). `0` (genérico) da un aviso; `12` (PX4) y cualquier otro valor se rechazan.
- `mission.vehicleType`: `2, 3, 4, 13, 14, 15, 29` → **ArduCopter**; `10, 11` → **ArduRover**. Cualquier otro se rechaza (ala fija, VTOL, genérico).

**Frames:**
- `3`/`6`: altitud relativa al home.
- `0`/`5`: AMSL, se convierte restando la altitud del home.
- `2`: comandos sin posición.
- `10`/`11` (altitud sobre el terreno): se aceptan con aviso, porque no se pueden verificar sin un modelo del terreno.
- Cualquier otro frame se rechaza.

**Comandos** (lista cerrada; cualquier otro se rechaza):

| MAV_CMD | Nombre | ArduCopter | ArduRover | Posición |
|---|---|---|---|---|
| 16 | `WAYPOINT` | sí | sí | obligatoria |
| 17 | `LOITER_UNLIM` | sí | sí | obligatoria |
| 18 | `LOITER_TURNS` | sí | no | obligatoria |
| 19 | `LOITER_TIME` | sí | sí | obligatoria |
| 20 | `RTL` | sí | sí | — |
| 21 | `LAND` | sí | no | opcional |
| 22 | `TAKEOFF` | sí | no | opcional |
| 82 | `SPLINE_WAYPOINT` | sí | no | obligatoria |
| 93 | `DELAY` | sí | sí | — |
| 112 | `CONDITION_DELAY` | sí | sí | — |
| 114 | `CONDITION_DISTANCE` | sí | sí | — |
| 115 | `CONDITION_YAW` | sí | no | — |
| 177 | `DO_JUMP` | sí | sí | — |
| 178 | `DO_CHANGE_SPEED` | sí | sí | — |
| 179 | `DO_SET_HOME` | sí | sí | — |
| 181 | `DO_SET_RELAY` | sí | sí | — |
| 183 | `DO_SET_SERVO` | sí | sí | — |
| 195 | `DO_SET_ROI_LOCATION` | sí | sí | — |
| 197 | `DO_SET_ROI_NONE` | sí | sí | — |
| 201 | `DO_SET_ROI` | sí | sí | — |
| 203 | `DO_DIGICAM_CONTROL` | sí | sí | — |
| 205 | `DO_MOUNT_CONTROL` | sí | sí | — |
| 206 | `DO_SET_CAM_TRIGG_DIST` | sí | sí | — |

**Comprobaciones adicionales:**
- **Rechazos:**
  - ArduCopter: altitud de vuelo por debajo de 1 m sobre el home.
  - DO_JUMP a un ítem inexistente o a sí mismo.
  - Misión sin ningún punto con posición.
- **Avisos (no rechazan):**
  - ArduCopter: la misión no empieza con TAKEOFF o no termina con RTL/LAND.
  - Altitud por encima de 120 m.
  - Punto a más de 2 km del home.
  - `autoContinue: false`.
  - Geovalla o rally presentes, que no se validan.

Desktop **no convierte nada en silencio**. Un plan PX4 o de un vehículo no soportado se rechaza con su motivo, nunca se reinterpreta.

### Comprobar un `.plan` nuevo (Linux o Windows, sin dependencias)

```bash
python3 /mnt/c/Users/joelm/SafeFlightDesktop-GitHub/scripts/mission/check_mission_compat.py misión.plan --expect-vehicle ArduRover
```

Código de salida `0` = Desktop lo acepta como ese vehículo. Se imprime el SHA-256 que Desktop usará para asociar el resultado SITL.

## Tipos de rechazo

El importador distingue tres motivos (`MissionPlan.rejection_kind`):

| Tipo | Significado | Ejemplos |
|---|---|---|
| `format` | El archivo no es un `.plan` bien formado | JSON inválido, falta `mission` o `plannedHomePosition`, `params` sin 7 valores, waypoint sin coordenadas, DO_JUMP a un ítem inexistente |
| `unsupported` | Es un `.plan` válido para QGroundControl, pero SafeFlight no lo admite todavía | `firmwareType` PX4, ala fija o VTOL, ítems `ComplexItem` (survey/corridor), comandos fuera de la lista de ArduCopter/ArduRover, frames de altitud no soportados, otras versiones de formato |
| `safety` | Está bien formado y soportado, pero no es seguro tal como está | Waypoint de ArduCopter a menos de 1 m sobre el home |

## Archivos afectados: `firmwareType: 12` (PX4)

| Archivo | Rechazo |
|---|---|
| `missions/generated/field_c_precision_agriculture_inspection_001.plan` | `unsupported`: marcado para PX4 |
| `missions/generated/precision_agriculture_001.plan` | `unsupported`: marcado para PX4 |
| `missions/generated/precision_agriculture_demo.plan` | `unsupported`: marcado para PX4 |
| `missions/qgroundcontrol_examples/simple_field_mission.plan` | `unsupported`: marcado para PX4 (ejemplo de QGC versionado en `6e78668d9`) |

Aceptados (ArduCopter, `firmwareType: 3`): `parcela_loma_001.plan` y `prueba_hermes_001_bateria_baja_candidate.plan`.

### Origen

Rama `feature/natural-language-qgc-plan`:

- `inputs/qgroundcontrol_exporter.py` traduce `mission.vehicle.autopilot` con `AUTOPILOT_TO_MAVLINK` (`"PX4"` → 12, `"ArduPilot"` → 3, `"unknown"` → 0) sin exigir ArduPilot.
- Las misiones de origen `missions/examples/precision_agriculture_demo.json` y `missions/edited/precision_agriculture_001.json` declaran `"autopilot": "PX4"`.
- `planning/deterministic_plan_parser.py` (línea ~188) y las instrucciones de `agents/mission_planner.py` asignan `"PX4"` si el texto lo menciona. Por defecto queda `"unknown"`, que se exporta como `firmwareType: 0`.

### Corrección propuesta (a aplicar en el repositorio de agentes)

1. En el perfil de exportación para ArduPilot, escribir siempre `"firmwareType": 3` y **rechazar la exportación** si `mission.vehicle.autopilot` no es `"ArduPilot"`, en lugar de traducir a 12 o 0.
2. Cambiar `"autopilot": "PX4"` por `"ArduPilot"` en las dos misiones de origen y regenerar los `.plan` afectados.
3. Sustituir o anotar `simple_field_mission.plan` como ejemplo PX4 de QGC que no es válido para el TFG.
4. Añadir una prueba al exportador que compruebe `firmwareType == 3` y `vehicleType` (2 multirrotor, 10 rover).

Pendiente de verificar: si el perfil `QGC_PLAN_ARDUCOPTER_V2` de `integration/tfg-unified-2026-11` ya escribe `firmwareType: 3`.

## ArduRover

En `feature/natural-language-qgc-plan`, `build_qgroundcontrol_plan` rechaza `vehicle_type == "ugv"` («aerial missions only»), así que el planificador aún no genera `.plan` de rover. SafeFlight ya valida rover (`vehicleType` 10/11, sin TAKEOFF ni LAND). El fixture `tests/desktop/fixtures/missions/ardurover_waypoints.plan` está escrito a mano.
