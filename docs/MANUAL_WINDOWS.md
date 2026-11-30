# Manual Windows

## Replay histórico desde Windows/WSL

La [guía de dos terminales](REPLAY_OBSERVATION_VIEW.md) abre la aplicación Windows
con TFG_SAFEFLIGHT_EXCHANGE_DIR y ejecuta en WSL el productor real observation_replay
con speed 0.5, interval 1 y with-mission. No necesita iniciar Docker/SITL ni pulsar
Conectar. El panel Replay / observación muestra D1, D2 y R1, sus trazas y estados;
la misión y sus eventos se conservan en otro panel. Elegir una carpeta nueva,
revisar sus ACL y usar rutas C:\ en Windows y /mnt/c en WSL. El EXE debe ser de una
revisión que incluya este panel; verificar build-report.


## Requisitos y revisión de solo lectura

Windows 11 x64, Git y [uv](https://docs.astral.sh/uv/getting-started/installation/) (`winget install astral-sh.uv`). uv instala Python 3.14 (`.python-version`) y las versiones exactas de `uv.lock`; no hace falta instalar Python aparte. Python 3.14 con Flet 1.1.4 está comprobado en macOS; en Windows queda pendiente de comprobar (la última validación Windows fue con 3.12.1 y Flet 0.82). PyInstaller no genera un EXE Windows desde Linux/WSL.

```powershell
Set-Location C:\Users\joelm\Development\SafeFlightDesktop\candidate
git status --short
git branch --show-current
git rev-parse HEAD
git log -5 --oneline
git remote -v
```

En el repositorio principal se espera `main`, estado corto vacío y `origin` con `https://github.com/Joowww/SafeFlightDesktop.git`. El directorio padre no es Git. No usar `git push origin` desde un clon de compilación: su origin puede ser `candidate` local.

## Instalación

```powershell
uv sync                                   # crea .venv con Python 3.14 (grupos dev y build)
uv run safeflight --self-check
```

Se espera salida 0 y diagnóstico de recursos/dependencias correcto. Estos comandos instalan software o diagnostican; no abren MAVLink. `uv sync` deja `.venv\Scripts\python.exe`, que es el intérprete de los comandos siguientes. Las herramientas GUI de prueba necesitan además el grupo `gui-windows`:

```powershell
uv sync --group gui-windows
```

El entorno antiguo del equipo (`..\environments\windows-final-py312`, Python 3.12) no sirve para esta revisión. Un clon nuevo prepara el suyo con `uv sync`.

## Arranque y datos locales

```powershell
$python = Join-Path $PWD '.venv\Scripts\python.exe'
$env:SAFEFLIGHT_CONFIG_DIR = Join-Path $PWD 'build\manual-config'
$env:SAFEFLIGHT_LOG_DIR = Join-Path $PWD 'build\manual-logs'
& $python -B -m safeflight
# Cerrar normalmente la vista individual antes de abrir la flota:
& $python -B -m safeflight --fleet
```

Abrir la UI no autoriza ni conecta automáticamente. Individual: icono «Mostrar u ocultar controles» para mostrar CONNECT; otros iconos abren telemetría e intercambian mapa/vídeo. Flota: «Vehículo bajo control manual», tarjetas, mapa y editor por selección. Las dos vistas se lanzan con argumentos distintos; no se acredita un cambio dinámico individual/flota dentro de la misma sesión.

Por defecto la configuración vive en `%APPDATA%\SafeFlightDesktop` y los logs en `%LOCALAPPDATA%\SafeFlightDesktop\logs`. Los overrides anteriores aíslan el ensayo. `connection_profiles.json` pertenece a la vista individual; la flota persiste su configuración/rutas mediante `Fleet.save`. No guardar credenciales en el repositorio; las URLs se redactan para la UI/logs.

## TCP y UDP

Individual: abrir el editor de perfiles, seleccionar TCP/UDP escucha/UDP destino, host y puertos; guardar; conectar bajo petición. Tras cambiar endpoint activo, seguir el mensaje de reinicio/desconexión; no cambiar silenciosamente una conexión en uso.

Flota: solo `127.0.0.1`, con TCP remoto 15760/15761 y SYSID 1/2 por defecto. Para UDP, cada sesión tiene peer remoto fijo y puerto local exclusivo, o local 0 asignado por el SO. Desconectar la selección antes de editar y guardar. Dos sockets hacia el mismo autopiloto no equivalen a dos vehículos. [Procedimiento multidrón](MANUAL_MULTIDRON.md).

CONNECT abre una conexión y puede intercambiar solicitudes/heartbeat de GCS. Autorizar SITL y pulsar GUIDED/ARM/TAKEOFF/Ejecutar GUIDED/LAND/RTL puede transmitir órdenes: usar únicamente simuladores aislados acreditados. No operar hardware como parte de esta guía.

## Tests sin vuelo

```powershell
& $python -m pytest tests\desktop tests\fleet -q --junitxml=build\manual-tests.xml
& $python tests\gui\desktop_single_visuals_windows.py --source .\src\safeflight\app.py --output build\manual-single-source
```

Las pruebas lógicas usan adaptadores, vectores y sockets locales. La prueba RTSP de 18554 se omite si no hay servidor de prueba: registrar el omitido, no sustituirlo por PASS. El runner GUI abre una ventana real, pulsa controles visuales y no pulsa CONNECT ni autoriza vuelo. Necesita escritorio desbloqueado y ninguna otra ventana SafeFlight abierta; la salida debe ser nueva. No cerrar por fuerza una aplicación conectada para satisfacer el runner.

## Construir y comprobar un EXE nuevo

Primero comprobar que el checkout está limpio; no sobrescribir builds históricos:

```powershell
& $python -B .\build.py --target desktop
$exe = Join-Path $PWD 'dist\desktop\windows-x64\SafeFlightDesktop\SafeFlightDesktop.exe'
& $exe --self-check
& $python tests\gui\desktop_single_visuals_windows.py --executable $exe --output build\manual-single-exe
& $python tests\gui\desktop_fleet_windows_smoke.py --executable $exe --output build\manual-fleet-exe
Get-Content .\dist\artifacts\SafeFlightDesktop-0.3.0-windows-x64.build-report.json
Get-FileHash $exe -Algorithm SHA256
```

El build ejecuta tests, PyInstaller y self-check del paquete y escribe commit/dirty/test_summary/sha256 reales. `validated=true` del builder no convierte un test omitido en ejecutado: revisar siempre `test_summary.skipped`. `--skip-tests` no acredita una compilación validada. Distribuir toda la carpeta y `_internal`, no solo el EXE. El ZIP y reporte quedan en `dist/artifacts`; guardar una copia con nombre de revisión antes de otra compilación de la misma versión, porque el nombre del artefacto es fijo.

El launcher del directorio padre apunta al EXE histórico `5997aee`. Para usar el nuevo paquete, iniciar explícitamente `$exe` o crear un launcher nuevo; no afirmar que el launcher histórico ejecuta una revisión recién compilada.

## Diagnóstico

| Síntoma | Comprobación |
|---|---|
| `Error displaying Button` | Revisar que el código incluya los tres IconButton nativos portados de 5997aee; comprobar el commit del build-report, sin exigir ascendencia con la historia local antigua |
| Módulos ausentes | Usar el Python del entorno previsto, `pip check` y self-check |
| No mapa de fondo | Red/proveedor de teselas; no confundirlo con fallo MAVLink |
| CONNECT sin heartbeat | Endpoint, puerto, firewall y SYSID; no autorizar desde datos antiguos |
| Botones bloqueados | MONITOR, checklist, procedencia SITL, UUID y condiciones de vuelo; no puentear guardas |
| RTSP sin señal | Fuente, transporte TCP/UDP, estado/edad de fotograma; no mostrar captura antigua como vídeo actual |
| Flota no cierra armada | Comportamiento protector: recuperar LAND/RTL explícitamente y esperar DISARM |
| GUI de prueba sin foco | Conservar reporte/captura fallida y dejar comprobación manual pendiente; no fabricar imagen |

No cambiar reglas de firewall, failsafes o rutas de vuelo para hacer pasar un test. La [consolidación](CONSOLIDACION_REPOSITORIO.md) identifica evidencias, builds y posibles verificaciones humanas pendientes.

## Paneles de fotografía y misión (incremento local)

La vista `safeflight --fleet` incorpora Fotografías virtuales y Misión del Supervisor. [Uso, contrato y prueba reproducible](SUPERVISOR_MISSION_CONSUMER.md). Estos incrementos están validados localmente y requieren revisión antes de publicarse: clonar la main de GitHub aún recupera cd82787, no esta entrega local. El nuevo EXE debe identificarse por el commit de su build-report; los paquetes históricos no se sustituyen.
