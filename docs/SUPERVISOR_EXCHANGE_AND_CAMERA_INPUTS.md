# Intercambio periódico y preparación de entradas de cámara

30/11/2026. El incremento anterior está publicado en `d3d4d9f`. Esta ampliación
se desarrolló desde él en `feature/supervisor-exchange-camera-replay`. El
[replay visual posterior](REPLAY_OBSERVATION_VIEW.md) añade el lector separado
de observaciones, mapa y validación nativa macOS. No inicia SITL ni envía MAVLink.

## Uso en la aplicación real

Ejecutar `SafeFlightDesktop.exe --fleet` (o `uv run safeflight --fleet`). En
**Misión del Supervisor**, indicar un directorio absoluto ya existente y pulsar
**Observar current.json**. **Detener observación** conserva la vista. También se
puede configurar el directorio antes de abrir la aplicación:

```powershell
$env:TFG_SAFEFLIGHT_EXCHANGE_DIR = 'C:\intercambio-supervisor'
& .\SafeFlightDesktop.exe --fleet
```

SafeFlight no crea el directorio ni modifica su contenido o permisos. Cada dos
segundos abre, lee y cierra únicamente `current.json`, en un worker; no recorre
el directorio ni lee temporales, `observation.json`, rutas de planes o evidencias
referidas en el documento. No hay servidor ni transporte de control nuevo.
Una importación manual detiene la observación para evitar dos fuentes simultáneas.

El lector limita la lectura a 4 MiB y rechaza JSON incompleto, claves repetidas,
valores no finitos, enlaces/reparse points del archivo, versiones o campos no
admitidos, un hash canónico incorrecto y cualquier afirmación de autoridad o LIVE.
Después usa el lector `mission/1` y `SupervisorFleetAdapter.ingest`, con sus
reglas existentes de identidad, tiempo futuro, orden y duplicados. Los bytes
idénticos de sondeos sucesivos se omiten: no se aceptan de nuevo ni se añaden
eventos. Un documento nuevo anterior o igual al mostrado se rechaza.

**Antigüedad:** un registro histórico puede ser la primera visualización válida;
lleva su tiempo original y `OBSOLETO` a partir de cinco segundos. No se rechaza
todo registro antiguo por su edad, porque el intercambio incluye deliberadamente
el vuelo histórico. Sí se rechazan retrocesos respecto a la vista ya aceptada.
La barrera de orden vive en la instancia del adaptador: no se afirma persistencia
entre reinicios de la GUI. Al reiniciar, el archivo sigue mostrándose como histórico,
sin adquirir autoridad ni frescura.

Un archivo inválido, ausente o ilegible deja intactos misión, estados y timeline
anteriores, y muestra el error. Parar o cambiar el lector descarta cualquier
resultado de lectura que estuviera en vuelo. La edad de la vista sigue avanzando.

## Contrato y fuentes fijadas

- Base: `safeflight.supervisor-view/2`.
- Extensión conservada: `tfg.safeflight-mission/1`.
- Sello del archivo: `tfg.safeflight-exchange/1`.
- [Documento real, sección 8](contracts/safeflight-exchange-v1.reference.md).
- [Fixtures y pin](../tests/contract_fixtures/safeflight_mission_v1/exchange/SOURCE.json).

Se revisaron `8d65e1f8e`, la corrección de permisos `2e6ef8301` y la revisión
`0df9012fb`: esta última generaliza el helper de reemplazo atómico para escribir
observaciones en otro archivo. El publicador de `current.json` mantiene su
comportamiento por defecto; las fixtures PLANNED/COMPLETED siguen siendo idénticas.
El coordinador exige un hash de productor revisado antes de ejecutarlo.

`PLANNING_STATE` se muestra OFFLINE/PLANNED; `HISTORICAL_RECORD` o
`HISTORICAL_RECORD_NOT_VERIFIED`, HISTÓRICA y con su resultado de verificación.
`live_telemetry` debe ser literalmente false. Ni la fecha del archivo, ni su
lectura reciente, ni `REAL_SITL` convierten el registro en LIVE.

## Permisos y límites de confianza

El SHA-256 comprueba consistencia, **no autentica al productor**. Cualquier cuenta
con escritura en el directorio puede sustituir `current.json` y recomputar un hash
correcto. El receptor no crea aprobaciones ni cambia identidades, selección,
trayectorias o guardas de la flota local; APPROVED externo sigue siendo informativo.

En POSIX se rechaza un directorio con escritura de grupo/otros y un `current.json`
que no sea archivo regular. En Windows se informa explícitamente de que deben
revisarse las ACL; no se presenta `chmod 0600` como protección NTFS comprobada.
En DrvFs sin metadata, Linux puede informar modos 0777 y `mode_enforced=false`.
Un lector Linux rechaza esos modos; el lector Windows de la demostración usa las
ACL reales. La carpeta de prueba tenía permisos de escritura para el usuario,
SYSTEM y administradores; no se ampliaron permisos.

El operador debe elegir una carpeta dedicada, fuera de carpetas compartidas con
escritores no confiables. En Windows: `icacls C:\intercambio-supervisor`.
En WSL: revisar propietario y `stat -c '%a %U %G' DIRECTORIO` en un filesystem que
aplique permisos POSIX. Una carpeta `/mnt/c/...` se ve desde Windows como `C:\...`;
una ruta `\\wsl.localhost\DISTRIBUCION\...` depende del usuario Linux predeterminado
y de sus permisos. La demo acredita el primer recorrido, no todos los escenarios UNC.

El archivo se cierra antes de validar sus bytes en memoria para reducir conflictos
con el reemplazo atómico NTFS. Un error de acceso/reemplazo se reporta; no se abre
un enlace MAVLink para compensarlo. Los controles locales mantienen sus políticas.

## Demostración reproducible entre procesos

Con el entorno Windows de Flet y el entorno del productor TFG ya instalados,
desde WSL y la raíz de SafeFlight:

```bash
python3 tests/gui/supervisor_exchange_interop.py \
  --tfg-root /ruta/Agentic_Drone_Mission_Control \
  --windows-python /mnt/c/ruta/venv/Scripts/python.exe \
  --exchange /mnt/c/ruta/intercambio-nuevo \
  --output /mnt/c/ruta/evidencia-nueva
```

Ambos directorios deben ser nuevos y externos al TFG. `--executable` permite
probar un EXE en vez del código fuente. El productor real publica PLANNED; la
GUI lo detecta sin botón de importación; una confirmación del driver solicita
COMPLETED histórico; la GUI lo detecta, conserva sus eventos y permite ver RUN_END.
Un intento del productor de republicar PLANNED se rechaza. Después, el driver
inyecta una corrupción **identificada como prueba** en la carpeta aislada y
comprueba rechazo, conservación de la misión/timeline y cero tráfico de mando.
Al terminar restaura el COMPLETED mediante el productor real. El driver es el
único que usa archivos de coordinación; el lector de producción solo abre current.json.

[Capturas y originales exportados](evaluation/supervisor-exchange-20261130/REPORT.md).
Los sockets de prueba propios son efímeros y no ocupan los puertos SITL existentes.
Una captura automatizada de Flet real no se presenta como revisión manual del usuario.

## Preparación de cámaras con replay SITL

`src/safeflight/camera/camera_telemetry.py` lee bytes de dos tlogs históricos sellados; usa el
decodificador MAVLink con CRC, sin `mavlink_connection`, serial, UDP o TCP. Los
hashes esperados vienen de la evidencia revisada, no de aprobar automáticamente
el archivo recibido. El [registro fijado](../tests/contract_fixtures/camera_sitl_replay_v1/SOURCE.json)
conserva SYSID, COMPID selector explícito, origen de conexión registrado,
misión/ejecución y hash del plan. No inventa el UUID de una conexión viva.

```bash
python scripts/camera/camera_telemetry_replay.py \
  --registry tests/contract_fixtures/camera_sitl_replay_v1/registry.json \
  --registry-sha256 94e48bd2f4269e0c836fdb596291cb0895fd7b4e8848f24fb8a1602d960cfc37 \
  --at 2026-11-28T14:44:20Z --output camera-replay.json
```

La salida conserva lat/lon WGS84, actitud NED/FRD en radianes, AMSL y altura
relativa HOME **por separado**, recepción UTC, boot ms en su propio dominio,
antigüedad en el corte de replay, validez y motivos. Campos ausentes/obsoletos
quedan UNKNOWN. No se convierte un reloj monotónico a UTC. Se detectan identidad
incorrecta, desincronización, CRC/truncados, datos no finitos y saltos del reloj.

Hallazgo en los dos tlogs originales: tres retrocesos de recepción UTC, de unos
1,11–1,14 s. Se preservan los valores y timestamps, pero no se acredita la frescura
a través de ese salto: `valid_at_replay_cut=false`. No se corrigen los registros
históricos para hacerlos pasar. Coordenadas y altura relativa del corte coinciden
con el observador de tareas TFG ejecutado en lectura; la comprobación de continuidad
del reloj es una cautela adicional del consumidor de cámara.

### Estructura del observador nuevo

Se revisó además el contrato real [live-observation-v1](contracts/live-observation-v1.reference.md)
de `0df9012fb`, y se incorporaron sus fixtures sin cambiar etiquetas/bytes.
`src/safeflight/supervisor/observation.py` valida `tfg.safeflight-observation/1` y su sello
`tfg.safeflight-observation-exchange/1`, separado del histórico. Su función
`recorded_observation_inputs` prepara entradas offline para cámara conservando
clases de campo, las tres referencias de altura, actitud, identidades, eventos y
contadores. No añade observation.json al sondeo ni al registro MAVLink.

Un archivo fijado que declare LIVE se rechaza como entrada offline: una copia no
acredita recepción actual. REPLAY sigue siendo REPLAY y SYNTHETIC sigue siendo
SYNTHETIC. El documento no exporta timestamp individual por campo, montaje ni UUID
de conexión; esos valores quedan ausentes. Un AGL declarado OBSERVED por el productor
no es por sí solo una medición independientemente verificada en SafeFlight.

## Qué falta para fotos con poses SITL

El proveedor `VirtualCamera.py`, su panel de dos fotografías y el renderer fijado
se reutilizan. Las fotos disponibles siguen usando AGL/poses sintéticas. Los
tlogs SITL y los fixtures de observación no aportan AGL verificable: el terreno
no está cargado y no hay una medición válida hacia abajo. Tampoco registran el
montaje de cámara. Por tanto `capture_ready=false`; no se generan fotos nuevas
desde esos datos ni se los transforma en un PoseSample AGL ficticio.

El siguiente paso es registrar pose sincronizada por vehículo, continuidad de
reloj/conexión, montaje explícito y una fuente AGL verificable. Solo después se
podrá enlazar ese recibo con el proveedor existente, con misión/hash de plan y
captura independientes. Un DEM con datum y calidad conocidos permitiría estudiar
AGL **estimada**, etiquetada y con incertidumbre; no se ha instalado ni acreditado
un DEM en esta entrega. Finalmente se podrá medir cobertura/solape y asociar cada
foto a una tarea agrícola y a su posición; todavía no se acredita esa misión completa.

## Regresión de fotografías y CI publicado

CI de `d3d4d9f`: Windows y Linux correctos; ambos macOS fallaron en cuatro pruebas
por la comparación exacta del diccionario geométrico recalculado con el sidecar.
La corrección local admite solo redondeo numérico (máximo 32 ULP o 1e-12 absoluto)
y mantiene estructura, etiquetas, finitud, hashes y evidencias originales. A la
escala Mercator del fixture son decenas de nanómetros; se rechaza incluso un
desplazamiento de un micrómetro. No cambia límites operativos ni la tolerancia del
renderer. Las regresiones prueban el siguiente float representable y alteraciones
reales. La corrección se confirmó después en ambos runners reales macOS en la
[validación nativa](https://github.com/Joowww/SafeFlightDesktop/actions/runs/46387678497).
El fallo de d3d4d9f conserva su condición histórica; no se reescriben sus evidencias.
