# Fotografías virtuales bajo demanda

Proveedor y panel publicados en `d3d4d9f`, manteniendo sus evidencias experimentales. El proveedor
`src/safeflight/camera/virtual_camera.py` ejecuta el script externo fijado de nadir-cam y entrega
PNG más JSON. No importa Flet, DroneKit ni pymavlink. La demostración genera dos
capturas independientes y una galería HTML local; la vista de flota contiene un panel de importación de fotografías, descrito en
[la guía de paneles y misión](SUPERVISOR_MISSION_CONSUMER.md). No hay streaming, conexión de vehículos,
órdenes de vuelo. Cada binario debe identificarse por su build-report; los ejecutables históricos cd82787 no incluyen estos paneles. La [preparación nueva de entradas SITL](SUPERVISOR_EXCHANGE_AND_CAMERA_INPUTS.md) conserva AGL desconocida y no genera fotos desde datos sin referencia.

[Resultados, imágenes y metadatos](evaluation/virtual-camera-20261129/REPORT.md).

## Motor externo y dependencias

Se inspeccionó [nadir-cam](https://github.com/jlopezr/nadir-cam), commit
`f814059d8dabe4ffa02aedc064b3b6b50d924754`. La entrada real es `nadir_cam.py`;
el nombre nadir_cam_rpy.py del README no existe en ese árbol. Su SHA-256 debe ser
`c8e5183efc92ed58085dfaf8ec96bc63dd129725561f9e174bd84d4120609853`.
Cada captura comprueba ese hash, también antes de reutilizar caché.

El árbol inspeccionado no incluye LICENSE/COPYING. Su código no se copia ni se
redistribuye con SafeFlight; para empaquetarlo es necesario aclarar la licencia
con el titular. No se modificó el repositorio original ni se enviaron cambios.
La integración usa su CLI como proceso externo y comprueba su salida; no se
presenta como una API estable del autor.

El grupo `camera` de `pyproject.toml` fija las dependencias del motor plano
(OpenCV, numpy, pyproj, Pillow, requests) con las versiones de `uv.lock`. Se instala
en un entorno propio, no en el `.venv` de la app: el motor es un proceso externo y
la app no necesita OpenCV. Las versiones se subieron para Python 3.14 (OpenCV
4.12 → 4.13, numpy 2.2 → 2.5, Pillow 12 → 13) y no se han probado aún con el motor
real. La variante de relieve terrain_cam.py exige además rasterio, pero no se usa
ni se acredita en esta demo.

Desde la raíz de esta rama, Linux/WSL con [uv](https://docs.astral.sh/uv/):

```bash
git clone --config core.autocrlf=false https://github.com/jlopezr/nadir-cam.git ../nadir-cam-runtime
git -C ../nadir-cam-runtime checkout --detach f814059d8dabe4ffa02aedc064b3b6b50d924754
uv venv --python 3.14 ../camera-runtime-env
uv pip install --python ../camera-runtime-env --group camera --group dev
../camera-runtime-env/bin/python scripts/camera/virtual_camera_demo.py \
  --engine-script ../nadir-cam-runtime/nadir_cam.py --output ../captures-grid
```

En Windows, los mismos comandos `uv` crean el entorno; usar
`& ..\camera-runtime-env\Scripts\python.exe` en lugar del intérprete anterior.
El proveedor conserva la ruta del Python del venv, sin resolver su symlink al
intérprete del sistema. El renderizado externo se ha ejecutado en Linux/WSL;
las regresiones de proveedor y del resto de SafeFlight se probaron en Windows.
No se afirma haber renderizado ortofotos con un motor Windows instalado.
El clone externo fija `core.autocrlf=false` también en Windows: la comprobación
SHA-256 requiere los bytes LF originales del script. Una conversión CRLF se
rechaza como un cambio de motor; no desactivar la comprobación para aceptarla.

## Dos capturas y dos fuentes de datos distintas

Sin `--ortho`, la CLI inicia únicamente un pequeño WMS HTTP de cuadrícula en
127.0.0.1, lo usa como datos de entrada del motor original y lo cierra al acabar.
Es una fuente cartográfica sintética, no un reemplazo simulado del renderizador.
Las dos poses también son sintéticas y los sidecars lo indican.

Con acceso al servicio externo:

```bash
../camera-runtime-env/bin/python scripts/camera/virtual_camera_demo.py \
  --engine-script ../nadir-cam-runtime/nadir_cam.py --ortho --output ../captures-ign
```

Abrir `../captures-ign/gallery.html`. La galería identifica imagen virtual,
vehículo, SYSID, origen de pose y atribución. Las imágenes son vistas derivadas de
ortofoto, no fotografías de una cámara física ni observaciones actuales del cultivo.

La demo usa el WMS IGN `https://www.ign.es/wms-inspire/pnoa-ma`, capa
`OI.OrthoimageCoverage`. Se comprobó GetCapabilities y se conserva el hash del
documento. Sus AccessConstraints indican CC BY 4.0 scne.es; la galería y los
sidecars incluyen el origen y el carácter derivado, conforme a las
[condiciones IGN](https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf).
La fecha de adquisición del mosaico no se consultó: se registra desconocida,
separada del instante de captura virtual. Mantener la atribución junto a las
imágenes al compartirlas. El servicio puede no estar disponible; la prueba
de cuadrícula y los tests no requieren el WMS del IGN.

## Contrato y geometría comprobada

`PoseSample` exige identidad de vehículo/SYSID y conexión. La configuración
`CameraBinding` fija también COMPID. Rechaza datos de otro vehículo o de una
conexión anterior. `mission_id`, `run_id` y `plan_sha256`, cuando existen, se
conservan y separan también las entradas de caché. Cada petición tiene capture_id
propio y carpeta nueva; una captura fallida no devuelve la imagen anterior.

Latitud/longitud WGS84 en grados; altura en metros y referencia **AGL explícita**;
roll/pitch/yaw en radianes, cuerpo FRD y actitud NED aeronáutica. Se admite solo
montaje fijo nadir, arriba de imagen hacia delante del vehículo y derecha hacia
su derecha. No se infiere montaje de gimbal ni AGL desde relativa HOME/MSL.

El adaptador convierte ángulos a grados para la CLI. Calcula por separado los
rayos FRD→NED y sus intersecciones con terreno plano. Rechaza horizonte y huellas
que excedan 1 km de radio. El motor debe devolver cuatro esquinas ordenadas y
coincidir con la comprobación numérica, con tolerancia de 0,002 unidades Mercator
para su stdout redondeado a tres decimales. Esa tolerancia verifica consistencia
de software, **no precisión física ni fotogramétrica**.

El motor mezcla originalmente un plano vertical con XY EPSG:3857. Para esta
adaptación se calcula y registra explícitamente la escala local `1/cos(lat)`:
la AGL original del sample permanece intacta y solo el parámetro del plano del
renderizador recibe AGL por esa escala. Se registra su distinción en el JSON.
Es una aproximación esférica local; véanse las
[fórmulas PROJ](https://proj.org/en/stable/operations/projections/webmerc.html).
No modela el elipsoide/relieve con precisión topográfica, lentes u oclusiones.
Los tests de yaw cardinal y signos de roll/pitch no resuelven todos los posibles
casos del TODO del autor ni sustituyen calibración contra referencias de campo.

El PNG no es GeoTIFF: la huella lon/lat, coordenadas Mercator, pose y referencia
de altura están en su sidecar JSON. No se afirma exactitud geodésica por guardar
esas coordenadas.

## Vigencia, errores y caché

SYNTHETIC comprueba antigüedad por defecto de 30 s y rechaza fechas futuras.
REPLAY conserva el timestamp histórico, sin tratarlo como telemetría actual.
El worker tiene un presupuesto de espera/ejecución de 45 s por defecto; la
petición WMS individual queda limitada a un máximo de 20 s. `subprocess.run`
no usa shell. Un script alterado, imagen no PNG, tamaño inesperado o huella
incoherente no se entrega como una captura válida.

Estados: OK, REJECTED, TIMEOUT y UNAVAILABLE. Un timeout del proceso o de la
petición WMS y un XML de error producen resultado sin ruta de fotografía válida.
Los errores del servicio no se copian íntegros a metadatos públicos. Si falla el
almacenamiento, se indica no disponible. La galería muestra el fallo.

La caché comprueba SHA-256, edad, origen, óptica, pose e identidad completa;
incluye SYSID, conexión, misión y hash de plan. Una imagen de otra identidad
no puede reutilizarse como resultado del vehículo solicitado. El JSON distingue
instante observado, pedido y renderizado anterior cuando hay cache_hit.

## Replay fijado y pruebas

El digest esperado debe venir de una evidencia de confianza independiente del
archivo recibido. El loader no lo calcula para darlo por aprobado automáticamente.
No rellena componentes, marcos ni montajes ausentes del registro. Un replay de
samples sintéticos conserva `recorded_source_kind=SYNTHETIC`.

```bash
../camera-runtime-env/bin/python scripts/camera/virtual_camera_demo.py \
  --engine-script ../nadir-cam-runtime/nadir_cam.py \
  --replay docs/evaluation/virtual-camera-20261129/grid/input-samples.json \
  --replay-sha256 6c0c9b175933f8fe0b6e00d784105c3c5ce01eb412c2894dec973ae575233d52 \
  --output ../captures-replay

SAFEFLIGHT_NADIR_SCRIPT=../nadir-cam-runtime/nadir_cam.py \
  ../camera-runtime-env/bin/python -m pytest tests/camera -q
```

`SAFEFLIGHT_NADIR_PYTHON` permite indicar otro intérprete aislado para las pruebas
externas. Sin script externo instalado esos ocho tests se omiten; los otros 67
funcionan con referencias analíticas/dobles explícitos. No se denominan pruebas
del motor real a los tests con FixtureRunner. La comparación en píxeles usa
gradientes de color geográficos del WMS local, independientes de las ecuaciones
usadas para comprobar la salida textual del motor.

## Próxima integración

Para dos SITL hacen falta snapshots de solo lectura con identidad/UUID y tiempo,
pose sincronizada, montaje definido y fuente de AGL verificable. Es necesario
decidir cómo tratar el cambio de conexión y la caducidad en el productor; no
abrir un enlace de control desde el proveedor de cámara. El panel Flet ya muestra identidad, origen, AGL e imagen no disponible, con capture_id y hash en Metadatos. La galería HTML sigue disponible como demostración visual independiente.

Disparadores por distancia/tiempo, cobertura/solape agrícola, DEM, GeoTIFF,
validación métrica y streaming quedan pendientes. Ninguna de estas fotografías
produce un plan de vuelo ni habilita una autorización operativa.
