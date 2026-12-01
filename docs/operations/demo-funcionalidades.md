# Funcionalidades de SafeFlight: cómo enseñarlas y probarlas

Lista de funcionalidades con una demostración para cada una. Requisitos de cada demo:

- 🟢 solo la app;
- 🔵 generador de telemetría sintética o servidor RTSP de prueba (Docker), sin hardware;
- 🟠 SITL de ArduPilot: `docker compose -f docker/sitl/compose.yaml up -d` y perfil «SITL / SIMULACIÓN» (un dron). Para la flota, `python scripts/sitl/docker_sitl.py up -n 2` arranca los drones 1 y 2 con SYSID 1/2 en TCP 127.0.0.1:15760/15761, los valores por defecto de la flota (`up` sin número coge el primer número libre; `ls` y `down` para listarlos y pararlos);
- 🔴 hardware real.

## Preparación

```bash
uv sync
docker compose -f docker/rtsp-test-server/compose.yaml up -d   # vídeo de prueba en rtsp://127.0.0.1:18554/test
```

## 1. Vista individual (`uv run safeflight`)

| Funcionalidad | Cómo enseñarla | Qué mirar |
|---|---|---|
| **Autodiagnóstico** 🟢 | `uv run safeflight --self-check` | JSON con dependencias, vídeo, dialectos MAVLink, perfiles e idioma; `"ok": true` |
| **Interfaz y paneles** 🟢 | Abrir la app; ☰ abajo a la izquierda (controles), botón de barras abajo a la derecha (telemetría), ⇄ arriba (intercambiar mapa y vídeo) | Cada panel se abre y se cierra por separado; el intercambio no corta el vídeo |
| **Perfiles de conexión** 🟢 | Barra lateral → «Editar perfiles…»: crear, duplicar, editar, eliminar, restaurar de fábrica | Validación de campos (puertos, URL RTSP); se guardan en la carpeta de configuración del usuario (`SafeFlight`) |
| **Vídeo RTSP** 🔵 | Perfil «SITL / SIMULACIÓN» con el servidor de prueba en marcha | Recuadro «EN DIRECTO» con la carta de ajuste; al parar el contenedor pasa a «Sin señal» y reconecta solo al volver |
| **Telemetría MAVLink** 🔵 | `uv run python scripts/mavlink/mavlink_test_sender.py --target 127.0.0.1:14560` y CONECTAR | Barra inferior (modo, altura, velocidad, satélites), panel de telemetría con gráfica de altura, «MAVLink: OK · último heartbeat» |
| **Pérdida de enlace** 🔵 | El mismo generador con `--drop-after 10 --drop-for 8` | El estado pasa a «sin heartbeat» u «obsoleta» y se recupera solo; la sesión de control se suspende |
| **Mapa** 🟢 | Mover y hacer zoom; «Guardar esta vista como ubicación inicial» / «Olvidar vista guardada» | Imagen de satélite (requiere internet); la vista guardada se conserva al reiniciar |
| **Seguimiento del dron** 🔵 | Con el generador conectado, activar «Seguir dron» | El mapa se centra en el dron; al moverlo a mano se desactiva el seguimiento |
| **Realidad aumentada** 🔵 | Interruptor «Realidad aumentada (AR)» con telemetría y vídeo | HOME y puntos de misión dibujados sobre el vídeo, con aviso si la cámara no está calibrada |
| **Solo monitorización** 🔵 | Conectar sin autorizar e intentar despegar | TAKEOFF, LAND y RTL bloqueados; «SOLO MONITORIZACIÓN · comandos bloqueados» |
| **Autorización y vuelo** 🟠 | Contra un SITL: «Autorizar control…», lista de comprobación y SYSID; después TAKEOFF y LAND | Rechaza un SYSID equivocado; la sesión caduca a los 20 min; «Revocar» vuelve a monitorización |
| **Control por teclado y trayectorias** 🟠 | Con la sesión autorizada: modo Teclado (flechas, A/D, W/S) o una trayectoria creada con clics en el mapa | El dron simulado responde; ESC o «Detener» lo deja en el sitio |

## 2. Misiones y resultados SITL (vista individual, barra lateral)

| Funcionalidad | Cómo enseñarla | Qué mirar |
|---|---|---|
| **Importar `.plan` de QGroundControl** 🟢 | «Importar .plan» → `tests/desktop/fixtures/missions/arducopter_agent_export.plan` | Ruta en el mapa, resumen (ítems, distancia), avisos, «pendiente de validación en simulación»; no se envía nada al dron |
| **Rechazo de planes no válidos** 🟢 | Importar un `.plan` de PX4 o con un ítem complejo (survey) | Motivo claro del rechazo; la misión no se carga |
| **Importar resultado SITL** 🟢 | «Importar resultado SITL» → `result.json` de `tests/desktop/fixtures/sitl/arducopter_pass` (o `_fail`) | Veredicto, comprobación de evidencias (hash) y procedencia; un resultado sintético avisa de que no valida nada |
| **Guardar e importar trayectorias** 🟢 | Puntos en el mapa → «Guardar trayectoria» → «Borrar trayectoria» → «Importar trayectoria» | La ruta vuelve tal cual |

## 3. Flota (`uv run safeflight --fleet`)

| Funcionalidad | Cómo enseñarla | Qué mirar |
|---|---|---|
| **Flota sintética sin SITL** 🔵 | Terminal 1: `uv run python scripts/mavlink/fleet_synthetic.py`. Terminal 2: `uv run python scripts/fleet_ui.py --synthetic`. Conectar cada dron | Dos tarjetas independientes con vídeo simulado (colores distintos), telemetría, SYSID 1 y 2, iconos en el mapa |
| **Selector de vehículo** 🔵 | Cambiar el dron del selector | Cambia solo el control manual; el otro sigue supervisado y nada se mezcla |
| **Autorización SITL por vehículo** 🔵/🟠 | «Autorizar SITL» en un dron: cinco confirmaciones y SYSID | Solo autoriza ese dron; el otro sigue en monitorización. Con la flota sintética la autorización pasa, pero el despegue se rechaza (el par sintético no se puede armar) |
| **Vuelo simultáneo GUIDED** 🟠 | `scripts/sitl/fleet_sitl.py` (dos contenedores SITL), autorizar ambos, ARM, TAKEOFF, asignar trayectorias | Cada dron sigue su ruta; «Detener trayectoria» lo deja en el sitio |
| **Recuperación LAND/RTL** 🟠 | Cerrar la ventana con un dron armado | El cierre se bloquea, se revocan las sesiones y se pide autorizar la recuperación |

## 4. Supervisión y cámara (pestañas de la flota)

| Funcionalidad | Cómo enseñarla | Qué mirar |
|---|---|---|
| **Misión del Supervisor (solo lectura)** 🟢 | Pestaña «Misión del Supervisor» → `current.json` de `tests/contract_fixtures/safeflight_mission_v1/exchange/completed/` (o `planned/`, `rejected/`) | Misión, vehículos, plan y verificación; marcas «SOLO LECTURA» y «NO LIVE»; nunca habilita comandos |
| **Observación y replay** 🟢 | Ver [REPLAY_OBSERVATION_VIEW.md](../REPLAY_OBSERVATION_VIEW.md) (observar `observation.json`) | Posiciones externas marcadas como externas; vistas caducadas; un archivo rechazado conserva la última vista válida |
| **Fotografías virtuales** 🟢 | Pestaña «Fotografías virtuales» → `docs/evaluation/virtual-camera-20261129/orthophoto/report.json` | Fotos por dron con su huella en el mapa, integridad SHA-256 y metadatos; «OFFLINE», no es vídeo en directo |

## 5. Otras

| Funcionalidad | Cómo enseñarla |
|---|---|
| **Idiomas** 🟢 | `SAFEFLIGHT_LANG=en uv run safeflight` (o `--fleet`): toda la interfaz en inglés |
| **Consola de vuelo SITL** 🟠 | `uv run --group console python scripts/sitl/console_flight.py`: menú, autorización SITL y teclado sin interfaz gráfica (en macOS, permiso de Accesibilidad para la terminal) |
| **Modo web** 🔵 | `docker compose up` y abrir el navegador; una segunda pestaña muestra «sesión ocupada». El navegador no reproduce el vídeo RTSP |
| **App empaquetada** 🟢 | `uv run python build.py` → `dist/desktop/<plataforma>/SafeFlight.app` o `SafeFlight.exe` |
| **Android** | App Kotlin aparte, solo monitorización: [development/android.md](../development/android.md) |

## Demo de unos 20 minutos

1. Autodiagnóstico y recorrido por la interfaz 🟢
2. Generador sintético y servidor RTSP: conectar, ver telemetría y vídeo, cortar el vídeo y el heartbeat, ver que se recupera 🔵
3. Intentar despegar sin autorización: bloqueado (el mensaje clave de seguridad) 🔵
4. Importar un `.plan` y un resultado SITL 🟢
5. Flota sintética: dos drones, selector, autorización por vehículo 🔵
6. Pestañas de Supervisor y fotografías 🟢
7. Cambiar a inglés 🟢

Solo las demos 🟠 hacen volar algo y requieren el laboratorio SITL; el resto se enseña sin hardware ni simulador.

## Pendiente de comprobar

- Si el generador sintético de la vista individual (`mavlink_test_sender.py`) supera la verificación de SITL; por eso la autorización de la vista individual figura como 🟠.
