# Clonar, compilar y probar en Windows

Requisitos: Windows x64, Git y CPython 3.12 de Windows. La versión comprobada es
3.12.1. No usar el Python de WSL para generar el EXE. No se necesita conocer las
rutas del equipo donde se preparó la entrega.

## Obtener exactamente esta revisión

Desde una carpeta de trabajo:

```powershell
git clone --branch main https://github.com/Joowww/SafeFlightDesktop.git SafeFlightDesktop
Set-Location SafeFlightDesktop
git status --short
git rev-parse HEAD
```

La revisión integrada conserva el historial público e incorpora la consolidación local mediante commits nuevos. Comprobar el HEAD y el build-report: los bundles históricos conservan su revisión original. Véase [integración y recuperación](../INTEGRACION_HISTORIA_PUBLICA.md).

## Entorno e instalación

```powershell
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-build.txt -c requirements-windows-py312.lock.txt
& .\.venv\Scripts\python.exe -m pip check
& .\.venv\Scripts\python.exe App_flet.py --self-check
```

Las dependencias directas y transitivas quedan restringidas por el lock de Windows
Python 3.12, derivado del entorno previamente validado. Otros sistemas operativos
necesitan su propio conjunto de versiones. El cliente Flet y las bibliotecas de
vídeo se instalan como paquetes; el EXE debe generarse en Windows.

## Ejecutar desde fuente

```powershell
$env:SAFEFLIGHT_CONFIG_DIR = Join-Path $PWD 'build\student-config'
$env:SAFEFLIGHT_LOG_DIR = Join-Path $PWD 'build\student-logs'
& .\.venv\Scripts\python.exe -B .\App_flet.py --fleet
# Vista individual:
& .\.venv\Scripts\python.exe -B .\App_flet.py
```

La flota abre en MONITOR y no conecta ni autoriza automáticamente. No operar
hardware como parte de estas pruebas. Configuración y logs se escriben en los
directorios indicados; no hace falta recompilar para cambiar perfiles.

## Tests y compilación

El build completo ejecuta la batería normal y el self-check del paquete:

```powershell
& .\.venv\Scripts\python.exe build.py --target desktop
```

Para consolidar una revisión cuyo código de aplicación ya está validado, se puede
usar la selección dirigida siguiente y empaquetar sin repetir toda la batería:

```powershell
& .\.venv\Scripts\python.exe -m pytest tests/desktop/test_imports.py tests/desktop/test_app_paths.py tests/desktop/test_build_script.py tests/desktop/test_connection_profiles.py tests/desktop/test_video_status.py tests/fleet/test_adapter.py tests/fleet/test_video_lifecycle.py -q --junitxml=build/targeted-tests.xml
& .\.venv\Scripts\python.exe build.py --target desktop --skip-tests
```

Esta segunda variante mantiene `tests=skipped` y `validated=false` en el informe
del build: las pruebas dirigidas se documentan aparte. No equivale a volver a
ejecutar todas las regresiones. La prueba RTSP se omite si no hay servidor local
en 18554; RTP usa un generador H.264 de prueba local, sin cámara física.

Los artefactos se generan en `dist/artifacts/`, con informe y SHA-256. Se comprueba
PyAV/H.264, OpenCV, recursos, perfiles y dialectos MAVLink dentro del EXE. Los hashes
identifican los artefactos concretos; no se promete un binario idéntico byte a byte
entre fechas, rutas o máquinas distintas.

## Ejecutable y comprobación GUI sin MAVLink

```powershell
$exe = Join-Path $PWD 'dist\desktop\windows-x64\SafeFlightDesktop\SafeFlightDesktop.exe'
& $exe --self-check
& $exe
& $exe --fleet
```

Conservar toda la carpeta `SafeFlightDesktop`, incluido `_internal`. No mover solo
el EXE. Recursos y bibliotecas están dentro de esa distribución, y la configuración
queda fuera. Cerrar cada ventana antes de abrir la siguiente.

Para automatizar solo apertura, configuración y vídeos simulados, sin SITL ni
conexión MAVLink, instalar el controlador de pruebas y usar directorios nuevos:

```powershell
& .\.venv\Scripts\python.exe -m pip install pywinauto==0.6.9 -c requirements-windows-py312.lock.txt
& .\.venv\Scripts\python.exe tests\gui\desktop_single_windows_smoke.py --executable $exe --output build\gui-single
& .\.venv\Scripts\python.exe tests\gui\desktop_fleet_windows_smoke.py --executable $exe --output build\gui-fleet
```

El segundo smoke carga dos perfiles guardados, comprueba que ambos vídeos
simulados cambian, selecciona el segundo vehículo y verifica que las dos sesiones
siguen desconectadas y en MONITOR. No abre autorizaciones ni pulsa CONNECT.

## Alcance de vuelo y laboratorio

Hay vuelos históricos desde fuente y un informe de 25/25 comprobaciones desde el EXE fe42e35, identificado en la documentación de consolidación. No se atribuyen a esta nueva compilación. Sus smokes no sustituyen un vuelo ni acreditan seguridad física. La conexión con dos SITL requiere un laboratorio aislado,
binario ArduCopter, imagen Docker y parámetros acreditados por separado: no están
incluidos en el código o en el ZIP de fuente.

La [guía de laboratorio](multidrone-windows.md) describe identidades, puertos,
autorización y limpieza. No arrancar ni detener experimentos ajenos. Un SITL activo
en otro trabajo no pertenece automáticamente a esta demo.

## Procedencia y publicación

El inventario original se conserva intacto en
`provenance/initial-source-inventory.json`. Un ZIP de fuente actual lleva además
un `source-inventory.json` generado para la revisión empaquetada, sin mezclar los
dos alcances. Las evidencias históricas mantienen sus bytes, timestamps y hashes.

Build local, artefactos de GitHub Actions y Releases son etapas distintas. Esta
integración permite publicar main mediante fast-forward después de los controles autorizados; los artefactos locales y las pruebas manuales pendientes se informan por separado. No se crea una Release automáticamente.

## Paneles de fotografía y misión (incremento local)

La vista `App_flet.py --fleet` incorpora Fotografías virtuales y Misión del Supervisor. [Uso, contrato y prueba reproducible](../SUPERVISOR_MISSION_CONSUMER.md). Estos incrementos están validados localmente y requieren revisión antes de publicarse: clonar la main de GitHub aún recupera cd82787, no esta entrega local. El nuevo EXE debe identificarse por el commit de su build-report; los paquetes históricos no se sustituyen.
