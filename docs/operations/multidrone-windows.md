# Ejecución de SafeFlight multidrón en Windows

Rama de desarrollo: `feature/desktop-multidrone-stabilization`, base Desktop SITL `1e6e9b7`.

## Abrir desde código en Windows

Desde un clon local, con Python **3.12** de Windows:

```powershell
Set-Location C:\Projects\SafeFlightDesktop
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:SAFEFLIGHT_CONFIG_DIR = Join-Path $PWD 'build\fleet-config'
$env:SAFEFLIGHT_LOG_DIR = Join-Path $PWD 'build\fleet-logs'
& .\.venv\Scripts\python.exe -B .\App_flet.py --fleet
```

`C:\Projects\SafeFlightDesktop` es un ejemplo; sustituirlo por el clon local.
Para reutilizar un entorno comprobado, asignar `$python` a su `python.exe` y
`$repo` al directorio del código que se quiera ejecutar. No requiere activar
el entorno ni cambiar otros checkouts.

Para la vista individual: `python App_flet.py` sin `--fleet`. Un ejecutable
empaquetado con `build.py --target desktop` admite el mismo argumento `--fleet`.
La validación histórica de botones corresponde a ejecución desde código;
no acredita por sí sola el ejecutable empaquetado.

La flota empieza en monitorización y no conecta ni autoriza automáticamente. Los valores iniciales son:

| Identidad estable | SYSID esperado | Transporte | Destino | Vídeo |
|---|---:|---|---|---|
| drone_01 | 1 | TCP | 127.0.0.1:15760 | sim:drone_01 |
| drone_02 | 2 | TCP | 127.0.0.1:15761 | sim:drone_02 |

Seleccionar un vehículo cambia los controles y la configuración editable, no la supervisión del otro. Para editar transporte/IP/puertos/SYSID/vídeo hay que desconectar ese vehículo; guardar persiste su configuración y rutas. `Añadir vehículo` amplía el registro. El modo actual solo admite simuladores locales verificados.

## Primera prueba: emisores sintéticos, sin ejecutar vuelo

Desde WSL, en el worktree, preparar un entorno local si hace falta:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt pytest
.venv/bin/python scripts/fleet_synthetic.py
```

En otro terminal Windows o WSL:

```text
python scripts/fleet_ui.py --synthetic --config build/fleet-ui-config
```

Los emisores usan UDP remoto 15860/15861 y sockets locales 15870/15871. Son datos fijos identificados como sintéticos. Reciben y registran los comandos, **no los ejecutan ni reenvían**. En WSL con una red que no comparta loopback con Windows, ejecutar emisor e interfaz en el mismo sistema operativo.

Conectar cada dron desde su selección. Deben verse dos marcadores, dos vídeos `SIMULADO` y estados separados. Dibujar dos rutas o introducir líneas `lat, lon, alt` distintas y pulsar `Asignar trayectoria`. El diálogo exige cinco confirmaciones y el SYSID correcto. Estos emisores no son una prueba de movimiento real ni de cámaras.

Para automatizar las pruebas de lógica y sockets:

```bash
PYTHONPATH=. .venv/bin/python -m pytest tests/fleet tests/desktop -q
```

La prueba web real de controles/capturas necesita dependencias de desarrollo y ambos servicios de prueba encendidos:

```bash
.venv/bin/python -m pip install flet-web==1.1.4 fastapi==0.135.1 playwright
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/fleet_ui.py --web --synthetic --config build/fleet-ui-config
# En otro terminal:
.venv/bin/python tests/gui/desktop_fleet_validation.py
```

## Demostración reproducible: dos ArduCopter SITL

Requisitos de este equipo: Docker Desktop disponible, imagen local `tfg/safeflight-sitl-base:2026-11-26`, binario ArduCopter SITL ya construido y sus parámetros por defecto. El script no construye ArduPilot ni modifica su workspace. Detener primero otros experimentos de vuelo y resolver permisos pendientes. No conectar Cube Orange, Raspberry, radio o puertos serie para esta demostración.

En WSL:

```powershell
# Sustituir /ruta/al/clon por el clon WSL preparado para SITL.
wsl.exe -d Ubuntu --cd /ruta/al/clon .venv/bin/python scripts/fleet_sitl.py start --reuse-config
```

`--reuse-config` utiliza los archivos validados que ya existen en `build/fleet-sitl`, sin reescribir parámetros ni failsafes. Falla si no existen o el binario cambió. Sus hashes se verifican antes y después. El arranque sin esta opción es el preparador inicial del laboratorio, que no se utilizó en la validación final.

El script rechaza otros contenedores de experimentos de vuelo activos y puertos ocupados. Con `--reuse-config` conserva la copia de binario/parámetros de `build/fleet-sitl` y crea dos contenedores etiquetados propios, con redes distintas sin enmascaramiento IP saliente, sin dispositivos, sin privilegios y sin MAVProxy. Publica exclusivamente TCP `127.0.0.1:15760/15761`. Guarda IDs de contenedor, hash de binario/imagen y publicación de puertos en `build/fleet-sitl/isolation.json`. Las redes no son redes Docker `--internal`: en este Docker Desktop ese modo anuló la publicación de puertos, por lo que se utiliza un bridge independiente sin NAT saliente para cada simulador.

Elegir **una** de las dos formas siguientes en cada ejecución; no conectar la ventana y el validador al mismo puerto durante el vuelo.

1. **Demostración automática de modelos usados por la UI**, en WSL:

   ```bash
   .venv/bin/python scripts/fleet_sitl_validate.py
   ```

   Comprueba el manifiesto y el kernel/transporte, identidad y procedencia SITL, pre-arm y failsafe; luego ejecuta GUIDED → ARM → TAKEOFF simultáneos (3/4 m), dos rutas de tres puntos, LAND/RTL independientes, desarmado y un segundo vuelo con pérdida individual de enlace. El simulador afectado recupera mediante su failsafe GCS. Resultado en `build/fleet-sitl/validation.json` y logs JSONL separados. No ejecuta AUTO ni importa `.plan`.

2. **Demostración interactiva**: arrancar `python App_flet.py --fleet` o `python scripts/fleet_ui.py --config build/fleet-interactive-config`. Conectar Dron 1 y Dron 2. Esperar a procedencia/pre-arm/failsafe válidos, abrir y confirmar la autorización de cada uno escribiendo su SYSID. TAKEOFF no inicia la ruta automáticamente: asignarla y pulsar `Ejecutar GUIDED` en cada selección. Se supervisan ambas aunque solo una tenga control manual seleccionado. LAND y RTL se aplican al vehículo capturado al pulsar el botón.

   Si se revocó o cerró la vista en vuelo, abrir `Autorizar SITL` ofrece una autorización restringida a recuperación LAND/RTL. No vuelve a autorizar navegación en vuelo automáticamente.

## Repetir el E2E completo con botones Windows

Con los dos SITL anteriores encendidos y ninguna otra ventana de flota abierta, en PowerShell (las variables `$repo` y `$python` del bloque inicial):

```powershell
& $python -B (Join-Path $repo 'tests\gui\desktop_fleet_windows_e2e.py')
```

Requiere pywinauto, disponible en el entorno comprobado. El runner acredita el aislamiento antes de abrir `App_flet.py --fleet`, crea su configuración propia, pulsa controles nativos y guarda capturas, informe y telemetría por dron en `docs/evaluation/multidrone-windows-e2e/<campaña>`. No deben estar abiertos a la vez el validador por modelos y la ventana sobre los mismos puertos.

Para comprobar solo conexión/edición, sin autorización ni vuelo:

```powershell
& $python -B (Join-Path $repo 'tests\gui\desktop_fleet_windows_e2e.py') --prepare-only
```

La prueba incluye GUIDED, ARM y TAKEOFF como botones separados; dos trayectorias, cambio de selección, cierre bloqueado con ambos armados, recuperación explícita, LAND/DISARM de Dron 1, desconexión individual sin perder Dron 2 y RTL/DISARM de Dron 2. Cerrar la ventana mientras hay un dron armado conserva el host y enlaces y revoca sesiones; autorizar recuperación permite solo LAND/RTL.

## Cierre

Esperar a que ambos simuladores estén desarmados. Cerrar interfaz y emisores sintéticos con sus controles normales/Ctrl+C. Detener solo los recursos etiquetados de esta demostración:

```bash
.venv/bin/python scripts/fleet_sitl.py stop
```

El comando no detiene contenedores ajenos. Los directorios de evidencias se conservan. No hay push ni merge como parte de este procedimiento.

## Evidencias y alcance

- [Revisión del original](../evaluation/multidrone/review-original.md).
- [Arquitectura, encaminamiento, recuperación y límites](../architecture/multidrone.md).
- [Resultados registrados](../evaluation/multidrone/README.md).

El [E2E final desde botones Windows](../evaluation/multidrone-windows-e2e/README.md) completó 22/22 comprobaciones con ambos DISARM confirmados. No se afirma control físico multidrón, dos cámaras reales ni una misión AUTO ejecutada. Los failsafes se conservaron sin modificaciones.
