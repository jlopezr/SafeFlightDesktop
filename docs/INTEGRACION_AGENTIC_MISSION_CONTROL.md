# Integración con Agentic_Drone_Mission_Control

## Implementación existente

SafeFlight no incorpora agentes ni un planificador nuevo. `src/safeflight/supervisor/fleet_adapter.py` consume un archivo JSON mediante `ingest(snapshot)`; `FleetApp.load_supervisor` lo abre bajo petición. El contrato vigente es [safeflight.supervisor-view/2](integration/tfg-readonly-contract.md), con compatibilidad visual de versión 1 y la extensión opcional `tfg.safeflight-mission/1` del productor ec3e16d90. [Consumidor, fixtures y demostración real](SUPERVISOR_MISSION_CONSUMER.md). El intercambio periódico lee current.json cada 2 s y observation.json cada 0,5 s en instancias separadas del adaptador. [Procedimiento y contratos del replay](REPLAY_OBSERVATION_VIEW.md). No hay API REST, bus de eventos ni ejecución remota habilitados por esta interfaz.

| Campo/interfaz | Semántica |
|---|---|
| run_id y timestamp | Ejecución externa inmutable y orden temporal; rechaza regreso a ejecución reemplazada o snapshot repetido/anterior |
| vehicles[].vehicle_id | Identidad registrada; validar alias explícitos, especialmente `rover` frente a `rover_01` del productor |
| plan.id / plan.sha256 | Identificador y hash hexadecimal de bytes; el formato no prueba autenticidad ni que Desktop tenga el archivo |
| state / progress | Estado declarado; índice y número de waypoints coherentes; no convierten último waypoint en finalización segura |
| position / relative_altitude_m | WGS84 y metros relativos HOME; desconocido puede ser null |
| horizontal_speed_mps / vertical_up_mps | Módulo horizontal y componente vertical positiva hacia arriba |
| mode / armed | Declaraciones de la fuente, distintas del estado y permisos de la sesión MAVLink local |
| errors / trajectory | Texto diagnóstico y puntos para visualización; no instrucciones ejecutables |

El adaptador rechaza identidades duplicadas, medidas inválidas y progreso incoherente. Los datos aparecen como EXTERNAL_READ_ONLY, con edad y marca de obsolescencia tras 5 s. El productor debe escribir un temporal y renombrarlo atómicamente. No se autentica MAVLink mediante un snapshot ni se renuevan permisos de CommandGuard.

La identidad operativa local combina `vehicle_id`, SYSID/COMPID esperado, endpoint/peer y UUID de conexión. El hash de plan, run_id de agentes y UUID de enlace son conceptos distintos: no intercambiarlos. Reasignar una tarea a otro vehículo requiere identidad y plan nuevos; un alias visual no cambia un SYSID.

## Archivos de misión y evidencias

`MissionPlan.load_plan` valida el subconjunto QGC y produce metadatos/hash/avisos para el mapa. `SitlResult` asocia un resultado a vehículo, ejecución y hash. `SitlTrust` comprueba un recibo HMAC con clave externa; acredita posesión de clave y bytes, no por sí mismo verdad física o vuelo. No incluir claves de confianza en el repositorio.

Estas interfaces de lectura no habilitan upload/AUTO ni navegación desde el supervisor. Una autorización del productor, una validación MCP y la autorización local no son intercambiables. La consolidación no modifica el repositorio TFG ni sus contratos.

## Correspondencia conceptual con los agentes

| Etapa del productor | Proyección segura a Desktop | Estado de integración |
|---|---|---|
| Solicitud e interpretación | Resumen informativo, sin instrucciones de vuelo | Propuesta de metadatos adicionales |
| Plan por vehículo/versión | plan.id/hash + archivo compatible para inspección | Extensión mission consume plan_version, manifiesto y hashes |
| Análisis MCP / validación | Estado, errores y evidencia referenciada | No hay ejecución de herramientas MCP desde Desktop |
| Autorización y revocación | Mostrar decisiones con procedencia; mantener permisos separados | No se importan autorizaciones operativas |
| Ejecución/telemetría | mode, armed, posición y progreso con timestamp | Lector snapshot existente; MAVLink local independiente |
| Eventos de indisponibilidad/error/batería | Proyectarlos a snapshot y errores | Envoltura de eventos propuesta, no consumida |
| Replanificación | run_id/versiones nuevos, hash nuevo, estados pendientes de revisión | Propuesta de enlace de linaje; no autoejecución |
| Finalización | Mostrar resultado y alcance de confirmación | No certificar LAND/DISARM solo por progreso=100 % |

El productor posee estados y evidencias de agentes; Desktop no debe reconstruir eventos nunca registrados. Replays deben conservar reloj y origen y no presentarse como telemetría actual. La [envoltura supervisor-event/1](integration/tfg-readonly-contract.md) está propuesta, no implementada como endpoint.

## Consumidor de misión y siguiente actualización

El productor real exporta snapshots v2 con extensión de misión desde sus evidencias; SafeFlight los valida y representa en la pestaña Misión del Supervisor. Los casos originales aceptados/rechazados y el lector se fijan a ec3e16d90. Se muestran hashes, versión, SYSID/origen, estados y state_basis, autorización/vencimiento, retención, verificación declarada y timeline. La exportación histórica no se convierte en telemetría LIVE ni transfiere permisos a CommandGuard. Una replanificación requiere nuevos identificadores/hashes y evidencia; no se inventa su linaje en Desktop.

Antes de automatizar el refresco: acordar versión del esquema, reloj, frecuencia, límites de tamaño, política de antigüedad, mapeo `rover_01↔rover`, referencias de evidencias y prueba de sustitución de run_id. Cualquier futuro despacho de órdenes requiere otro contrato revisado, autenticado y validado en simulación; no se añade aquí.

Para imágenes, proponer artefactos inmutables con capture_id, camera_id, vehicle_id, mission/run/plan hash, pose/tiempos/origen, ruta y SHA-256. El snapshot v2 no incorpora hoy un campo de capturas: no insertar uno sin versionar y probar el lector. [Diseño de cámara virtual](CAMARAS_VIRTUALES_Y_AGRICULTURA.md).

## Verificación

`tests/fleet/test_adapter.py` cubre ingestión, datos inválidos, identidad, tiempos, obsolescencia y separación respecto a permisos. `tests/desktop/test_sitl_result.py`, `test_sitl_trust.py` y `test_sitl_authorization.py` cubren archivos/resultados/recibos. La [campaña de intercambio](evaluation/camera-supervisor-integration-20261129/REPORT.md) sí ejecuta entre procesos el productor real y la lectura Flet de PLANNED/COMPLETED histórico, con tráfico MAVLink nulo en los endpoints de prueba. No acredita una conexión viva ni un vuelo nuevo.
