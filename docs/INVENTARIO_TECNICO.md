# Inventario técnico de SafeFlight

Inventario de componentes propios de la consolidación Windows. Las dependencias externas no se documentan archivo a archivo. Los métodos indicados por nombre son interfaces Python, no endpoints de red.

## Aplicación, lógica e interfaces

La tabla identifica función, entradas/salidas, dependencias directas relevantes e invocación/estado. Las relaciones fundamentales son App→UI→Fleet/DroneManager→CommandGuard→conexión, y UI→receptor de vídeo independiente. Las dependencias listadas se extraen de imports del archivo; imports dinámicos o locales siguen descritos por su función y por el código.

| Ruta | Función | Entradas | Salidas/interfaz | Dependencias/imports | Cómo se ejecuta | Estado |
|---|---|---|---|---|---|---|
| [`App_flet.py`](../App_flet.py) | Entrada Flet y vista individual; receptor PyAV global, mapa, perfiles, telemetría, planes y controles | Argumentos, eventos UI, perfil, MAVLink/vídeo | Ventana, logs, solicitudes protegidas; --fleet delega en FleetApp | `PIL`, `av`, `dronekit`, `flet`, `flet_charts`, `flet_map`, `models`, `models.AppLogging`, `models.AppPaths`, `models.ConnectionProfiles`, `models.DroneManager`, `models.MapView`, `models.NativeLifetime`, `models.Trajectory`, `ui.ConnectionProfilesPanel`, `ui.FleetApp` | python App_flet.py / --fleet / --self-check | Actual, verificación Windows |
| [`ui/FleetApp.py`](../ui/FleetApp.py) | Presentación de flota, selección, tarjetas, rutas y controles por UUID | Fleet, eventos UI, snapshot externo | Mapa/tarjetas y acciones ligadas a una sesión | `PIL`, `flet`, `flet_map`, `models`, `models.Fleet`, `models.FleetVideo`, `models.IsolatedConnection`, `models.MapView`, `models.SupervisorFleetAdapter` | Desde App_flet.py --fleet | Actual, SITL local |
| [`ui/ConnectionProfilesPanel.py`](../ui/ConnectionProfilesPanel.py) | Editor de perfiles y diagnóstico de validación | ProfileStore y formularios | Perfiles validados/persistidos | `flet`, `models.ConnectionProfiles` | Desde vista individual | Actual |
| [`models/Fleet.py`](../models/Fleet.py) | Registro y ciclo de vida de VehicleSession independientes | VehicleConfig, identidad, endpoint, ruta | Conexiones/UUID/guardas por vehículo y eventos JSONL | `.`, `.AppPaths`, `.DroneManager`, `.IsolatedConnection`, `.Trajectory` | Importado por FleetApp; tests/fleet | Actual, sin autorización física de flota |
| [`models/IsolatedConnection.py`](../models/IsolatedConnection.py) | Conexión FleetVehicle y peer TCP/UDP fijo, cabeceras conocidas/desconocidas | Endpoint y SYSID esperado | DroneKit Vehicle o rechazo/revocación | `dronekit`, `dronekit.mavlink`, `pymavlink` | Fleet.connect; tests de transporte | Actual, loopback |
| [`models/DroneConnection.py`](../models/DroneConnection.py) | Enlace individual DroneKit | Cadena de conexión y timeouts | Vehicle y estado de enlace | `dronekit` | DroneManager.setup_drone | Actual, legado individual |
| [`models/DroneManager.py`](../models/DroneManager.py) | Coordina conexión, listeners, modos, despegue protegido y controladores | Vehicle, CommandGuard, telemetría y solicitudes | Snapshot, ACK, estado y comandos filtrados | `.`, `.DroneConnection`, `.HeartbeatMonitor`, `.KeyboardController`, `.TrajectoryController`, `dronekit`, `pymavlink` | Importado por ambas vistas | Actual; órdenes solo con permisos |
| [`models/CommandGuard.py`](../models/CommandGuard.py) | Sesiones MONITOR/autorización/suspensión y filtro de bytes MAVLink | Snapshot, identidad/peer/UUID, checklist, permiso tipado | Decision, auditoría, bytes permitidos o bloqueo | `models`, `pymavlink.dialects.v20` | Instalado en el master antes de controladores | Actual, frontera de comandos |
| [`models/SimulationProvenance.py`](../models/SimulationProvenance.py) | Evalúa evidencia declarada de autopiloto SITL y transporte | AUTOPILOT_VERSION, parámetros/identidad y entorno | Verdict y motivos; no crea autoridad por etiqueta sola | `dataclasses`, `ipaddress`, `typing` | DroneManager/CommandGuard | Actual |
| [`models/VirtualPhotoAlbum.py`](../models/VirtualPhotoAlbum.py) | Lector acotado de álbumes/sidecars y bytes PNG | Report.json, muestras, SYSID esperados | Fotos históricas por identidad o rechazo | stdlib, `PIL`, `.VirtualCamera` | Panel Flet Fotografías virtuales | Actual, solo lectura |
| [`models/SupervisorMission.py`](../models/SupervisorMission.py) | Lector mission/1 de referencia con límites de presentación | Snapshot v2 con extensión mission | Documento/estado de display verificado estructuralmente | stdlib; sin ejecutores del TFG | SupervisorFleetAdapter | Actual, sin autoridad ni origen LIVE |
| [`models/SupervisorExchange.py`](../models/SupervisorExchange.py) | Lectura acotada y compartida de current.json/observation.json | Directorio explícito, hasta 4 MiB | Documento validado o rechazo; sin escritura | stdlib, SupervisorMission | Dos workers Flet independientes | Solo lectura, sin autoridad |
| [`models/CameraTelemetry.py`](../models/CameraTelemetry.py) | Preparación de pose de cámara desde replay fijado | Tlogs sellados, binding y corte UTC | Campos, referencias de altura, clases y bloqueos | stdlib, decodificador pymavlink; sin transportes | camera_telemetry_replay.py | Actual local, AGL desconocida |
| [`models/SupervisorObservation.py`](../models/SupervisorObservation.py) | Consumidor del contrato real de observación TFG y reloj de replay | Observation/1, replay_clock, fixtures fijados | Extensión validada, relación con misión y preparación de cámara | stdlib, validadores existentes | parse_observation, document_relation; lector Flet independiente | Replay visual de tres vehículos |

| [`models/VirtualCamera.py`](../models/VirtualCamera.py) | Proveedor finito de fotografía virtual con motor externo fijado | PoseSample, CameraBinding, AGL y óptica/mapa | PNG, JSON, estados, huella y hash; sin comandos | stdlib, `PIL` en captura; proceso externo separado | Desde scripts/virtual_camera_demo.py; [guía](VIRTUAL_NADIR_CAMERA.md) | Experimental, proveedor CLI y panel de importación Flet |
| [`models/FlightConditions.py`](../models/FlightConditions.py) | Lectura de parámetros, previsión RTL y exceso de velocidad medido | Parámetros, HOME, altitud, distancia y velocidad | ReturnForecast/SpeedMonitor, datos desconocidos explícitos | `dataclasses`, `math` | DroneManager/Fleet | Actual; solo lectura de parámetros |
| [`models/HeartbeatMonitor.py`](../models/HeartbeatMonitor.py) | Mide tiempo desde heartbeat y llama callback de pérdida | vehicle.last_heartbeat | Edad/latencia y callback, no LAND directo | `threading`, `time` | DroneManager inicia/detiene hilo | Actual |
| [`models/NativeLifetime.py`](../models/NativeLifetime.py) | Ciclo de vida del cliente nativo de flota Windows | Procesos/Job Object del host | Cierre del cliente cuando muere backend | `ctypes`, `sys` | Entrada --fleet | Actual, específico Windows |
| [`models/TrajectoryController.py`](../models/TrajectoryController.py) | Secuencia de puntos GUIDED, progreso, velocidad y detención | Trajectory, Vehicle y CommandGuard | SET_POSITION_TARGET/solicitudes con guarda, estado de ruta | `pymavlink` | DroneManager/FleetApp | Actual; no AUTO |
| [`models/KeyboardController.py`](../models/KeyboardController.py) | Control manual por pulsos normalizados | Teclas/dirección, Vehicle y guarda | Objetivos manuales filtrados | `pymavlink` | DroneManager/UI | Actual; no prueba física |
| [`models/Trajectory.py`](../models/Trajectory.py) | Estructura/persistencia de trayectoria propia | Puntos y configuración | Ruta serializable para controlador/mapa | `models.Point` | Fleet y UI individual | Actual; no exportador QGC general |
| [`models/Point.py`](../models/Point.py) | Representación de punto de trayectoria | Coordenadas y altura | Objeto de punto | stdlib / archivos de recursos | Trajectory/controladores | Actual |
| [`models/MapView.py`](../models/MapView.py) | Ajuste de vista y geometría para mapas | Puntos, viewport y escala | Centro/zoom/límites | `models.AppPaths` | UI e importador de misión | Actual |
| [`models/MissionPlan.py`](../models/MissionPlan.py) | Parser/validador de subconjunto QGC, avisos y hash | Bytes JSON .plan | MissionPlan, Issue, ruta y rejection_kind | `models.MapView` | load_plan/parse_plan_bytes; check_mission_compat.py | Actual; no upload ni certificación de vuelo |
| [`models/SitlResult.py`](../models/SitlResult.py) | Lee/asocia resultados de un plan a su evidencia | JSON de ejecución, plan y recibo | Estado de asociación y discrepancias | `models` | Vista individual/importación | Actual, lectura |
| [`models/SitlTrust.py`](../models/SitlTrust.py) | Recibos HMAC y vinculación de bytes | Resultado/recibo y clave externa local | Veredicto de confianza; no prueba física por sí solo | `models.AppPaths` | SitlResult/consumidores de evidencia | Actual; no publicar claves |
| [`models/SupervisorFleetAdapter.py`](../models/SupervisorFleetAdapter.py) | Ingestión atómica del snapshot externo v1/v2 | Diccionario supervisor-view y registro local Fleet | Vista EXTERNAL_READ_ONLY, edad y rechazos | `copy`, `datetime`, `math`, `re`, `time` | ingest, view, external_view; FleetApp.load_supervisor | Actual; no bus ni despacho |
| [`models/ConnectionProfiles.py`](../models/ConnectionProfiles.py) | Modelo/validación/migración/almacenamiento de perfiles | JSON, env legado y campos MAVLink/vídeo | ConnectionProfile, cadenas de conexión y SDP | `.AppPaths` | ProfileStore/ConnectionProfilesPanel | Actual |
| [`models/AppPaths.py`](../models/AppPaths.py) | Resuelve recursos empaquetados/config/logs por SO | Plataforma, overrides SAFEFLIGHT_* | Paths fuera de recursos de solo lectura | `os`, `pathlib`, `sys`, `typing` | Importado por app, perfiles y logging | Actual |
| [`models/AppLogging.py`](../models/AppLogging.py) | Registro de sesión y salida de consola | stdout/stderr y directorio de logs | Archivos de log locales | `.AppPaths` | Inicialización de aplicación | Actual |
| [`models/VideoStatus.py`](../models/VideoStatus.py) | Estado y antigüedad de vídeo individual | Tiempos/fotogramas/errores | Estado de recepción/obsolescencia | `collections`, `dataclasses`, `threading`, `time`, `typing` | Receptor individual/UI | Actual |
| [`models/FleetVideo.py`](../models/FleetVideo.py) | Receptor por vehículo y fuente, con estado y cierre | sim:, RTSP o SDP | JPEG/base64, edad y posible congelación | `.ConnectionProfiles`, `PIL`, `av` | FleetApp; hilo por receptor | Actual; dos fuentes sintéticas probadas |
| [`models/ArProjection.py`](../models/ArProjection.py) | Proyección pinhole HOME/waypoints sobre vídeo | Pose, configuración FOV/montaje y puntos | Projection y aviso approximate | `models.AppPaths` | Overlay de vista individual | Actual, aproximado sin calibración |
| [`build.py`](../build.py) | Orquesta tests, empaquetado Desktop/Android, self-check y reportes | Target, host, requisitos, VERSION y Git | Distribución/ZIP/APK y build-report con hashes | `flet_desktop` | python build.py --target desktop | Actual; ejecutar Windows para EXE |
| [`packaging/desktop/SafeFlightDesktop.spec`](../packaging/desktop/SafeFlightDesktop.spec) | Configuración PyInstaller one-folder | App_flet, recursos, PyAV/Flet y dialectos | Distribución con _internal | stdlib / archivos de recursos | Invocado por build.py | Actual |
| [`main.py`](../main.py) | Menú de consola heredado con conexión y control | Entrada de teclado y DroneManager | Puede conectar/solicitar vuelo | `dronekit`, `models.DroneManager` | No usar como smoke; python main.py inicia conexión | Legado |
| [`main_production.py`](../main_production.py) | Menú de consola heredado orientado a conexión REAL | Configuración y teclado | Puede conectar/solicitar vuelo físico | `dronekit`, `models.DroneManager` | No ejecutar en esta consolidación | Legado, no API de agentes |
| [`scripts/check_mission_compat.py`](../scripts/check_mission_compat.py) | Inspecciona compatibilidad y hash de .plan | Ruta de fichero y tipo esperado | Informe y exit code | `models` | python scripts/check_mission_compat.py fichero.plan --expect-vehicle ArduCopter | Solo lectura |
| [`scripts/export_source.py`](../scripts/export_source.py) | Exporta fuente/publicación a partir de revisión e inventario | Git y diagnósticos de origen | Archivo portable e inventario | `argparse`, `hashlib`, `io`, `json`, `pathlib` | Leer guía source-publication antes de invocar | Asume originales excluidos; no reexportar a ciegas el candidato |
| [`scripts/generate_mavlink_vectors.py`](../scripts/generate_mavlink_vectors.py) | Genera vectores compartidos MAVLink | pymavlink y casos del contrato | JSON de pruebas Desktop/Android | `pymavlink.dialects.v10`, `pymavlink.dialects.v20` | python scripts/generate_mavlink_vectors.py | Herramienta de desarrollo, puede reescribir vectores |
| [`scripts/mavlink_test_sender.py`](../scripts/mavlink_test_sender.py) | Emite telemetría de prueba | Destino UDP y secuencia sintética | Mensajes MAVLink, sin pilotar vehículo | `pymavlink.dialects.v20` | Ver --help y perfiles de laboratorio | Solo datos de prueba |
| [`scripts/rtp_test_sender.py`](../scripts/rtp_test_sender.py) | Genera H264/RTP local para pruebas | Dirección, puerto y patrón | Stream RTP/RTCP sintético | `av`, `numpy` | Usado por tests de receptor | Laboratorio |
| [`scripts/virtual_camera_demo.py`](../scripts/virtual_camera_demo.py) | Dos capturas por identidad y galería HTML | Script externo, fuente cuadrícula/IGN o replay fijado | Imágenes, metadatos, muestras, informe y galería | stdlib, `PIL`, `models.VirtualCamera` | Ver guía; no conecta vehículos | Experimental, sin vídeo continuo |
| [`scripts/fleet_synthetic.py`](../scripts/fleet_synthetic.py) | Dos emisores MAVLink sintéticos y registro de órdenes | Puertos de prueba locales | Telemetría fija, comandos registrados sin ejecutar | `pymavlink.dialects.v20` | python scripts/fleet_synthetic.py | No prueba de vuelo |
| [`scripts/fleet_ui.py`](../scripts/fleet_ui.py) | Lanza UI de laboratorio/web o sintética | Flags de CLI, configuración | FleetApp de laboratorio | `flet`, `models.Fleet`, `models.IsolatedConnection`, `ui.FleetApp` | Ver guía multidrón; no reemplaza App_flet | Laboratorio |
| [`scripts/fleet_sitl.py`](../scripts/fleet_sitl.py) | Prepara/arranca/verifica/detiene recursos SITL propios | Imagen/binario/parámetros acreditados | Contenedores/redes/isolation.json | `argparse`, `hashlib`, `json`, `pathlib`, `shutil` | start --reuse-config / stop, desde WSL | Requiere laboratorio existente; no hardware |
| [`scripts/fleet_sitl_validate.py`](../scripts/fleet_sitl_validate.py) | Validación de vuelo por modelos con dos SITL | Laboratorio acreditado | Órdenes simuladas, telemetría e informe | `models`, `models.Fleet` | python scripts/fleet_sitl_validate.py | Envía comandos SITL; no ejecutar aquí |
| [`scripts/fleet_preflight.py`](../scripts/fleet_preflight.py) | Comprobaciones de pre-vuelo de laboratorio | Identidad, estado y parámetros SITL | Diagnóstico de pre-arm/procedencia | `hashlib`, `json`, `pathlib`, `shutil`, `subprocess` | Desde validadores; consultar código/guía | Solo laboratorio acreditado |
| [`scripts/fleet_failsafe_probe.py`](../scripts/fleet_failsafe_probe.py) | Sonda de pérdida/failsafe en SITL | Autopiloto y observador de laboratorio | Evidencia de recuperación del simulador | `models.Fleet` | No es un smoke sin vuelo | Campaña controlada histórica |
| [`scripts/sitl_observer.py`](../scripts/sitl_observer.py) | Observación independiente de simulador | UART/puerto y solicitudes de datos | Telemetría/lecturas, sin heartbeat GCS de recuperación | `pymavlink` | Invocado por campaña de failsafe | Laboratorio, lectura |
| [`scripts/fleet_windows_smoke.py`](../scripts/fleet_windows_smoke.py) | Smoke de flota desde lógica de aplicación | Entorno Windows/laboratorio configurado | Informe de estado | `json`, `pathlib`, `pywinauto`, `subprocess`, `sys` | Consultar script antes de usar, no confundir con GUI sin enlace | Herramienta de validación |
| [`scripts/plot_fleet_windows_evidence.py`](../scripts/plot_fleet_windows_evidence.py) | Deriva gráficos de telemetría preservada | JSON/JSONL de campaña | Figuras/métricas | `argparse`, `json`, `math`, `matplotlib`, `matplotlib.pyplot` | Ejecutar sobre copia/salida nueva | Análisis, no vuelo |
| [`scripts/dev/rtp_receiver_check.py`](../scripts/dev/rtp_receiver_check.py) | Diagnóstico del receptor RTP | Stream de prueba y PyAV | Estado y fotogramas | `av` | Desde entorno de desarrollo | Diagnóstico |
| [`scripts/dev/rtp_receiver_benchmark.py`](../scripts/dev/rtp_receiver_benchmark.py) | Medición del receptor RTP | Stream, duración y entorno | Métricas de rendimiento | `av` | Desde entorno de desarrollo | No equivale a cámara física |

## Tests y automatización visual

| Ruta | Entrada/salida y relaciones | Ejecución / alcance |
|---|---|---|
| tests/desktop/ | Modelos, importaciones, guardas, perfiles, .plan/recibos, mapa, vídeo, sockets locales | `python -m pytest tests/desktop -q`; RTSP externo de prueba opcional |
| tests/camera/ | Geometría analítica, identidades, caché, fallos y proceso externo opcional con WMS local | 75 tests Linux; ocho externos opt-in, sin servicio IGN en tests |
| tests/fleet/ | Fleet, adaptador externo/mission, controles Flet, transporte, UUID, aislamiento, condiciones y vídeo | `python -m pytest tests/fleet -q`; mocks/sockets locales, sin hardware |
| tests/gui/desktop_single_visuals_windows.py | Fuente o EXE; UIA y capturas reales con foco comprobado | `--source App_flet.py` o `--executable ...`, salida nueva; no CONNECT ni órdenes |
| tests/gui/desktop_fleet_windows_smoke.py | Fuente o EXE; perfiles sintéticos, selección, dos vídeos y logs | Runner de consolidación con foco/capturas protegidos; no conecta MAVLink |
| tests/gui/desktop_single_windows_smoke.py | EXE individual, arranque/recursos/perfiles | Smoke de empaquetado, sin vuelo |
| tests/gui/desktop_fleet_windows_e2e.py | Dos SITL acreditados, botones nativos, telemetría y capturas | Envía comandos de vuelo SITL salvo `--prepare-only` |
| tests/gui/desktop_backend_lifetime.py | Procesos Windows propios y estado desconectado | Prueba de ciclo de vida, no recuperación física |
| tests/gui/desktop_gui_validation.py / desktop_map_validation.py / desktop_mission_validation.py | UI/mapa/importador y capturas de laboratorio | Runners históricos; revisar precondiciones/puertos antes de repetir |
| tests/gui/desktop_rtsp_validation.py | Servidor RTSP de prueba, receptor y cambios de fuente | Vídeo de laboratorio, no cámara física |
| tests/gui/desktop_sitl_flight.py / tests/sitl/sitl_flight_validation.py | Autopiloto y autorizaciones de simulación | Pruebas que pueden volar SITL; no son tests de importación |
| tests/gui/desktop_fleet_validation.py | Flet web y emisores sintéticos | Validación de controles de laboratorio, distinta del cliente Windows nativo |
| tests/gui/android_* | Emulador, aplicación y capturas/datos de prueba | Línea Android independiente; no prueba MK32 |

## Configuración, recursos y construcción

| Componente | Función, entradas/salidas y estado |
|---|---|
| requirements-camera.txt | Entorno opcional independiente para el motor plano externo; no añadir al entorno Flet existente |
| requirements.txt | Dependencias runtime fijadas; Python/Flet/PyAV/MAVLink. `pip install -r` no genera un EXE |
| requirements-build.txt / requirements-windows-py312.lock.txt | PyInstaller/pytest y constraints transitivos Windows del entorno comprobado |
| VERSION | Versión de producto utilizada por build.py y Android; 0.3.0 no identifica por sí sola un commit |
| assets/ / stream.sdp | Iconos y recurso SDP; el SDP de cada perfil puede generarse en configuración de usuario |
| shared/schemas/ | Esquemas de perfiles y resultado SITL compartidos |
| shared/protocols/ / shared/examples/ | Unidades, valores desconocidos, vectores y ejemplos de contrato, no órdenes operativas |
| provenance/initial-source-inventory.json / ARCHIVED-EVIDENCE.md | Hashes/procedencia de originales archivados; no editar para renombrar historia |
| packaging/publication-excludes.txt | Diagnósticos históricos excluidos de exportaciones portables; no elimina originales de Git |
| .gitattributes | Preserva bytes/hashes de fixtures/evidencias, especialmente entre Windows/WSL |
| .github/workflows/desktop.yml / android.yml / release.yml | Automatización existente; no se ejecuta ni publica una Release aquí |
| Dockerfile / docker-compose.yml | Modo web de App_flet.py en contenedor, una sola pestaña activa (models/SingleSession.py); no genera el EXE Windows |
| build/ / dist/ (ignorados) | Intermedios y artefactos generados, no ramas ni desarrollos independientes |

## Android incluido, sin modificación funcional

| Ruta | Función / entrada / salida / estado |
|---|---|
| android/app/src/main/.../MainActivity.kt, SafeFlightApplication.kt | Entrada Compose y ciclo de vida Android; independiente de Flet |
| .../mavlink/MavlinkClient.kt, MavlinkParser.kt, MavlinkMessages.kt, MavlinkCrc.kt | TCP/UDP/CRC y decodificación de mensajes a estado; telemetría, no codificador de órdenes de vuelo |
| .../mavlink/GcsHeartbeatEncoder.kt, ArduCopterModes.kt | Heartbeat de GCS opcional y tabla de modos; no autoriza control |
| .../config/ConnectionProfile.kt, ProfileRepository.kt | Perfiles validados y persistencia Android |
| .../state/LinkSupervisor.kt, TelemetryState.kt | Estado de enlace/antigüedad y medidas desconocidas |
| .../control/CommandGate.kt | Controles de vuelo bloqueados |
| .../video/VideoController.kt, VideoState.kt | Media3 RTSP, pérdida/ciclo de vida; no soporte RTP crudo acreditado |
| .../ui/MainViewModel.kt y pantallas Compose | Conexión, vuelo, misiones de demostración, componentes y tema |
| .../mission/Missions.kt / diagnostics/DiagnosticsLog.kt | Datos de misión de demostración y diagnóstico local |
| android/app/src/test/ | Tests de parser, UDP, vectores, perfiles, gate y máquinas de estado |
| android/*.kts, gradle/, app/build.gradle.kts | Gradle/Kotlin, compileSdk36, minSdk26, targetSdk35; debug org.safeflight.android.debug |

Los nombres completos Kotlin parten de `android/app/src/main/java/org/safeflight/android/`. La evidencia de APK/emulador es histórica y no demuestra instalación MK32. No se incorporan a este árbol otros incrementos Android de ramas o repositorios distintos sin revisión explícita.

La prueba entre procesos se reproduce con `tests/gui/supervisor_file_interop.py` desde WSL y usa `desktop_readonly_views_windows.py` para Flet nativo con endpoints efímeros propios. Véase [guía de intercambio](SUPERVISOR_MISSION_CONSUMER.md).
