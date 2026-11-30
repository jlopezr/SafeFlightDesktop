# Reproducir el vuelo histórico de tres vehículos en SafeFlight

Este procedimiento visualiza la ejecución grabada `EXE-240672bc97e8` del
28/11/2026. No arranca SITL, no abre conexiones MAVLink y no genera un vuelo nuevo.
El productor y el observador son los del TFG; SafeFlight solo consume sus archivos.

## Dos terminales, Windows y WSL

Elegir una **carpeta nueva**, dedicada y con escritura restringida al operador.
No reutilizar una carpeta que contenga snapshots de pruebas fechados en el futuro.

**Terminal 1, PowerShell Windows:** desde el código fuente consolidado y con su
entorno Python instalado según el [manual Windows](MANUAL_WINDOWS.md):

```powershell
Set-Location C:\Users\joelm\Development\SafeFlightDesktop\candidate
$exchange = 'C:\Users\joelm\Development\SafeFlightDesktop\exchange\replay-demo'
New-Item -ItemType Directory -Path $exchange
icacls $exchange
$env:TFG_SAFEFLIGHT_EXCHANGE_DIR = $exchange
uv run safeflight --fleet
```

Se puede usar un EXE de esta revisión con `--fleet` en lugar de Python. Comprobar
su commit en el build-report; un EXE histórico no adquiere estos paneles al cambiar
de rama. La aplicación ofrece los lectores también con configuración manual:

- **Misión del Supervisor:** directorio y **Observar current.json**.
- **Replay / observación:** directorio y **Observar observation.json**.

El entorno configura ambos lectores con la misma carpeta; cada uno conserva su
instancia, reloj, errores y última vista válida. Antes de publicar puede aparecer
el aviso de archivo aún ausente. No pulsar Conectar ni autorizar los enlaces locales.

**Terminal 2, WSL:** el TFG debe contener el productor real y las evidencias selladas:

```bash
cd /home/joelm/TFG/Agentic_Drone_Mission_Control
.venv/bin/python -B -m multiagent.supervisor.observation_replay play \
  --flight evaluation/first_agent_sitl_flight_20261128 \
  --execution EXE-240672bc97e8 \
  --mission evaluation/first_agent_sitl_review_20261128/proposal/real-sitl-mission \
  --exchange-dir /mnt/c/Users/joelm/Development/SafeFlightDesktop/exchange/replay-demo \
  --speed 0.5 --interval 1 --with-mission
```

El comando verifica tres grabaciones y sus bindings antes de publicar. Imprime
una línea por actualización. Se puede añadir `--report /ruta/externa/replay-report.json`
con un nombre nuevo. `Ctrl+C` detiene el reproductor; no cambia ninguna misión.

En SafeFlight, abrir **Replay / observación**. Esperar las primeras recepciones:
al principio puede haber solo datos del rover y estados UNKNOWN. Se muestran D1,
D2 y R1 cuando sus posiciones están acreditadas. **Centrar observaciones** encuadra
la traza; rueda sobre el mapa cambia su zoom y rueda sobre los textos exteriores
desplaza el panel. Seleccionar **Consultar** o el selector de observación solo
cambia los detalles externos, nunca el vehículo bajo control manual.

Resultado esperado:

1. `current.json` muestra el registro histórico COMPLETED de la misión y sus eventos.
2. `observation.json` muestra `REPLAY — ARDUPILOT SITL`, hora original y velocidad 0.5×.
3. Drones: NOT_STARTED → RUNNING → COMPLETED tras la evidencia de finalización.
4. Rover: NOT_STARTED → RUNNING → UNKNOWN al acabar su grabación; el registro
   histórico puede indicar COMPLETED. La relación de evidencias explica RECORD_ONLY.
5. Al parar o terminar, pasan más de cinco segundos sin publicación y aparece
   CADUCADO. Se conservan las trazas y las últimas posiciones históricas en gris.
6. Las fotos del panel **Fotografías virtuales** siguen siendo SYNTHETIC; no se
   atribuyen al vuelo ni cambian al seleccionar un vehículo observado.

## Relojes y presentación

Contrato base `safeflight.supervisor-view/2`, extensión `tfg.safeflight-observation/1`
y sello `tfg.safeflight-observation-exchange/1`. El [documento real fijado](contracts/live-observation-replay-v1.reference.md)
y los [fixtures](../tests/contract_fixtures/safeflight_observation_replay_v1/SOURCE.json)
proceden de `5821eba4f`. La relación entre documentos y sus fixtures pareados se
reutilizan de `44b3ed2b6`, sin tocar el TFG ni sustituir sus observadores.

`replay_clock` conserva los tiempos originales y la regla:

```text
publicación = replay_origin + (evento − event_origin) / speed
```

El lector recalcula cada timestamp con la tolerancia de referencia de 2 μs y
rechaza un reloj incoherente incluso con un hash recomputado. En una sesión se
mantienen origen, velocidad, misión, ejecución, SYSID/componentes y hashes de plan.
La fecha de publicación mide la vigencia del intercambio; **no fecha el vuelo**.
El último instante de recepción del vehículo tampoco se inventa como timestamp
individual de cada campo: el contrato no exporta esos tiempos por campo.

Las tarjetas conservan estado acreditado, modo, armado, batería, velocidades y
alturas con referencia. `None` es N/D; cero se muestra como cero. La traza se deriva
solo de posiciones recibidas y OBSERVED, sin interpolar huecos ni confundirla con
un plan. Se limita a 2.000 posiciones distintas por vehículo y se reinicia al
cambiar de sesión; el modelo señala si hubo truncamiento. El rover externo no se
añade al registro operativo local. Las tarjetas y marcadores mantienen controles
estables mientras cambian sus valores, para conservar consulta y accesibilidad.

Los dos documentos siguen separados. La [relación de referencia](../src/safeflight/supervisor/observation.py)
enlaza misión, ejecución, vehículo de origen, view_id, SYSID y hash de plan.
RECORD_ONLY explica una finalización del registro no acreditada por la observación;
IDENTITY_MISMATCH o CONTRADICTION se muestran sin fusionar ni corregir estados.
El timeline de la misión sigue disponible en su panel original.

## Archivos, permisos y errores

Se sondea solo observation.json cada 0,5 s y current.json cada 2 s, en workers
independientes. Lecturas completas limitadas a 4 MiB; JSON UTF-8 sin claves repetidas
ni valores no finitos; versiones, hash y coherencia obligatorios. Se ignoran
temporales. No se abren rutas de planes o evidencias indicadas en los documentos.

Un documento repetido o anterior no se acepta otra vez. Un error conserva la última
vista válida y su antigüedad original; restaurar los mismos bytes no rejuvenece los
datos ni incrementa las aceptaciones. La barrera de orden es de la instancia del
lector, no un almacén persistente entre reinicios. Al reiniciar se conserva el carácter
histórico y la ausencia de autoridad de los archivos.

Windows usa un handle de solo lectura con FILE_SHARE_READ/WRITE/DELETE y sin
herencia, permitiendo el reemplazo POSIX desde WSL mientras termina una lectura.
Se rechazan reparse points también desde el handle abierto. No se cambian ACL ni
se concede permiso de escritura/borrado al lector. Referencias:
[CreateFileW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew),
[información del handle](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-getfileinformationbyhandleex)
y [descriptor CRT](https://docs.python.org/3.12/library/msvcrt.html#msvcrt.open_osfhandle).

La prueba real detectó el bloqueo de reemplazo con el open CRT anterior. La regresión
comprueba el modo compartido y una prueba entre WSL/Windows conserva los bytes del
handle antiguo mientras aparece el archivo nuevo. Esto no garantiza el reemplazo
si un editor, antivirus u otro lector mantiene un handle incompatible. La operación
legacy MoveFileEx sobre un destino abierto tiene restricciones adicionales; el
recorrido acreditado aquí es el publicador POSIX de WSL y el lector Windows.

En NTFS mandan las ACL (`icacls`), no chmod sobre DrvFs; revisarlas para la carpeta
elegida. En POSIX se rechazan directorios escribibles por grupo/otros y archivos
no regulares. Un SHA-256 comprueba consistencia, **no autentica al productor**.
Las fuentes LIVE declaradas no se convierten en conexiones ni se presentan como
origen autenticado. REPLAY y SYNTHETIC mantienen sus etiquetas.

## Reproducción automatizada y pruebas

Con Windows desbloqueado y sin otra ventana de flota abierta, desde WSL/SafeFlight:

```bash
python3 tests/gui/observation_replay_interop.py \
  --tfg-root /home/joelm/TFG/Agentic_Drone_Mission_Control \
  --windows-python /mnt/c/ruta/entorno/Scripts/python.exe \
  --exchange /mnt/c/ruta/intercambio-nuevo \
  --output /mnt/c/ruta/evidencia-nueva
```

Ambas carpetas deben ser nuevas y externas al TFG. Se ejecuta el `play` real, se
archivan publicaciones originales y se captura la ventana propia de Flet. El
driver inyecta una corrupción identificada TEST_ONLY después de terminar el
productor, exige rechazo/conservación, restaura los bytes originales y comprueba
caducidad, fotos, selección y cero conexiones/bytes en dos endpoints MAVLink de
prueba propios. No se tocan puertos SITL activos. Una grabación corta es opcional
según el encoder disponible. Los intentos fallidos se conservan sin contarlos PASS.

[Resultados y capturas de esta campaña](evaluation/replay-observation-view-20261130/REPORT.md).
La automatización de Flet real no sustituye la revisión manual del usuario.

## Cámaras y siguiente paso

Las fotos de AGL sintética 60/80 m conservan sus poses, hashes y atribución IGN;
son imágenes independientes del replay de Canberra. No se generan fotos nuevas
desde las alturas AMSL/HOME del vuelo histórico: no hay AGL verificable, montaje
de cámara ni sincronización por campo acreditada para ello. El proveedor existente
se reutilizará cuando esos datos estén registrados con origen y continuidad de
conexión/reloj. Un DEM requiere datum, calidad e incertidumbre explícitos; su AGL
sería estimada, no una medición verificada.

Para observar dos SITL vivos falta una salida MAVLink pasiva autorizada por instancia,
tasas de mensajes, vinculación inequívoca y validación del observador en vivo. El
lector no solicita streams ni envía nada. El TFG ya prepara esa escucha; no se ha
ejecutado aquí. Una misión agrícola completa requiere después parcela/plan validado,
AGL y montaje verificables, fotos asociadas a misión/plan/pose y evaluación de cobertura
y solape. El replay no acredita un vuelo físico ni esa adquisición agrícola.
