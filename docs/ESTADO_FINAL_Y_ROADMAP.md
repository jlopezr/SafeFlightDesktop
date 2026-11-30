# Estado final y roadmap

Fecha de referencia: 30/11/2026. Implementada no significa validada en hardware.
El replay visual añade dos drones y rover sin nuevas simulaciones. La corrección
geométrica supera CI nativa en ambas arquitecturas Mac, Windows y Linux; los
builds y la publicación final conservan su HEAD propio. [Guía de replay](REPLAY_OBSERVATION_VIEW.md).
La revisión gráfica manual del EXE por el usuario sigue siendo una comprobación separada.

| FUNCIONALIDAD | IMPLEMENTADA | PROBADA | DEMOSTRADA | PARCIAL | PENDIENTE | PRIORIDAD | EVIDENCIA |
|---|---|---|---|---|---|---|---|
| GUI individual | Sí | Python + GUI nativa | Windows, iconos/paneles/mapa-vídeo | No vuelo físico | Revisión gráfica manual del EXE definitivo pendiente | P0 | [capturas actuales](evaluation/consolidation-20261129/README.md) |
| GUI de flota | Sí | Lógica, GUI y E2E histórico | Dos SITL / vídeos sintéticos | Solo simulación local | Ensayos en más equipos | P0 | [campañas](evaluation/multidrone-stabilization/README.md) |
| Dos conexiones MAVLink | Sí | TCP/UDP, identidad/peer/UUID | Dos autopilotos SITL | No router arbitrario ni hardware | Pruebas por topología futura | P0 | tests/fleet/test_transport_matrix.py |
| Selector de dron | Sí | Captura de destinatario y GUI | Sin perder el otro enlace | No certificación universal | — | P0 | tests/fleet/test_final_regressions.py |
| Mapa multidrón | Sí | UI/marcadores/rutas | Windows/SITL | Fondo depende de teselas externas | Operación offline opcional | P0 | [E2E](evaluation/multidrone-windows-e2e/README.md) |
| GUIDED | Sí | Guardas/controladores/E2E | 24 checks fuente y 25 EXE históricos | No físico | Nuevos ensayos al cambiar control | P0 | validation/final-20261128/exe-e2e (externo) |
| AUTO | No acreditado | Bloqueos/modos | No misión AUTO | Modo puede mostrarse en telemetría | Upload/contrato/seguridad si se elige | P2 | [compatibilidad](integration/qgc-plan-compatibility.md) |
| `.plan` | Importador/validador | Casos soportados/rechazados | Inspección/mapa/hash | No upload/AUTO ni exportación general | Decidir cadena agrícola de ejecución | P0/P1 | src/safeflight/mission/mission_plan.py |
| Cámara individual | Reproductor RTSP nativo (flet-video) | RTSP de pruebas en macOS | Patrones de prueba | Sin nueva cámara física; pendiente en Windows | Verificar fuente real bajo autorización | P1 | tests/desktop/test_video_status.py |
| Cámaras múltiples | Receptores por vehículo | Dos fuentes sim: cambiantes | Vídeos sintéticos | No dos cámaras físicas acreditadas | Dos RTSP independientes con pose | P1 | src/safeflight/fleet/fleet_video.py |
| Fotografías virtuales | Proveedor CLI y panel Flet | 131 correctos y un test específico Windows omitido en Linux; regresiones Windows | Dos capturas IGN, cuadrícula y replay | Panel Flet/galería, sin captura desde pose SITL | Licencia para redistribuir motor, AGL y productor de pose SITL | P1 | [demo](evaluation/virtual-camera-20261129/REPORT.md) |
| Metadatos geográficos de fotografía | PNG más sidecar | Identidad, hash y geometría plana | Huella EPSG:4326/3857 y AGL sintética | Sin GeoTIFF/EXIF ni exactitud topográfica | Calibración, relieve y datum vertical | P1 | [contrato](VIRTUAL_NADIR_CAMERA.md) |
| Cobertura agrícola | No | No | No | Fórmulas y métricas propuestas | Huellas/parcela/solape y referencia | P1 | diseño de cámara |
| Simulador integrado | Launcher/verificación laboratorio | Evidencias aisladas | ArduCopter SITL | Binario/imagen externos, no instalador embebido | Portabilidad del laboratorio | P0/P1 | scripts/sitl/fleet_sitl.py |
| Interfaz con agentes | Snapshot v2 + mission/1 y observation/1 en lectores separados | Fixtures originales, invariantes y GUI nativa | Replay ArduPilot SITL de tres vehículos, mapa/trazas y misión histórica | Sin transporte LIVE ni autoridad local | Observar dos SITL vivos con salida pasiva revisada | P1 | [intercambio](SUPERVISOR_EXCHANGE_AND_CAMERA_INPUTS.md) |
| Replay visual de tres vehículos | Sí, fuente real del TFG | Contrato/replay_clock, separación y GUI Windows | Drones/rover, estados y trazas históricas | AGL desconocida; no LIVE acreditado | Salidas pasivas para observar dos SITL vivos | P1 | [replay](REPLAY_OBSERVATION_VIEW.md) |
| Entrada de pose SITL para cámara | Replay de dos tlogs y consumidor offline del observador TFG | Hashes/CRC, identidad, tiempos, unidades y clases de fuente | Posiciones contrastadas con observador real | Sin AGL verificable, montaje ni continuidad temporal acreditada | Fuente AGL, sincronización y referencia de montaje | P1 | [evidencia](evaluation/supervisor-exchange-20261130/REPORT.md) |
| Windows EXE | Sí | Build/self-check/GUI | Builds con commit propio | No equivalencia automática con HEAD posterior | Construir cada nueva revisión | P0 | [consolidación](CONSOLIDACION_REPOSITORIO.md) |
| Android | Código/contratos/build histórico | 25 unitarios y emulador históricos | API36 con datos de prueba | Rama independiente, APK antiguo dirty | Revalidar su revisión por separado | P2 | docs/evaluation/evidence/android-api36/report.json |
| SIYI MK32 | Objetivo | No físico | No | Procedimiento de instalación | Equipo, red, APK y pruebas reales | P2 | deployment/mk32.md |
| Hardware físico | Bloqueos/checklist existentes | Sin nuevo ensayo | No vuelo acreditado aquí | Recepción previa no equivale a vuelo | Campaña y autorización separadas | P2 | operations/flight-test-checklist.md |

## Orden académico recomendado

1. **Cerrar P0:** main limpia, procedencia de fuentes/builds, tests y GUI, aislamiento de identidad y documentación de límites. No ampliar AUTO para terminar esta consolidación.
2. **Conectar lectura del productor:** un snapshot v2 auténtico por misión y versión, estados/errores y reemplazo de plan, sin importar autorizaciones. Medir frescura y comprobar identidad.
3. **Captura virtual:** el worker CLI y las dos capturas están demostrados; antes de empaquetar el motor, aclarar su licencia. El panel Flet ya importa fotografías con metadatos; completar productor de pose/AGL.
4. **Dos cámaras virtuales:** identidad/SYSID/conexión, caché, vigencia y deadlines comprobados offline. Pendientes snapshots sincronizados de SITL y validación del montaje/calibración.
5. **Misión agrícola evaluable:** parcela/huellas, cobertura/solape, coste y limitaciones de las ortofotos. Comparar con referencias geométricas; no inferir estado agronómico real.
6. **Extensiones opcionales:** AUTO/upload si es necesario, múltiples streams reales, fotogrametría, Android/MK32 y hardware con campaña propia. Cada una exige otro alcance de seguridad y validación.

La validación actual de RTSP puede quedar omitida si falta el servidor local; las fuentes históricas se etiquetan con su versión. Los resultados y el fallo inicial de foco del runner se conservan en el [informe de consolidación](CONSOLIDACION_REPOSITORIO.md), sin presentar capturas de otra ventana como evidencia.
