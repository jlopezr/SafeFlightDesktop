# SafeFlight

Aplicación de escritorio para supervisar vehículos ArduPilot y ejecutar recorridos **GUIDED en SITL local**, con vistas individual y de flota, mapa, telemetría, vídeo y controles protegidos. Incluye una línea Android independiente de monitorización, con órdenes físicas bloqueadas.

La fuente Windows de referencia está en `C:\Users\joelm\Development\SafeFlightDesktop\candidate`, rama local `main` tras la consolidación. El directorio padre, los clones de compilación y los EXE no son fuentes alternativas de desarrollo. main parte del historial público e incorpora selectivamente el multidrón y las correcciones visuales de la consolidación local `828a8bc`. Las referencias originales se conservan para recuperación; no se unen ni reescriben las dos historias independientes.

## Inicio

Requisitos: Git y [uv](https://docs.astral.sh/uv/getting-started/installation/)
(Windows: `winget install astral-sh.uv`; macOS: `brew install uv`). uv instala
Python 3.14 (fijado en `.python-version`) y las versiones exactas de `uv.lock`
en `.venv`; no hace falta instalar Python aparte. Los mismos comandos sirven en
Windows, macOS y Linux:

```powershell
Set-Location C:\Users\joelm\Development\SafeFlightDesktop\candidate
git switch main
uv sync                                  # Python 3.14 + dependencias (grupos dev y build)
uv run safeflight --self-check
uv run safeflight
# Cerrar la ventana individual antes de abrir flota:
uv run safeflight --fleet
```

La interfaz está en español e inglés: sigue el idioma del sistema, o `SAFEFLIGHT_LANG=en` / `es` ([detalles](docs/development/desktop.md#idiomas-español-e-inglés)).

Dependencias en [`pyproject.toml`](pyproject.toml): las de la aplicación y grupos
opcionales (`uv sync --group <grupo>`):

| Grupo | Para qué | Por defecto |
|---|---|---|
| `dev` | pytest | sí |
| `build` | PyInstaller (`build.py`) | sí |
| `web` | `flet-web`, cliente del navegador (Docker y modo web) | no |
| `web-tests` | Playwright para las pruebas web (junto con `web`) | no |
| `plots` | matplotlib para las gráficas de evidencias | no |
| `console` | pynput para la consola de vuelo SITL (`scripts/sitl/console_flight.py`) | no |
| `gui-windows` | pywinauto para `tests/gui/` (solo Windows) | no |
| `camera` | Motor externo de fotografía nadir, en su propio entorno ([guía](docs/VIRTUAL_NADIR_CAMERA.md)) | no |

Python 3.14 con Flet 1.1.4 está comprobado en macOS (tests, app, paquete y
web en Docker); en Windows queda pendiente de comprobar.

La apertura no conecta ni autoriza automáticamente. Las instrucciones para CONNECT, laboratorio y órdenes de vuelo están diferenciadas en los manuales. No ejecutar demostraciones de control contra hardware físico.

## Documentación principal

| Documento | Contenido |
|---|---|
| [Guía completa](docs/GUIA_COMPLETA_SAFEFLIGHT.md) | Objetivo, arquitectura, interfaz, comunicaciones, mapa, misiones, telemetría y vídeo |
| [Inventario técnico](docs/INVENTARIO_TECNICO.md) | Módulos, dependencias, entradas/salidas, interfaces y ejecución |
| [Manual Windows](docs/MANUAL_WINDOWS.md) | Instalación, configuración, logs, tests, EXE y diagnóstico |
| [Manual multidrón](docs/MANUAL_MULTIDRON.md) | Dos SITL, identidades/puertos, selección, GUIDED, recuperación y aislamiento |
| [Integración Agentic Mission Control](docs/INTEGRACION_AGENTIC_MISSION_CONTROL.md) | Snapshot v2 existente de solo lectura y contratos pendientes |
| [Cámaras virtuales y agricultura](docs/CAMARAS_VIRTUALES_Y_AGRICULTURA.md) | Inspección de nadir-cam, límites y adaptador mínimo propuesto |
| [Estado final y roadmap](docs/ESTADO_FINAL_Y_ROADMAP.md) | Matriz de implementación/pruebas/evidencias y prioridades académicas |
| [Consolidación](docs/CONSOLIDACION_REPOSITORIO.md) | Git, copias, builds, hashes, tests, remoto y recuperación |

## Alcance probado

- Vistas Windows individual y flota, iconos nativos y paneles; [evidencias de consolidación](docs/evaluation/consolidation-20261129/README.md).
- Sesiones/UUID, SYSID/COMPID y peers independientes; pruebas Python de TCP/UDP, reconexión, autorización y rechazo de órdenes cruzadas.
- [E2E histórico desde fuente](docs/evaluation/multidrone-windows-e2e/README.md) y [estabilización](docs/evaluation/multidrone-stabilization/README.md); vuelo histórico 25/25 desde EXE fe42e35 localizado y vinculado a su hash. No se atribuye al EXE visual posterior ni a un vuelo nuevo.
- Código/construcción Windows, importación `.plan` y recibos/resultados SITL. Importar y visualizar no equivale a subir una misión AUTO.

Sin validación física nueva, AUTO acreditado, dos cámaras físicas, cobertura agrícola medida. Los dos vídeos sintéticos de prueba están marcados SIMULADO. La integración de agentes es un archivo de estado de solo lectura, sin autoridad de vuelo.

## Fotografías virtuales experimentales

Esta rama incorpora un proveedor de fotografías con motor externo fijado y dos vehículos independientes. La [guía de cámara](docs/VIRTUAL_NADIR_CAMERA.md) permite reproducir la cuadrícula offline, el WMS IGN y el replay con hash. [Imágenes, galerías y metadatos](docs/evaluation/virtual-camera-20261129/REPORT.md). Las poses son sintéticas o replay; las imágenes del IGN son vistas derivadas de ortofoto, no una cámara física ni un vuelo nuevo. La vista de flota incluye un panel de fotografías importadas y un consumidor de misión del Supervisor en solo lectura. [Guía y prueba entre proyectos](docs/SUPERVISOR_MISSION_CONSUMER.md). El código de estos paneles se publicó en `d3d4d9f`; los binarios históricos conservan su commit. El [lector periódico de current.json y preparación de telemetría de cámara](docs/SUPERVISOR_EXCHANGE_AND_CAMERA_INPUTS.md) se amplía con el [replay visual de tres vehículos](docs/REPLAY_OBSERVATION_VIEW.md): dos instancias independientes para misión y observation.json, mapa/trazas, telemetría y reloj original. REPLAY sigue separado de LIVE y de las fotos sintéticas. La corrección geométrica superó los runners reales de Windows, Linux, macOS ARM e Intel en la [validación nativa](https://github.com/Joowww/SafeFlightDesktop/actions/runs/46387678497); cada build identifica su propio commit.

## Tests y empaquetado

```powershell
uv run pytest -q
uv run ruff check . && uv run ruff format --check .   # lint y formato (Ruff)
uv run pyright                                    # tipos: mismo motor que Pylance
uv run python build.py --target desktop
```

Lint, formato y configuración de VS Code: [docs/development/desktop.md](docs/development/desktop.md#lint-y-formato-ruff).

La publicación anterior cd82787 obtuvo 384 pruebas correctas y una RTSP omitida. La versión d3d4d9f se compiló con 509 correctas y nueve omitidas en Windows, y 96 tests de cámara Linux. La campaña de cámara inicial obtuvo 451 correctas y nueve omitidas en Windows. La incorporación posterior de paneles añade pruebas de álbum/misión/controles; sus [evidencias actuales](docs/evaluation/camera-supervisor-integration-20261129/REPORT.md) distinguen 96 tests de cámara Linux, los focalizados Windows y la regresión/build final de cada commit. Revisar los resultados del build propio. El paquete está en `dist/desktop/windows-x64/SafeFlight`, con ZIP/reporte en `dist/artifacts`. El informe conserva el commit y hashes de **esa** compilación. Conservar `_internal`; no redistribuir solo el EXE. Un EXE histórico no se convierte en un build del HEAD actual al cambiar de rama.

## Android y documentación histórica

`android/`: Kotlin/Compose/Media3, minSdk26; código, vectores compartidos, build y emulador API36 históricos. APK/hardware MK32 deben verificarse por separado; la instalación en SIYI MK32 permanece pendiente. No se incorpora aquí otro desarrollo Android. [Desarrollo Android](docs/development/android.md), [despliegue MK32](docs/deployment/mk32.md), [contratos compartidos](shared/README.md).

Las guías anteriores de [arquitectura](docs/architecture/overview.md), [ADR](docs/adr/) y [validación](docs/evaluation/validation-matrix.md) conservan el contexto de sus revisiones; la guía completa y el roadmap anteriores son la referencia actual.

Repositorio oficial: [Joowww/SafeFlightDesktop](https://github.com/Joowww/SafeFlightDesktop). La [matriz de integración y recuperación](docs/INTEGRACION_HISTORIA_PUBLICA.md) documenta la incorporación sobre `4470f0d`, los archivos conservados y los controles previos al push. Las pruebas históricas no se convierten en pruebas nuevas al integrar. La validación gráfica manual del EXE definitivo sigue pendiente; el commit de cada artefacto se comprueba en su build-report.
