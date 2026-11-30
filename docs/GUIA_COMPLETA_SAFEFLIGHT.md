# Guía completa de SafeFlight

Referencia de consolidación: 29/11/2026. Fuente principal: `candidate`, rama local `main` una vez completados los controles de [consolidación](CONSOLIDACION_REPOSITORIO.md). La nueva main conserva el historial público e incorpora el código multidrón y visual de `828a8bc`; [procedencia y matriz](INTEGRACION_HISTORIA_PUBLICA.md). Las referencias `fe42e35` y `5997aee` quedan como recuperación local, sin exigir que sean ancestros del nuevo historial público.

## Objetivo y capacidades

SafeFlight Desktop supervisa vehículos ArduPilot mediante una interfaz nativa Flet. La vista individual conserva conexiones, vídeo, mapa, telemetría, importación de planes y controles protegidos. La vista de flota mantiene dos conexiones y estados independientes y permite ejecutar recorridos GUIDED en SITL local con autorización explícita. No es un planificador agéntico, un autopiloto ni un sistema de evitación de colisiones.

La telemetría, la validación de archivos, la autorización y la ejecución son etapas distintas. Un ACK MAVLink no confirma finalización; un archivo `.plan` aceptado no prueba un vuelo; un estado externo COMPLETED no autoriza comandos.

## Arquitectura y tecnologías

```mermaid
flowchart LR
  E[src/safeflight/app.py] --> S[SafeFlightApp: individual]
  E --> F[FleetApp: --fleet]
  S --> D[DroneManager]
  F --> R[Fleet: VehicleSession por vehicle_id]
  R --> D
  D --> G[CommandGuard]
  G --> C[DroneConnection / IsolatedConnection]
  C --> M[DroneKit / pymavlink / ArduPilot]
  S --> V[flet-video: reproductor RTSP nativo]
  F --> VF[FleetVideo por vehículo]
  P[Perfiles / rutas JSON] --> S
  P --> R
  A[Archivo supervisor-view/2] --> O[SupervisorFleetAdapter: solo lectura]
  O --> F
```

Entorno actual: Python 3.14, Flet 1.1.4 (con flet-video), DroneKit 2.9.2, pymavlink 2.4.50 y PyInstaller 6.22.3, instalados con uv; las versiones completas están en `uv.lock`. Comprobado en macOS; la última validación en Windows fue con CPython 3.12.1, Flet 0.82.0, pymavlink 2.4.49 y PyAV 19.0.2. La aplicación y sus entornos no se confunden con los clones usados para compilar.

## Modos y estructura

- `uv run safeflight`: vista individual; barra lateral inicialmente oculta. Los tres IconButton intercambian mapa/vídeo y abren/cierran controles y telemetría.
- `uv run safeflight --fleet`: ventana de flota SITL con selector, tarjetas, mapa y vídeos independientes. Arranca desconectada y en MONITOR.
- `uv run safeflight --self-check`: diagnóstico de dependencias/recursos sin abrir conexiones ni volar.
- `scripts/fleet_ui.py`: entrada de laboratorio con flota sintética o web; no sustituye la entrada Windows de producción.
- `scripts/sitl/console_flight.py`: consola de vuelo solo para SITL (autorización SITL de la app, teclado con pynput); sustituye a los menús de consola antiguos `main.py` y `main_production.py`, que ya no podían volar.
- `android/`: aplicación Kotlin independiente; no condiciona la consolidación Windows.

El [inventario](INVENTARIO_TECNICO.md) describe cada módulo propio relevante, sus entradas, salidas y relaciones.

## Conexiones, identidad y reconexión

La vista individual usa perfiles TCP, UDP de escucha o UDP hacia un destino. La flota usa TCP/UDP aislados en `127.0.0.1` y bloquea hardware/no-loopback. Cada sesión de flota combina identidad lógica, SYSID esperado, COMPID del autopiloto, endpoint/peer y UUID de conexión. Seleccionar otro vehículo no mezcla sus sockets ni cambia el destinatario de una orden ya capturada.

HEARTBEAT confirma presencia e identidad, no por sí solo procedencia SITL o permiso de vuelo. `SimulationProvenance`, estado pre-arm y condiciones de retorno intervienen en la autorización. Un peer ambiguo, SYSID inesperado, enlace obsoleto o UUID sustituido revoca/bloquea permisos. Una reconexión necesita autorización nueva; no restaura la anterior. Configurar un endpoint requiere desconectar el vehículo afectado.

La monitorización de pérdida de enlace no garantiza poder enviar LAND tras perder el transporte. `_handle_link_loss` suspende permisos y detiene controladores; la flota inhibe heartbeat saliente al detectar pérdida de entrada; el failsafe propio del autopiloto es independiente. No se han modificado failsafes. La retención al cerrar una ventana mientras hay estado armado/desconocido tampoco protege contra apagar el PC o terminar el backend por fuerza.

## Multidrón e interfaz

Dos vehículos simultáneos están documentados con TCP 15760/15761 y SYSID 1/2. La flota conserva rutas, parámetros de ensayo, velocidad, permisos, errores, telemetría y vídeo por vehículo. El selector cambia el control manual y su editor; el otro vehículo sigue supervisado. Las órdenes requieren capturar identidad y UUID, no solo el valor actual del selector.

Se conservan GUIDED, ARM, TAKEOFF, LAND, RTL, controles manuales y ejecución de trayectoria cuando los guardas los permiten. El diálogo de simulación exige cinco confirmaciones y escribir el SYSID. LAND/RTL de recuperación tienen autorización explícita restringida; no reactivan navegación automáticamente. La vista individual conserva su checklist físico heredado, sin validación física añadida en este trabajo.

La corrección visual usa IconButton nativo para los tres controles de icono. Los handlers y los archivos de flota no cambian entre las dos ramas consolidadas. [Validación visual](operations/single-view-visual-validation.md).

## Mapa y telemetría

`flet-map` muestra posición, HOME, waypoints y rutas según el modo. La flota dibuja marcadores/rutas identificados por vehículo y sus colores. La cartografía de fondo requiere acceso al proveedor de teselas; sin él puede faltar la imagen de fondo aunque la telemetría siga disponible. No se presenta el mapa como un servicio cartográfico offline.

GPS, altitud relativa HOME/MSL, rumbo, armado, modo, velocidad y batería proceden de MAVLink/DroneKit. `FlightConditions` separa velocidad horizontal `hypot(vx,vy)` y vertical ascendente `-vz` y verifica parámetros de retorno sin escribirlos. Los valores desconocidos del contrato permanecen desconocidos; la UI heredada puede conservar el último dato, por lo que debe leerse junto con edad/estado del enlace. Esta consolidación no añade un estimador Desktop de autonomía ni garantiza un monitor multibatería.

Las conversiones y valores inválidos están en [el contrato MAVLink](../shared/protocols/mavlink-telemetry-contract.md). La posición de un snapshot externo del supervisor está marcada como externa y no sustituye la identidad ni la telemetría de la conexión local.

## Misiones

| Capacidad | Alcance real |
|---|---|
| Dibujar/escribir ruta | Puntos `lat, lon, alt` por vehículo; persistencia de flota |
| Recorrido | Secuenciador GUIDED con destinos y progreso por conexión |
| Detener trayectoria | Detiene secuenciador/intenta mantener posición bajo guarda; no implica LAND, DISARM ni misión completada |
| Importar QGC `.plan` | Parseo, tipo de vehículo, comandos/frames, avisos, mapa y hash del archivo |
| Exportar | Persistencia propia de rutas/configuración; no se acredita un exportador general QGC desde la flota |
| Upload al autopiloto / AUTO | No hay ejecución AUTO acreditada; no confundir importar un archivo con MISSION_COUNT/MISSION_ITEM y ejecución embarcada |
| Resultado SITL | Lectura de informe y recibo HMAC según contrato; autenticidad limitada a quien posee la clave |

[Compatibilidad exacta del parser](integration/qgc-plan-compatibility.md): SimpleItem y lista cerrada ArduCopter/ArduRover; PX4/ComplexItem y otros formatos se rechazan. Un aviso de ausencia de LAND/RTL no equivale a certificación de finalización. El análisis de fichero no puede demostrar eventos de vuelo.

## Vídeo y cámaras

Individual: reproductor RTSP nativo (`flet-video`/libmpv, `src/safeflight/ui/live_video.py`) con reconexión automática, cambio de perfil/fuente y estado de vídeo por eventos; AR dibujada en un `Canvas` superpuesto. Flota: un reproductor RTSP nativo por tarjeta (`src/safeflight/ui/live_video.py`) o, para fuentes `sim:`, imagen SIMULADO de `FleetVideo` con estados de obsolescencia/posible congelación. Dos vídeos sintéticos cambiantes están probados; ello no acredita dos cámaras físicas o dos RTSP reales simultáneos. Una imagen repetida puede ser una escena estática; no demuestra pérdida de red.

La proyección AR de HOME/waypoints es aproximada sin calibración. No convierte el vídeo recibido en fotografía georreferenciada ni ejecuta fotogrametría. El diseño de cámara virtual queda separado en [cámaras y agricultura](CAMARAS_VIRTUALES_Y_AGRICULTURA.md).

## Relación con el TFG y límites

El productor de agentes conserva interpretación, planificación, validación, autorización y evidencias. SafeFlight consume un snapshot JSON de solo lectura; no recibe una orden operativa de un LLM. [Contrato e integración pendiente](INTEGRACION_AGENTIC_MISSION_CONTROL.md).

No están acreditados vuelo físico multidrón, cámara MK32, AUTO, cuatro cámaras, fotografías virtuales integradas, cobertura agrícola real ni evitación de colisiones. La matriz de [estado y roadmap](ESTADO_FINAL_Y_ROADMAP.md) distingue implementación, tests, demostración y prioridades académicas.

## Vistas externas de solo lectura

La flota separa Operación local, Fotografías virtuales y Misión del Supervisor. Las fotos se cargan por álbum/sidecars con identidad y hash; la AGL de la demo es sintética, no telemetría local. La misión usa supervisor-view/2 con extensión mission/1, preserva evidencia/timeline y distingue OFFLINE/HISTÓRICA sin conceder autoridad ni declarar LIVE. [Guía de uso y validación entre proyectos](SUPERVISOR_MISSION_CONSUMER.md).
