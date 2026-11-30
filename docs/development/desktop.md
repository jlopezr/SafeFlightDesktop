# Desarrollo de SafeFlight

## Requisitos

* [uv](https://docs.astral.sh/uv/getting-started/installation/). Instala Python 3.14
  (`.python-version`) y las versiones exactas de `uv.lock`; no hace falta instalar Python aparte.
* Windows 10/11, macOS 14+ o Linux x64 con GTK 3 (Ubuntu 22.04+).
* Linux: `sudo apt install libgl1 libgles2 libegl1 libglib2.0-0 libgtk-3-0 libmpv2 libsecret-1-0 libgstreamer1.0-0 libgstreamer-plugins-base1.0-0` (cliente Flet y su reproductor de vídeo).

## Entorno

```bash
uv sync                          # .venv con la app y los grupos dev (pytest, Ruff) y build (PyInstaller)
uv sync --group web              # además flet-web, para el modo web sin Docker
```

`pyproject.toml` declara las dependencias de la app y los grupos (`dev`, `build`,
`web`, `web-tests`, `plots`, `console`, `gui-windows`, `camera`); `uv.lock` fija todas las versiones
para Windows, macOS y Linux. Para cambiar una versión: editar `pyproject.toml`,
`uv lock` y `uv sync`, y subir `pyproject.toml` y `uv.lock` juntos.

## Ejecutar desde código

```bash
uv run safeflight               # interfaz individual
uv run safeflight --fleet       # flota SITL, sin conexión/autorización automática
uv run safeflight --self-check  # verificación sin interfaz (JSON + código de salida)
```

En inglés: `SAFEFLIGHT_LANG=en uv run safeflight` (ver [Idiomas](#idiomas-español-e-inglés)).

## Modo web (Docker)

La misma `src/safeflight/app.py` servida al navegador (Flet web), sin vista de flota:

```bash
docker compose up -d --build     # http://localhost:8550 (compose.yaml de la raíz → docker/safeflight-web/)
```

* **Una sola pestaña.** El enlace MAVLink y el vídeo son globales del proceso: la primera
  pestaña ocupa la interfaz y las demás ven «SafeFlight ya está abierto» con *Reintentar*
  (`src/safeflight/config/single_session.py`). Cerrar o recargar la pestaña libera la sesión.
* Puertos: 8550/tcp (web) y 14560/udp (MAVLink); el vídeo se pide por RTSP. `.env` opcional
  con `SIM_CONN_STR` / `REAL_CONN_STR`.
* Los perfiles se guardan dentro del contenedor y se pierden al recrearlo.
* La imagen instala con `uv sync --locked` la app y el grupo `web` (`flet-web`); el paquete de escritorio no lo incluye.

## Compilar

```bash
uv run python build.py           # pruebas + paquete + smoke test + informe
```

El resumen final muestra la ruta del artefacto en `dist/artifacts/` y si el paquete
está `validated`.

## Pruebas

```bash
uv run pytest                    # tests/desktop, tests/fleet y tests/camera
uv run pytest -m "not integration"      # sin sockets locales
```

## Lint, formato y tipos

```bash
uv run ruff check .              # lint
uv run ruff check . --fix        # aplicar las correcciones seguras
uv run ruff format .             # formatear
uv run ruff format --check .     # comprobar el formato sin tocar ficheros
uv run ruff check . --watch      # lint continuo mientras se edita
uv run pyright                   # comprobación de tipos (motor de Pylance)
```

Una sola configuración, en `pyproject.toml` (`[tool.ruff]`): la usan la terminal,
la CI (`.github/workflows/lint.yml`, que falla ante avisos, código sin formatear o
`uv.lock` desactualizado) y VS Code. En VS Code, instalar la extensión recomendada
(`charliermarsh.ruff`, en `.vscode/extensions.json`) y elegir el intérprete de
`.venv`: `.vscode/settings.json` formatea y ordena los imports al guardar con el
Ruff del entorno (en *Output → Ruff* debe salir el ejecutable de `.venv`, no el
integrado). Los Markdown no se formatean: `docs/contracts` y `shared/protocols`
son referencias congeladas con hash.

Pyright usa `pyrightconfig.json`, que también lee Pylance en VS Code; analiza
`src/safeflight` y excluye los binarios, pruebas y herramientas. Así el diagnóstico
mostrado por el editor se puede reproducir con `uv run pyright` y se publica en la
CI. Durante la adopción inicial es informativo en CI: Flet y DroneKit tienen una
superficie dinámica todavía sin anotaciones. Los errores nuevos deben corregirse o
anotarse antes de convertir esta comprobación en obligatoria.

Las excepciones van en la línea, con la regla (`# noqa: E402`), y solo si el código
es intencionado. El formateo masivo está en `.git-blame-ignore-revs`; para que
`git blame` lo salte: `git config blame.ignoreRevsFile .git-blame-ignore-revs`.

| Fichero | Cubre |
|---|---|
| `test_app_paths.py` | Directorios por SO |
| `test_connection_profiles.py` | Validación, persistencia, corrupción, migración, edición |
| `test_mavlink_vectors.py` | Contrato MAVLink compartido con Android |
| `test_mavlink_link_integration.py` | DroneKit conectado con la cadena de un perfil; pérdida y recuperación |
| `test_video_status.py` | Estado del vídeo y decisiones de reconexión del reproductor nativo |
| `test_imports.py` | Importación de módulos y `--self-check` |

## Vídeo en la app real (macOS)

```bash
uv run pytest tests/ui_video                       # ≈1 min; abre ventanas, no tocar
```

Fuera del `pytest` normal porque necesita pantalla y Docker. Arranca el servidor RTSP
de prueba si no está en marcha y ejecuta la app real, cada escenario en su proceso:

| Escenario | Qué comprueba |
|---|---|
| `single` | Vista principal: vídeo en directo, intercambio mapa/vídeo sin reiniciar el reproductor, fuente rechazada, sin vídeo, caída y vuelta del servidor |
| `fleet` | Flota: cambios RTSP ↔ simulado en las dos tarjetas (la imagen simulada vuelve a verse tras RTSP) y caída del servidor |
| `flet_quirks` | Comportamiento de `flet_video` del que depende el diseño de `src/safeflight/ui/live_video.py`; solo exige que un reproductor funcione y anota el resto en `result.json`. Pasarlo al subir de versión de Flet |

Cada paso espera el estado previsto con un plazo. Las capturas son solo de la ventana de la
app y se comprueban por color (el magenta del patrón de prueba, el morado del vídeo simulado
de drone_02). Falla también si el cliente Flet deja un informe de cierre inesperado en
`~/Library/Logs/DiagnosticReports`. Resultados y capturas en `build/ui-video/<fecha>/`.
La ventana se mantiene siempre encima y, si alguien la minimiza, la prueba la restaura: macOS deja de redibujar una ventana tapada o minimizada y Flutter
no pinta el vídeo ni crea reproductores.

## Validación de la interfaz (Windows)

```bash
uv sync --group gui-windows                      # pywinauto, solo para esta validación
docker compose -f docker/rtsp-test-server/compose.yaml up -d
uv run python build.py                           # genera el ejecutable a validar
uv run python tests/gui/desktop_gui_validation.py   # ≈3 min; toma el foco del teclado
```

Recorre 12 pasos sobre el ejecutable empaquetado (crear/duplicar/seleccionar perfiles,
persistencia, CONNECT, vídeo RTSP en la ventana, pérdida de heartbeat, cierre y logs)
y deja `build/gui-evidence/report.json` con capturas. Método: [ADR-0009](../adr/ADR-0009-gui-validation-method.md).

## Herramientas de prueba sin hardware

| Herramienta | Uso |
|---|---|
| `scripts/mavlink/mavlink_test_sender.py --target 127.0.0.1:14560` | Telemetría ArduCopter sintética hacia el perfil SITL |
| `scripts/mavlink/mavlink_test_sender.py --serve 14551` | Modo servidor para clientes `udp_connect` |
| `scripts/mavlink/mavlink_test_sender.py --drop-after 10 --drop-for 8` | Escenario de pérdida de enlace |
| `docker compose -f docker/rtsp-test-server/compose.yaml up -d` | Servidor RTSP en `rtsp://127.0.0.1:18554/test` |
| `scripts/mavlink/generate_mavlink_vectors.py` | Regenerar los vectores del contrato |

El generador de telemetría nunca ejecuta comandos: descarta lo que recibe y solo
responde a `PARAM_REQUEST_LIST` con un parámetro sintético, necesario porque DroneKit
no completa `connect()` hasta iniciar la descarga de parámetros.

## Configuración

Perfiles en `connection_profiles.json` (ver [arquitectura](../architecture/desktop.md#4-configuración-y-persistencia)).
`SAFEFLIGHT_CONFIG_DIR` y `SAFEFLIGHT_LOG_DIR` redirigen configuración y logs.

La [guía PowerShell para estudiantes](../operations/windows-student.md) distingue
el main público, la rama local multidrón, build, pruebas GUI y publicación.

## Idiomas (español e inglés)

La interfaz está escrita en español y traducida al inglés. El texto en español es
la clave: en el código se escribe `t("Despegar")` o, con valores,
`t("Altura {alt:.1f} m", alt=alt)` (`safeflight.i18n`). Las traducciones están en
`src/safeflight/locales/en.toml`, una línea por texto:

```toml
"Revocar" = "Revoke"
"Motivo: {reason}" = "Reason: {reason}"
```

- **Idioma:** `SAFEFLIGHT_LANG=es|en`; si no está, el del sistema (español, catalán,
  gallego y euskera → español; cualquier otro → inglés). Se elige al arrancar.
- **Texto nuevo o modificado:** envolverlo en `t()` y añadir su línea a `en.toml`.
  `tests/desktop/test_i18n.py` falla si falta una traducción, si sobra una que ya
  no se usa o si una traducción pierde algún `{campo}`.
- **Valores que se guardan o comparan** (p. ej. la clasificación `HISTÓRICA`): se
  marcan con `N_()` y se traducen solo al mostrarlos, con `t(valor)`.
- **Sin traducir:** los mensajes de consola y de los logs (`print`, auditoría), los
  modos y mensajes de ArduPilot (GUIDED, RTL, HEARTBEAT…) y los identificadores de
  los contratos.
- **Pruebas:** el `conftest.py` de la raíz fija el español, porque los tests comparan
  los textos originales.

## Consola de vuelo SITL

```bash
uv sync --group console
uv run python scripts/sitl/console_flight.py --connect udpin:0.0.0.0:14560
```

Para probar sin la interfaz contra un ArduCopter SITL. Solo autoriza una sesión si el
enlace demuestra un SITL (la misma comprobación y la misma lista que el diálogo de la
app, más el SYSID escrito); con cualquier otro vehículo se queda en monitorización.
Menú: despegar, control por teclado (flechas, A/D giro, W/S altura, ESC sale y el
vehículo mantiene la posición), LAND, RTL, estado y revocar. pynput lee el teclado de
todo el sistema mientras el modo teclado está activo; en macOS la terminal necesita
permiso de Accesibilidad. En Linux, pynput usa `evdev`, que se compila al instalarse
(gcc y cabeceras del kernel).
