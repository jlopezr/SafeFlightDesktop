# Contrato de resultados SITL (`safeflight.sitl-result` v1)

Interfaz entre el **ejecutor SITL** (Agentic_Drone_Mission_Control: ArduPilot SITL + Gazebo) y **SafeFlight Desktop**.

- Esquema: [`../schemas/sitl-result.schema.json`](../schemas/sitl-result.schema.json) (JSON Schema 2020-12).
- Lector: `src/safeflight/mission/sitl_result.py`. Pruebas: `tests/desktop/test_sitl_result.py`.
- Recibo de procedencia (`safeflight.sitl-receipt` v1): `src/safeflight/safety/sitl_trust.py`. Pruebas: `tests/desktop/test_sitl_trust.py`. Vector: [`../examples/sitl-receipt.test-vector.json`](../examples/sitl-receipt.test-vector.json).

Guía práctica para el productor (pasos, rutas WSL ↔ Windows, autocomprobación y demo): [`../../docs/integration/sitl-producer-guide.md`](../../docs/integration/sitl-producer-guide.md).

Un resultado describe **una ejecución** de **un `.plan`** en **un vehículo simulado**. Para varios vehículos hay que escribir un resultado por vehículo. Los resultados de un mismo ejercicio pueden compartir `group_id`.

El paquete de evidencias existente (`manifest.json`, `SHA256SUMS`) sigue siendo complementario. Puede referenciarse como evidencia `kind: "other"`, pero no sustituye a este resultado.

## Estructura de directorio

```
<run_id>/
  result.json                 ← este contrato
  result.receipt.json         ← recibo HMAC (solo ejecuciones reales)
  evidence/
    mission_readback.json     ← misión leída del vehículo tras subirla
    executed.plan             ← copia exacta del plan subido (si se transformó)
    00000001.BIN              ← log DataFlash de SITL
    flight.tlog               ← telemetría MAVLink
    executor.log              ← log del ejecutor
```

Las rutas de `evidence[].path` son **POSIX, relativas al directorio de `result.json`**. No pueden contener `..`, rutas absolutas, unidades (`C:`) ni `\`. El SHA-256 se calcula sobre los bytes exactos del archivo.

## Campos

| Campo | Obligatorio | Significado |
|---|---|---|
| `schema`, `schema_version` | sí | `"safeflight.sitl-result"`, `1` |
| `run_id` | sí | Identificador único de la ejecución (UUID recomendado). Para emitir recibo: `[A-Za-z0-9._:-]{1,128}` |
| `group_id` | no | Agrupa los resultados de un ejercicio multivehículo |
| `synthetic` | sí | `true` en fixtures y ensayos sin simulador. Solo una ejecución real de SITL puede llevar `false` |
| `created_at` | sí | ISO-8601 UTC con `Z` |
| `producer.name` / `version` / `git_commit` | `name` | Ejecutor y versión que generó el resultado |
| `vehicle.vehicle_id` | sí | `drone_01`, `rover_01`… |
| `vehicle.autopilot` | sí | Siempre `"ArduPilot"` |
| `vehicle.vehicle` | sí | `"ArduCopter"` o `"ArduRover"` |
| `vehicle.frame`, `vehicle.sysid` | no | Modelo SITL (`gazebo-iris`…) y SYSID |
| `mission.source_plan_sha256` | sí | SHA-256 de los bytes del `.plan` **recibido** |
| `mission.executed_plan_sha256` | sí | SHA-256 de los bytes del `.plan` **realmente subido**. Coincide con el anterior si no se cambió nada |
| `mission.transformed` / `transformations[]` | sí | Si el ejecutor modificó el plan (p. ej. desplazar el home a la posición de SITL) y cómo (`kind`, `description`) |
| `environment.simulator`, `ardupilot_version` | sí | `gazebo`/`sitl-only` y versión de ArduPilot |
| `environment.simulator_version`, `world`, `speedup`, `home` | no | Detalle del entorno |
| `execution.status` | sí | `completed`, `aborted`, `failed` o `timeout` |
| `execution.started_at`, `finished_at` | sí | ISO-8601 UTC con `Z` |
| `execution.failure_reason` | si `status ≠ completed` | Motivo explícito |
| `verdict.result` | sí | `pass`, `fail` o `inconclusive` |
| `verdict.reasons[]` | si `result ≠ pass` | Motivos explícitos de rechazo o fallo |
| `criteria[]` | sí | `{id, result: pass/fail/not_evaluated, measured?, threshold?, unit?, description?}` |
| `metrics` | sí | `{nombre: {value: número, unit}}`. Solo valores **medidos**; si no hay medida, la métrica se omite |
| `evidence[]` | sí | `{path, kind, sha256, description?}`; `kind` ∈ `dataflash_log`, `tlog`, `mission_readback`, `executed_plan`, `simulator_log`, `executor_log`, `video`, `screenshot`, `other` |

**Criterios obligatorios para validar** (deben estar presentes y en `pass`): `mission_readback_match`, `all_waypoints_reached` y `mission_end_reached`. Recomendados: `max_cross_track_error`, `no_failsafe` y `no_ekf_failure`. Se pueden añadir otros; Desktop muestra cualquier `id`, y un criterio en `fail` impide validar.

## Cómo lo interpreta Desktop

Desktop responde a dos preguntas distintas:

1. **Integridad** (comprobable con el archivo): ¿el resultado está bien formado, es de este `.plan` y de este vehículo, y sus evidencias son las declaradas?
2. **Procedencia** (no comprobable con el archivo): ¿lo generó de verdad el ejecutor SITL de confianza? Los hashes no lo demuestran, y `synthetic` es un campo que cualquiera puede editar.

| Resultado | Condición | Estado de la misión |
|---|---|---|
| **REJECTED** (se ignora) | JSON o esquema no válido; `source_plan_sha256` ≠ SHA-256 del `.plan` importado; vehículo distinto o no ArduPilot; evidencia con SHA-256 distinto; ruta de evidencia fuera del directorio; `executed_plan` adjunto que no coincide con `executed_plan_sha256`; declaraciones contradictorias (`pass` con criterio `fail` o ejecución no completada, `transformed` incoherente con los hashes, `fail` o `inconclusive` sin motivo) | sin cambios |
| **UNVERIFIED** | Coherente pero insuficiente: evidencias no disponibles o no comprobables (modo web), ninguna evidencia, plan transformado, `inconclusive`, criterios obligatorios ausentes o sin `pass` | Pendiente |
| **SYNTHETIC_PASS / _FAIL** | Íntegro, con `synthetic: true` (aunque tenga recibo válido) | Pendiente («Prueba sintética superada / no superada»). Solo sirve para probar el lector y la interfaz |
| **UNTRUSTED_PASS / _FAIL** | Íntegro, `synthetic: false`, sin clave, sin recibo o con recibo no válido | Pendiente («Resultado importado: evidencias íntegras, procedencia no verificada») |
| **FAILED** | Íntegro, `synthetic: false`, recibo HMAC válido, `fail` | Rechazada |
| **VALIDATED** | Íntegro, `synthetic: false`, recibo HMAC válido, `completed` + `pass`, criterios obligatorios en `pass` y ninguno en `fail`, sin transformación, todas las evidencias presentes | **Validada en simulación** |

Sin clave configurada, sin recibo o ante cualquier error de verificación, el resultado queda **no verificado** y no cambia el estado de la misión. Cambiar `synthetic` a `false` a mano rompe el recibo.

- **Ningún resultado importado autoriza la ejecución física.** El estado «Pendiente de autorización física» no se alcanza desde un archivo, y CommandGuard no tiene permiso para mensajes de misión: `MISSION_COUNT`, `MISSION_ITEM_INT`, `MISSION_CLEAR_ALL`, `MISSION_SET_CURRENT` y `MAV_CMD_MISSION_START` se bloquean incluso con una sesión de control autorizada. La fase física será independiente y deberá rechazar resultados sintéticos.

## Qué debe implementar el ejecutor SITL

1. **Calcular `source_plan_sha256` sobre los bytes recibidos**, antes de parsear o reformatear el archivo. Cualquier cambio de un byte (indentación, fin de línea) da otro hash.
2. Si necesita adaptar el plan (home de SITL, velocidades…), **guardar el plan subido** como `evidence/executed.plan`, poner `transformed: true`, describir cada cambio y usar su hash en `executed_plan_sha256`. Desktop no considerará validada la misión original en ese caso.
3. Subir la misión con el protocolo de misión MAVLink, **leerla de vuelta** (`MISSION_REQUEST_LIST`) y guardar la lectura como `evidence/mission_readback.json` → criterio `mission_readback_match`.
4. Ejecutar la misión en SITL y registrar el criterio y las métricas **a partir de la telemetría o los logs reales**: puntos alcanzados, error de trayectoria, final de misión (RTL/LAND y desarmado), failsafes, EKF, duración, distancia y batería.
5. Copiar los logs (`.BIN`, `.tlog`, log del simulador y del ejecutor) dentro de `evidence/` y **calcular su SHA-256 después de cerrarlos**.
6. Rellenar `execution.status` y `verdict` con sus motivos, y escribir `result.json`, con `synthetic: false` solo en ejecuciones reales.
7. **Emitir `result.receipt.json` al final**, a partir de los bytes ya escritos en disco de `result.json` (ver «Recibo de procedencia»). No volver a escribir `result.json` después.
8. Para varios vehículos, escribir **un directorio con su `result.json` y su recibo por vehículo**, con el mismo `group_id`.

Validación local del resultado: abrir el `.plan` en Desktop → «Importar resultado SITL» → `result.json`. El registro de sesión muestra las líneas `[SITL]` con cada comprobación.

## Plantilla de `result.json` (ArduRover, un vehículo)

Los valores `<…>` deben salir de la ejecución real. Esto **no es un resultado**: es la forma que debe tener.

```json
{
  "schema": "safeflight.sitl-result",
  "schema_version": 1,
  "run_id": "<uuid4>",
  "group_id": "<opcional: id del ejercicio multivehículo>",
  "synthetic": false,
  "created_at": "<UTC, p. ej. 2026-11-25T10:42:07Z>",
  "producer": {"name": "<nombre del ejecutor>", "version": "<versión>", "git_commit": "<commit del repo de agentes>"},
  "vehicle": {"vehicle_id": "rover_01", "autopilot": "ArduPilot", "vehicle": "ArduRover",
              "frame": "<modelo SITL/Gazebo>", "sysid": 1},
  "mission": {
    "source_plan_name": "<nombre.plan>",
    "source_plan_sha256": "<sha256 de los bytes del .plan recibido>",
    "executed_plan_sha256": "<sha256 de los bytes subidos; igual al anterior si no se transformó>",
    "transformed": false,
    "transformations": []
  },
  "environment": {"simulator": "gazebo", "simulator_version": "<Harmonic x.y.z>",
                  "ardupilot_version": "<Rover-x.y.z / commit>", "world": "<mundo .sdf>", "speedup": 1,
                  "home": [<lat>, <lon>, <alt_amsl>]},
  "execution": {"status": "completed", "started_at": "<UTC Z>", "finished_at": "<UTC Z>"},
  "verdict": {"result": "pass", "reasons": []},
  "criteria": [
    {"id": "mission_readback_match", "result": "<pass|fail>"},
    {"id": "all_waypoints_reached", "result": "<pass|fail>", "measured": <n>, "threshold": <n>, "unit": "wp"},
    {"id": "max_cross_track_error", "result": "<pass|fail>", "measured": <m>, "threshold": <m>, "unit": "m"},
    {"id": "mission_end_reached", "result": "<pass|fail>"},
    {"id": "no_failsafe", "result": "<pass|fail>"}
  ],
  "metrics": {
    "duration_s": {"value": <medido>, "unit": "s"},
    "distance_driven_m": {"value": <medido>, "unit": "m"},
    "max_cross_track_error_m": {"value": <medido>, "unit": "m"}
  },
  "evidence": [
    {"path": "evidence/mission_readback.json", "kind": "mission_readback", "sha256": "<sha256>"},
    {"path": "evidence/00000001.BIN", "kind": "dataflash_log", "sha256": "<sha256>"},
    {"path": "evidence/flight.tlog", "kind": "tlog", "sha256": "<sha256>"},
    {"path": "evidence/executor.log", "kind": "executor_log", "sha256": "<sha256>"}
  ]
}
```

Si la ejecución falla: `"verdict": {"result": "fail", "reasons": ["<motivo medido>"]}`. Si no se completa, además `execution.status` (`aborted`, `failed` o `timeout`) y `execution.failure_reason`.

## Recibo de procedencia (`safeflight.sitl-receipt` v1)

Aprobado como mecanismo inicial para el entorno de desarrollo controlado. Implementado en `src/safeflight/safety/sitl_trust.py`.

### Formato exacto de `result.receipt.json`

Se escribe junto a `result.json`. Es un objeto JSON con **exactamente** estos siete campos; cualquier campo de más o de menos invalida el recibo:

```json
{
  "schema": "safeflight.sitl-receipt",
  "schema_version": 1,
  "algorithm": "HMAC-SHA256",
  "key_id": "<16 hex minúsculas>",
  "run_id": "<igual que result.json>",
  "result_sha256": "<64 hex minúsculas>",
  "hmac_sha256": "<64 hex minúsculas>"
}
```

El orden de los campos, la indentación y los espacios del recibo no importan: no se autentican los bytes del recibo, sino el mensaje siguiente.

### Bytes autenticados

```
mensaje = UTF-8( "safeflight.sitl-receipt/1" + "\n" + run_id + "\n" + result_sha256 + "\n" )
hmac_sha256 = hex_minúsculas( HMAC-SHA256(clave, mensaje) )
```

- `\n` es el byte 0x0A. No hay BOM, `\r` ni espacios, y sí hay un `\n` final.
- `result_sha256` es el SHA-256, en hexadecimal minúscula, de los **bytes exactos del archivo `result.json` en disco**. Se calcula después de escribirlo y no se reformatea.
- `run_id` debe cumplir `[A-Za-z0-9._:-]{1,128}`, para que no pueda contener saltos de línea.
- `key_id` = 16 primeros hex de `SHA-256(UTF-8("safeflight.sitl-receipt/key-id\n") + clave)`. Es una huella pública para distinguir claves. No es secreta y no permite recuperar la clave.

### Clave: generación y almacenamiento fuera de Git

- **Formato del archivo:** 32 bytes aleatorios guardados como 64 caracteres hexadecimales en una línea. Se admite un salto de línea final (LF o CRLF).
- **Generación**, una sola vez, en el host SITL (Linux/WSL):
  ```bash
  install -d -m 700 ~/.config/safeflight
  ( umask 077; python3 -c "import secrets; print(secrets.token_hex(32))" > ~/.config/safeflight/sitl-trust.key )
  ```
- **En Desktop**, se copia el archivo a `%APPDATA%\SafeFlightDesktop\sitl-trust.key` (Windows; en Linux `~/.config/SafeFlightDesktop/`, o el directorio indicado por `SAFEFLIGHT_CONFIG_DIR`) o se indica su ruta con `SAFEFLIGHT_SITL_KEY_FILE`. La clave se lee en cada importación y no se guarda en ningún otro sitio.
- **Nunca** dentro de un repositorio (`*.key` está en `.gitignore`), en evidencias, en logs ni en compilaciones. Desktop solo registra el `key_id`.
- **Rotación:** generar una clave nueva y sustituir el archivo en ambos lados. Los recibos antiguos dejan de verificarse.
- La clave del vector de prueba (`00 01 … 1f`) es pública. Desktop la rechaza como clave configurada.

### Procedimiento de verificación (Desktop)

El resultado queda **no verificado** en cuanto falla cualquier paso:

1. El resultado no puede estar rechazado (integridad) ni ser `synthetic: true`. Los sintéticos nunca se verifican, aunque tengan recibo.
2. Hay una clave válida configurada.
3. Existe `result.receipt.json` en el directorio del resultado.
4. El recibo es JSON con exactamente los siete campos, `schema`, `schema_version` y `algorithm` esperados, y los formatos hex correctos.
5. `run_id` del recibo = `run_id` de `result.json`.
6. `result_sha256` del recibo = SHA-256 de los bytes de `result.json`.
7. `key_id` del recibo = `key_id` de la clave configurada.
8. `hmac.compare_digest(HMAC(clave, mensaje), hmac_sha256)`.

### Vector de prueba reproducible

[`../examples/sitl-receipt.test-vector.json`](../examples/sitl-receipt.test-vector.json) contiene la clave **pública** de prueba, los bytes de un `result.json` mínimo, el mensaje en hex, el HMAC y el recibo completo. Desktop (Windows) y `openssl`/`python3` en Linux dan el mismo resultado:

```bash
KEY=000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f
RUN=test-vector-0001
printf '{"schema":"safeflight.sitl-result","run_id":"test-vector-0001","synthetic":true}\n' > r.json
SHA=$(sha256sum r.json | cut -d' ' -f1)      # fdaba5da6c55fcac7e0e5abd518c0a35ce0548caf04d2959eec5e6981375a607
printf 'safeflight.sitl-receipt/1\n%s\n%s\n' "$RUN" "$SHA" \
  | openssl dgst -sha256 -mac HMAC -macopt hexkey:$KEY
# → d8a301dcc5f3451cc747e632da1c1e0d1e05cfbf3cf1ccad5bceba548d606ad1   (key_id ee3161df0be41117)
```

Referencia en Python para el ejecutor (equivale a `SitlTrust.make_receipt`):

```python
import hashlib, hmac, json, pathlib

def write_receipt(run_dir: pathlib.Path, run_id: str, key: bytes) -> None:
    data = (run_dir / "result.json").read_bytes()          # bytes ya escritos en disco
    digest = hashlib.sha256(data).hexdigest()
    msg = f"safeflight.sitl-receipt/1\n{run_id}\n{digest}\n".encode("utf-8")
    receipt = {
        "schema": "safeflight.sitl-receipt", "schema_version": 1, "algorithm": "HMAC-SHA256",
        "key_id": hashlib.sha256(b"safeflight.sitl-receipt/key-id\n" + key).hexdigest()[:16],
        "run_id": run_id, "result_sha256": digest,
        "hmac_sha256": hmac.new(key, msg, hashlib.sha256).hexdigest(),
    }
    (run_dir / "result.receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
```

### Ejemplo sintético con recibo de prueba

`tests/desktop/fixtures/sitl/arducopter_pass/` contiene `result.json` (`synthetic: true`, `run_id` `synthetic-arducopter_pass`, evidencias marcadas `SYNTHETIC TEST FIXTURE`) y un `result.receipt.json` emitido con la clave **pública** de prueba. El recibo es auténtico para esa clave, pero no puede confundirse con una ejecución real por tres motivos: el resultado es sintético (nunca valida), la clave es pública y Desktop la rechaza como clave configurada.

### Limitaciones de confianza (HMAC con clave compartida)

- Un recibo válido demuestra que **quien tiene la clave** respaldó esos bytes exactos de `result.json`. **No demuestra que Gazebo/SITL ejecutara la misión**, ni que los criterios y métricas se midieran bien. Eso depende de que el ejecutor sea correcto.
- La clave es simétrica: **cualquiera que la tenga (el host SITL o cualquier equipo con Desktop configurado) puede fabricar recibos válidos.** Si se filtra, hay que rotarla.
- No hay revocación ni caducidad: un recibo antiguo sigue siendo válido mientras no se cambie la clave.
- No protege frente a un host SITL comprometido.
- Si hace falta separar «quien emite» de «quien verifica», la siguiente fase sustituiría el HMAC por una firma Ed25519 (clave privada solo en el host SITL, pública en Desktop) con un nuevo `algorithm`, sin cambiar `safeflight.sitl-result`.
- **Ni siquiera un resultado autenticado autoriza la subida o ejecución física.** CommandGuard sigue sin permiso para mensajes de misión, y la autorización física es una fase independiente.
