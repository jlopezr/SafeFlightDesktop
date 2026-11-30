# Desarrollo de SafeFlight Desktop

## Requisitos

* Python 3.12 (mínimo 3.11).
* Windows 10/11, macOS 11+ o Linux x64 con GTK 3 (Ubuntu 22.04+).
* Linux: `sudo apt install libgl1 libgles2 libegl1 libglib2.0-0 libgtk-3-0 libmpv2 libsecret-1-0 libgstreamer1.0-0 libgstreamer-plugins-base1.0-0` (cliente Flet y OpenCV).

## Entorno

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt -r requirements-build.txt
```

## Ejecutar desde código

```bash
python App_flet.py               # interfaz individual
python App_flet.py --fleet       # flota SITL, sin conexión/autorización automática
python App_flet.py --self-check  # verificación sin interfaz (JSON + código de salida)
```

## Modo web (Docker)

La misma `App_flet.py` servida al navegador (Flet web), sin vista de flota:

```bash
docker compose up -d --build     # http://localhost:8550
```

* **Una sola pestaña.** El enlace MAVLink y el vídeo son globales del proceso: la primera
  pestaña ocupa la interfaz y las demás ven «SafeFlight ya está abierto» con *Reintentar*
  (`models/SingleSession.py`). Cerrar o recargar la pestaña libera la sesión.
* Puertos: 8550/tcp (web) y 14560/udp (MAVLink); el vídeo se pide por RTSP. `.env` opcional
  con `SIM_conn_str` / `REAL_conn_str`.
* Los perfiles se guardan dentro del contenedor y se pierden al recrearlo.
* `flet-web` solo se instala en la imagen; el paquete de escritorio no lo incluye.

## Compilar

```bash
python build.py                  # pruebas + paquete + smoke test + informe
```

El resumen final muestra la ruta del artefacto en `dist/artifacts/` y si el paquete
está `validated`.

## Pruebas

```bash
python -m pytest                 # tests/desktop y tests/fleet
python -m pytest -m "not integration"   # sin sockets locales
```

| Fichero | Cubre |
|---|---|
| `test_app_paths.py` | Directorios por SO, migración de rutas |
| `test_connection_profiles.py` | Validación, persistencia, corrupción, migración, edición |
| `test_mavlink_vectors.py` | Contrato MAVLink compartido con Android |
| `test_mavlink_link_integration.py` | DroneKit conectado con la cadena de un perfil; pérdida y recuperación |
| `test_video_status.py` | Estado del vídeo y decisiones de reconexión del reproductor nativo |
| `test_imports.py` | Importación de módulos y `--self-check` |

## Vídeo en la app real (macOS)

```bash
.venv/bin/python -m pytest tests/ui_video          # ≈1 min; abre ventanas, no tocar
```

Fuera del `pytest` normal porque necesita pantalla y Docker. Arranca el servidor RTSP
de prueba si no está en marcha y ejecuta la app real, cada escenario en su proceso:

| Escenario | Qué comprueba |
|---|---|
| `single` | Vista principal: vídeo en directo, intercambio mapa/vídeo sin reiniciar el reproductor, fuente rechazada, sin vídeo, caída y vuelta del servidor |
| `fleet` | Flota: cambios RTSP ↔ simulado en las dos tarjetas (la imagen simulada vuelve a verse tras RTSP) y caída del servidor |
| `flet_quirks` | Comportamiento de `flet_video` del que depende el diseño de `ui/LiveVideo.py`; solo exige que un reproductor funcione y anota el resto en `result.json`. Pasarlo al subir de versión de Flet |

Cada paso espera el estado previsto con un plazo. Las capturas son solo de la ventana de la
app y se comprueban por color (el magenta del patrón de prueba, el morado del vídeo simulado
de drone_02). Falla también si el cliente Flet deja un informe de cierre inesperado en
`~/Library/Logs/DiagnosticReports`. Resultados y capturas en `build/ui-video/<fecha>/`.
La ventana se mantiene siempre encima: macOS deja de redibujar una ventana tapada y Flutter
no pinta el vídeo ni crea reproductores.

## Validación de la interfaz (Windows)

```bash
python -m pip install pywinauto==0.6.9          # solo para esta validación
docker compose -f scripts/rtsp-test-server/docker-compose.yml up -d
python build.py                                  # genera el ejecutable a validar
python tests/gui/desktop_gui_validation.py       # ≈3 min; toma el foco del teclado
```

Recorre 12 pasos sobre el ejecutable empaquetado (crear/duplicar/seleccionar perfiles,
persistencia, CONNECT, vídeo RTSP en la ventana, pérdida de heartbeat, cierre y logs)
y deja `build/gui-evidence/report.json` con capturas. Método: [ADR-0009](../adr/ADR-0009-gui-validation-method.md).

## Herramientas de prueba sin hardware

| Herramienta | Uso |
|---|---|
| `scripts/mavlink_test_sender.py --target 127.0.0.1:14560` | Telemetría ArduCopter sintética hacia el perfil SITL |
| `scripts/mavlink_test_sender.py --serve 14551` | Modo servidor para clientes `udp_connect` |
| `scripts/mavlink_test_sender.py --drop-after 10 --drop-for 8` | Escenario de pérdida de enlace |
| `docker compose -f scripts/rtsp-test-server/docker-compose.yml up -d` | Servidor RTSP en `rtsp://127.0.0.1:18554/test` |
| `scripts/generate_mavlink_vectors.py` | Regenerar los vectores del contrato |

El generador de telemetría nunca ejecuta comandos: descarta lo que recibe y solo
responde a `PARAM_REQUEST_LIST` con un parámetro sintético, necesario porque DroneKit
no completa `connect()` hasta iniciar la descarga de parámetros.

## Configuración

Perfiles en `connection_profiles.json` (ver [arquitectura](../architecture/desktop.md#4-configuración-y-persistencia)).
`SAFEFLIGHT_CONFIG_DIR` y `SAFEFLIGHT_LOG_DIR` redirigen configuración y logs.

La [guía PowerShell para estudiantes](../operations/windows-student.md) distingue
el main público, la rama local multidrón, build, pruebas GUI y publicación.
