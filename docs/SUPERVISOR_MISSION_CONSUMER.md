# Cámaras Flet y consumidor de misión del Supervisor

Paneles publicados en `d3d4d9f`, desarrollados sobre `cd82787`, continuando desde
`feature/virtual-nadir-camera` @ `f07acbd`. El incremento posterior de [intercambio periódico y entradas de cámara](SUPERVISOR_EXCHANGE_AND_CAMERA_INPUTS.md) es local, pendiente de publicación. El panel de cámaras
se incorporó primero en `4c440a7`; el consumidor y la prueba entre proyectos,
después en `f65fb42`. Las evidencias de los dos repositorios se consultan sin
modificar el TFG, sus políticas ni sus vuelos históricos.

[Resultados y capturas nativas](evaluation/camera-supervisor-integration-20261129/REPORT.md).

## Fotografías en Flet

Abrir `uv run safeflight --fleet` y elegir **Fotografías virtuales**. Introducir
la ruta completa a un `report.json` de `scripts/camera/virtual_camera_demo.py` y pulsar
**Cargar fotografías**. Para reproducir las dos imágenes conservadas:

```text
docs/evaluation/virtual-camera-20261129/orthophoto/report.json
```

Las tarjetas identifican vehículo/SYSID, clase HISTÓRICA/OFFLINE, origen de pose,
instante de observación y AGL. La atribución de ortofoto queda visible junto a la
imagen; **Metadatos** abre procedencia, hash y fuente AGL completos. Se comprueban
el hash de muestras del álbum, asociación con sidecars, huella, dimensiones PNG,
SHA-256 de imagen, rutas contenidas en el álbum e identidades únicas. El SYSID
debe coincidir con la configuración local; no se reconfigura para aceptar el
álbum. Un cambio de configuración invalida la foto incompatible y un álbum
rechazado elimina las imágenes anteriores de esta vista.

La AGL de estas imágenes es **sintética** (60 y 80 m), no una medición local. La
vista importa resultados finitos, no observa una cámara física ni crea una fuente
LIVE. El proveedor CLI externo sigue disponible y se valida por separado. No hay
captura automática desde una altitud relativa HOME o GPS; faltan fuente de terreno
o sensor, montaje y sincronización acreditados para conectar fotografías a SITL.

## Contrato real y procedencia

Se conserva `safeflight.supervisor-view/2` y el adaptador existente
`SupervisorFleetAdapter`. La extensión opcional `mission` es
`tfg.safeflight-mission/1`. No hay un protocolo de ejecución nuevo.

Referencia del TFG: `ec3e16d908b679bcbc74d629e8e566c4c17dea4c`:

- Documento original: `docs/contracts/safeflight-mission-v1.md`, conservado sin
  editar en [la copia de referencia](contracts/safeflight-mission-v1.reference.md).
  Sus afirmaciones sobre un consumidor todavía pendiente describen aquel origen;
  la implementación de SafeFlight de esta revisión está descrita aquí.
- Productor y lector de referencia: `multiagent/supervisor/safeflight_mission.py`,
  SHA-256 `c3a6b096ed7891d8082f1a03d2fdf1f249c717d1aa3295485b9bbfe63dc212ac`.
- Fixtures originales: `tests/contract_fixtures/safeflight_mission_v1/`, con
  `index.json`, `SHA256SUMS` y el pin `SOURCE.json`. Diez casos, cinco aceptados
  y cinco rechazados, con etiquetas y bytes originales intactos.

`src/safeflight/supervisor/mission.py` reutiliza solo el lector, sus constantes y la
agregación de estados. No incorpora el productor, ejecutores o módulos de
autorización del TFG. Añade límites de lectura/tipos para la presentación,
rechazo de propiedades JSON duplicadas y preservación de la separación con
telemetría local. `SupervisorFleetAdapter.ingest` valida el documento entero
antes de sustituir su vista externa. Las vistas sin `mission` siguen siendo
compatibles; una extensión desconocida o inválida no se ignora silenciosamente.

## Cargar y leer una misión

En Flet, elegir **Misión del Supervisor**, introducir un archivo y pulsar
**Cargar estado TFG (solo lectura)**. Se presentan:

- misión/ejecución, versión y hashes de manifiesto/planes;
- drones y rover, alias original, SYSID y origen RUN_BINDING/FLEET_DECLARATION;
- estados acreditados **según el productor** y sus `state_basis`;
- autorización externa, firma declarada, vencimiento, problemas y retenciones;
- resultado de verificación declarado y timeline original, desplazable.

Una discrepancia entre SYSID externo y local se muestra como conflicto, sin
modificar el registro local. El rover externo no se añade al selector operativo.
La fuente con un registro de ejecución se etiqueta HISTÓRICA; planificación y
fixtures de formato, OFFLINE. Esta versión del contrato no acredita un origen
vivo, así que ninguna fuente se presenta como LIVE, ni siquiera si es REAL_SITL
y tiene un timestamp reciente. La obsolescencia se marca a los cinco segundos.

El timestamp es la última evidencia, no el instante de exportación ni el mtime del
archivo. Reexportar lo mismo no refresca el dato: la segunda importación se
rechaza. También se rechazan snapshots anteriores o de una ejecución ya
reemplazada. Ante un documento inválido queda un rechazo visible y se conserva
identificada la última vista válida.

El archivo no transporta una autorización operativa. VERIFIED y
ACCEPTED_BY_RECORDED_RUN son afirmaciones históricas del productor, no permisos
de CommandGuard. SafeFlight valida forma/coherencia; no autentica al emisor ni
reverifica allí las trazas originales del vuelo. El exportador real sí vuelve
a comprobarlas antes de producir el histórico que se usa en la demostración.

## Demostración real entre procesos

El productor existente del TFG exporta primero PLANNED. El test nativo abre
SafeFlight y lo carga; solo después de esa representación un marcador de prueba
solicita al coordinador exportar el COMPLETED histórico. SafeFlight lo carga,
muestra los tres vehículos y los eventos, y rechaza un inválido y un duplicado.
El marcador es del test: la aplicación solo lee los archivos seleccionados.

Desde WSL y esta raíz de SafeFlight, con CPython/Flet de Windows ya instalado:

```bash
python3 tests/gui/supervisor_file_interop.py \
  --tfg-root /ruta/Agentic_Drone_Mission_Control \
  --windows-python /mnt/c/ruta/al/entorno/Scripts/python.exe \
  --output /ruta/validacion/nueva \
  --exchange /ruta/intercambio/nueva
```

Los directorios deben ser nuevos y estar fuera del TFG. El coordinador exige el
hash del productor revisado y ejecuta únicamente su subcomando `export`, con
`PYTHONDONTWRITEBYTECODE=1` y `-B`. No inicia simuladores, vehículos ni el ejecutor.
Los argumentos de misión/run/approvals se pueden indicar explícitamente; por
defecto apuntan al vuelo histórico de agentes del 28/11/2026 incluido en el TFG.
No se regenera ningún fixture en el repositorio productor.

Reproducción manual, desde la raíz del TFG:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m multiagent.supervisor.safeflight_mission export \
  --mission evaluation/first_agent_sitl_review_20261128/proposal/real-sitl-mission \
  --out /ruta/intercambio/planned.json
# Cargar planned.json en SafeFlight antes de continuar:
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m multiagent.supervisor.safeflight_mission export \
  --mission evaluation/first_agent_sitl_review_20261128/proposal/real-sitl-mission \
  --run evaluation/first_agent_sitl_flight_20261128/runs/SUP-20261128T143626Z-cfd65e71bf__EXE-240672bc97e8 \
  --approvals evaluation/first_agent_sitl_flight_20261128/approvals \
  --out /ruta/intercambio/completed.json
```

Los JSON exportados son compactos y los fixtures están indentados: su contenido
es igual, pero los bytes y hashes de archivo son distintos. Se conservan ambos
originales y se registran ambos hashes, sin normalizarlos para aparentar igualdad.

## Pruebas y límites

Los endpoints de vehículo del test GUI son dos sockets TCP efímeros propios,
distintos de los simuladores activos. Sus contadores registraron cero conexiones
y cero bytes durante las importaciones. También permanecieron intactos el hash de
configuración, selección, identidades/UUID, trayectorias y guardas locales.
Los tests de modelo prohíben llamadas a conectar, seleccionar, configurar,
autorizar o solicitar comandos; los controles Flet reales conservan
`disabled=True` con el guard en MONITOR tras importar APPROVED o COMPLETED.

Windows UIA informa `IsEnabled=True` en estos botones Flutter incluso antes de
importar, aunque sus propiedades Flet estén deshabilitadas y se muestren grises.
Se conserva esa observación, no se usa como prueba de autorización y se contrasta
con las propiedades Flet, guardas y tráfico. Las capturas exigen que la ventana
correcta mantenga el foco antes y después de capturar.

Los estados COMPLETED y los 16 eventos pertenecen al vuelo histórico acreditado,
no a una ejecución nueva. El contrato informa expresamente que el rover depende
del registro y todavía carece de un contrato independiente de finalización.
La verificación posterior no se presenta como realizada antes del vuelo.

Una actualización futura puede reutilizar `read_snapshot_file` e `ingest` con
escritura atómica y el mismo control de versiones/duplicados, programando la
actualización en el hilo de UI. No se implementó polling automático, un bus ni una
suscripción. El transporte por sí solo no demostraría frescura/origen LIVE.
