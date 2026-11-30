# SafeFlight Desktop: flota local de simuladores

La vista `safeflight --fleet` mantiene N sesiones independientes y demuestra dos ArduCopter SITL. El arranque sin argumento conserva la interfaz individual y su checklist físico. La flota de esta iteración rechaza endpoints distintos de `127.0.0.1` y autorizaciones físicas: no ofrece control multidrón de hardware.

```mermaid
flowchart LR
    UI[Selector y controles Flet] --> F[Registro Fleet]
    F --> A[drone_01 / SYSID 1 / generación A]
    F --> B[drone_02 / SYSID 2 / generación B]
    A --> GA[CommandGuard A]
    B --> GB[CommandGuard B]
    GA --> CA[Socket exclusivo A]
    GB --> CB[Socket exclusivo B]
    CA --> SA[ArduCopter SITL A]
    CB --> SB[ArduCopter SITL B]
    T[Supervisor externo / LangGraph] --> R[Adaptador de lectura]
    R --> UI
```

## Componentes y reutilización

- `src/safeflight/fleet/fleet.py`: `VehicleConfig`, `VehicleSession`, `Fleet`. Identificador estable independiente de SYSID y puerto. Rechaza identificadores, SYSID y destinos duplicados. Cada reconexión crea un gestor y un UUID nuevos; no sustituye el gestor ajeno. Configuración y rutas persistidas en `fleet.json`, fuera del ejecutable. La autorización nunca se persiste.
- `src/safeflight/link/drone_manager.py`: lógica reutilizada de conexión, modos, ARM, TAKEOFF, LAND, RTL, control manual y seguimiento GUIDED. Se añade únicamente una factoría opcional de conexión. El transporte individual previo sigue siendo el predeterminado.
- `src/safeflight/link/isolated_connection.py`: socket TCP exclusivo sin reconexión automática o UDP conectado a una tupla IP/puerto fija. UDP no aprende clientes, no usa broadcast ni SO_REUSEADDR. El filtro recibe los bytes antes del arranque de DroneKit. Se verifica el peer efectivo del socket antes de cada comando.
- DroneKit 2.9.2 no admite inyectar un master. Se prepara su cola e hilos sobre un UDP loopback temporal que **nunca se inicia**, se cierra ese socket y se sustituye por el transporte aislado antes de `Vehicle.initialize`. No se parchean factorías globales ni conexiones de otros vehículos. `FleetVehicle.initialize` conserva el handshake de DroneKit con un plazo para heartbeat/modo/parámetros. Se desactiva el cambio silencioso de `target_system` de DroneKit: un destino equivocado se rechaza. `FleetVehicle.simple_takeoff` construye el mensaje con SYSID/COMPID explícitos.
- `src/safeflight/safety/command_guard.py`: filtro y sesiones existentes reutilizados; `bind_route` activa la comprobación adicional para flota. La sesión queda vinculada a un UUID de conexión. En cada transmisión vuelve a comprobar vigencia, identidad y destino; no basta con haber expedido un permiso. Rechaza SYSID 0, COMPID 0 y comandos de otro vehículo. SET_MODE no tiene COMPID en el protocolo: exige su SYSID explícito y el socket exclusivo.
- Identidad entrante SYSID/COMPID se comprueba antes de entregarla al estado de DroneKit. Otro autopiloto deja la conexión en fallo y revoca su sesión, sin mezclar su telemetría. Una ruta TCP con varios sistemas visibles también se bloquea.
- `Fleet.start` supervisa **todos** los gestores a 25 Hz. Seleccionar otro vehículo detiene el control manual anterior; no detiene la trayectoria del otro. El hilo es independiente de la selección y del refresco de pantalla.
- Vídeo por vehículo: las fuentes RTSP usan el reproductor nativo (`src/safeflight/ui/live_video.py`, uno por tarjeta, que nunca se retira); las `sim:` las dibuja `src/safeflight/fleet/fleet_video.py` como imagen SIMULADO encima. Detener/reconectar un vídeo no cambia el otro. La demostración usa dos fuentes simuladas, no dos cámaras físicas.
- `src/safeflight/ui/fleet_app.py`: mapa con marcadores y rutas por color, tarjetas de vídeo y estado, selector, edición por mapa o coordenadas, configuración independiente y botones de vuelo. Los eventos capturan vehículo y generación antes de programar el trabajo. LAND/RTL pueden cancelar una secuencia de despegue pendiente antes de adquirir su bloqueo individual.
- Los eventos, autorizaciones, comandos y muestras de telemetría se guardan en `logs/fleet/<sesión>/<vehicle_id>.jsonl`, con UUID de conexión. Las evidencias incluidas usan solo simuladores.

## Pérdida de enlace, revocación y cierre

Heartbeat entrante ausente más de 2 segundos revoca la sesión de ese vehículo y detiene sus controladores. Además se inhibe el heartbeat GCS saliente de ese enlace para no ocultar al SITL un fallo del tramo de recepción. Se restaura al observar desarmado o por una autorización explícita válida. **SafeFlight no envía LAND/RTL automáticamente**: el failsafe del autopiloto actúa por su configuración. En la demostración `FS_GCS_ENABLE=1` produjo RTL y desarmado del vehículo afectado.

Cerrar/recargar una sesión Flet revoca todas sus sesiones y detiene los controladores sin reanudar rutas. En la ventana nativa Windows, CLOSE se bloquea mientras un vehículo conectado está armado o su estado armado es desconocido: el host y sus enlaces siguen vivos, y se revocan las autorizaciones. Mientras vive el proceso anfitrión se conservan enlaces, identidad y trayectorias para volver a abrir la página. Cerrar el proceso finaliza sus sockets; no se promete retención después de terminar el ejecutable. Las trayectorias/configuraciones guardadas sí sobreviven, las autorizaciones no.

Si el simulador ya está armado, el diálogo ofrece una autorización explícita de **recuperación solo LAND/RTL**. Mantiene procedencia, SYSID escrito, cinco confirmaciones, conexión exacta y failsafe; no permite ARM, TAKEOFF, GUIDED ni setpoints. Resuelve el regreso a la UI tras una revocación sin permitir una nueva sesión de navegación en vuelo.

La flota tiene su checklist de cinco puntos SITL y rechaza la autorización física de `CommandGuard.authorize`. El checklist físico anterior de la interfaz individual no se ha reducido ni sustituido.

## Integración con el supervisor

`src/safeflight/supervisor/fleet_adapter.py` recibe este contrato, desde un JSON seleccionado en la interfaz:

```json
{
  "schema": "safeflight.supervisor-view/1",
  "vehicles": [
    {"vehicle_id": "drone_01", "state": "NAVIGATING",
     "position": {"lat": 41.3877, "lon": 2.1689},
     "trajectory": [{"lat": 41.388, "lon": 2.169, "alt": 3}]},
    {"vehicle_id": "drone_02", "state": "IDLE", "trajectory": []},
    {"vehicle_id": "rover", "state": "IDLE", "trajectory": []}
  ]
}
```

Se validan identidades y coordenadas antes de aplicar el snapshot. Estados externos aparecen como `TFG:`; sus rutas y posiciones son grises. No sustituyen la telemetría MAVLink, no asignan una ruta ejecutable ni autorizan/controlan un vehículo. No se importa LangGraph ni se modifica el supervisor principal. La alimentación automática desde el supervisor queda pendiente: esta entrega implementa el adaptador y la carga manual, no otro orquestador.

## Límites comprobables

- Validado con dos SITL y emisores sintéticos; registro extensible a N, sin prueba de carga ni vuelo de N>2. No añade evitación de colisiones ni duplica la coordinación espacial del supervisor.
- Control local TCP/UDP; serial, radio, VPN y hardware multidrón excluidos.
- Los campos de identificación SITL no son autenticación criptográfica. Las pruebas usan endpoints directos de contenedores propios, con sus IDs y publicación de puertos acreditados. No se acredita un router MAVLink arbitrario que pueda reenviar a destinos ocultos.
- Navegación mediante SET_POSITION_TARGET_GLOBAL_INT en GUIDED. No se suben misiones AUTO. La importación visual de QGC `.plan` de la vista individual es otra funcionalidad.
- Las teselas de mapa requieren red y condiciones del proveedor; el cliente utiliza el mismo proveedor Esri World Imagery de la vista individual, identifica su User-Agent y muestra atribución. Telemetría y control no dependen del mapa.
- La validación final sí ejecutó el vuelo completo mediante los botones nativos Windows: GUIDED, ARM, TAKEOFF, rutas, LAND/RTL y ambos DISARM. Véase `docs/evaluation/multidrone-windows-e2e`.
- No hay prueba de dos RTSP reales simultáneos: sí de dos vídeos simulados independientes. No se ha probado físicamente el Cube Orange.
