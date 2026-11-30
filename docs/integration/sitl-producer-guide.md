# Integración SITL → SafeFlight Desktop: guía del productor

Guía breve para el ejecutor SITL de `Agentic_Drone_Mission_Control`. **El contrato normativo es único** y esta guía no lo sustituye:

| Qué | Archivo (repo SafeFlightDesktop, rama `feature/mission-plan-import`) |
|---|---|
| Contrato de resultado y recibo | `shared/protocols/sitl-result-contract.md` |
| Esquema JSON de `result.json` | `shared/schemas/sitl-result.schema.json` |
| Vector HMAC reproducible | `shared/examples/sitl-receipt.test-vector.json` |
| Implementación de referencia del recibo | `src/safeflight/safety/sitl_trust.py` (`make_receipt`); copia mínima en el contrato (`write_receipt`) |
| Contrato de importación de `.plan` | `docs/integration/qgc-plan-compatibility.md` |
| Comprobador offline (solo biblioteca estándar) | `scripts/mission/check_mission_compat.py` |

Todo se puede usar desde WSL con `python3`, en `/mnt/c/Users/joelm/SafeFlightDesktop-GitHub/`, sin instalar nada.

## Cómo producir un resultado verificable

1. **Antes de ejecutar**, comprobar el `.plan`:
   `python3 …/scripts/mission/check_mission_compat.py misión.plan --expect-vehicle ArduRover` (salida `0`).
2. **Calcular `source_plan_sha256`** sobre los bytes exactos del `.plan` recibido, sin parsearlo ni reformatearlo antes. Si se sube otro contenido, guardarlo en `evidence/executed.plan`, declarar `transformed: true` y su hash en `executed_plan_sha256`. En ese caso Desktop no validará el plan original.
3. **Ejecutar en SITL** y guardar en `<run_dir>/evidence/` lo que realmente se produjo:
   - la misión leída de vuelta (`mission_readback.json`);
   - el log DataFlash (`.BIN`) y el `.tlog`;
   - el log del ejecutor.

   Calcular el SHA-256 de cada evidencia **después de cerrarla**. Las rutas son POSIX y relativas a `<run_dir>`.
4. **Criterios obligatorios** medidos con esos datos, todos en `pass` para validar: `mission_readback_match`, `all_waypoints_reached` y `mission_end_reached`. Las métricas solo con valores medidos.
5. **Escribir `result.json`** con `synthetic: false`, `vehicle.vehicle: "ArduRover"`, `autopilot: "ArduPilot"`, fechas UTC terminadas en `Z` y `run_id` en `[A-Za-z0-9._:-]{1,128}`. Si falla, `verdict: fail` con sus motivos.
6. **Emitir `result.receipt.json`** con `write_receipt(run_dir, run_id, key)` a partir de los bytes ya escritos de `result.json`. No volver a tocar `result.json`.
7. **Autocomprobación**, con el mismo `.plan`:
   `python3 …/scripts/mission/check_mission_compat.py misión.plan --result <run_dir>/result.json --key-file ~/.config/safeflight/sitl-trust.key`
   Debe salir `0` y `[VALIDATED]`. Si sale `2`, el resultado es sintético, no está autenticado o es insuficiente; si sale `1`, algo se ha rechazado. El motivo aparece en pantalla.

Comprobación de compatibilidad HMAC entre plataformas: `python3 …/scripts/mission/check_mission_compat.py --vector` debe dar `OK` en las cinco líneas y el HMAC `d8a301dc…6ad1`, igual que en Windows.

## Rutas de intercambio WSL ↔ Windows

| Elemento | Dónde | Notas |
|---|---|---|
| Resultados (`<run_dir>`) | WSL, bajo `$HOME`, p. ej. `~/TFG/sitl_runs/<run_id>/` | **No usar `/tmp`**: WSL lo vacía al reiniciar la distribución (comprobado). Desktop los abre directamente como `\\wsl$\Ubuntu\home\joelm\TFG\sitl_runs\<run_id>\result.json`; las rutas relativas de las evidencias funcionan igual |
| `.plan` ejecutado | El mismo archivo que leyó el ejecutor, abierto en Desktop vía `\\wsl$\…` | **No volver a exportarlo ni copiarlo con conversión de fines de línea.** Si cambia un byte, Desktop lo trata como otra misión |
| Clave HMAC | `~/.config/safeflight/sitl-trust.key` (WSL, modo 600) | Desktop puede leerla sin copiarla: `SAFEFLIGHT_SITL_KEY_FILE=\\wsl$\Ubuntu\home\joelm\.config\safeflight\sitl-trust.key`. Alternativa: copiarla a `%APPDATA%\SafeFlightDesktop\sitl-trust.key` (perfil de usuario). **Nunca** en `/mnt/c/...` compartido con repos, en un repo, en evidencias ni en logs |

Comprobado offline el 22/11/2026: un productor Linux que solo usa `write_receipt()` copiado del contrato genera un resultado que Desktop (Windows) valida leyendo por `\\wsl$`. Al modificar `result.json`, cambiar `synthetic`, alterar una evidencia, usar otra clave o importar otro plan, el resultado deja de validar.

## Demostración integrada (cuando ArduRover SITL funcione)

1. Hermes + LangGraph generan la misión ArduRover.
2. El productor exporta el `.plan` (`firmwareType: 3`, `vehicleType: 10`) y lo comprueba con el paso 1.
3. Gazebo + ArduRover SITL ejecutan exactamente ese `.plan`.
4. El ejecutor registra la lectura de la misión, la telemetría, los logs y las métricas reales.
5. El ejecutor escribe `result.json` con evidencias y hashes.
6. El ejecutor emite `result.receipt.json` y pasa la autocomprobación (paso 7).
7. En Desktop, con la clave configurada: **«Importar .plan»** → el `.plan` de `\\wsl$\…`; después **«Importar resultado SITL»** → su `result.json`.
8. Desktop muestra el veredicto, los criterios, las métricas, las evidencias y la procedencia. Si todo corresponde, la misión queda «Validada en simulación». **Nada de esto habilita subida, ARM, AUTO ni MISSION_START.** CommandGuard sigue bloqueando los mensajes de misión.

Si el resultado sale `fail`, la misión queda «Rechazada» con los motivos del ejecutor. Ningún resultado se declara superado sin una ejecución real.
