# Arquitectura de SafeFlight Desktop

## 1. Resumen

| Aspecto | Decisión |
|---|---|
| Lenguaje | Python 3.14, con uv (`pyproject.toml` + `uv.lock`) |
| Interfaz | Flet 1.1 (Flutter) con `flet-map`, `flet-charts` y `flet-video` |
| Punto de entrada | `src/safeflight/app.py` → `ft.run(main)`; `--self-check` para verificación sin interfaz |
| MAVLink | DroneKit 2.9.2 sobre pymavlink 2.4.49 |
| Vídeo | RTSP (H.264/H.265) con el reproductor nativo `flet-video` (libmpv en el cliente Flet) |
| Configuración | Perfiles JSON en el directorio de usuario del SO |
| Empaquetado | PyInstaller 6.22, modo *one-folder* (`.app` en macOS) |
| Consola | `scripts/sitl/console_flight.py`, solo SITL (no empaquetada) |

## 2. Componentes

```mermaid
flowchart TB
    subgraph UI["Capa de presentación (Flet)"]
        APP[SafeFlightApp<br/>src/safeflight/app.py]
        PANEL[ConnectionProfilesPanel<br/>ui/]
    end
    subgraph Core["Lógica y servicios"]
        PROF[ProfileStore<br/>src/safeflight/config/connection_profiles.py]
        PATHS[AppPaths<br/>src/safeflight/config/app_paths.py]
        LOG[AppLogging<br/>src/safeflight/config/app_logging.py]
        DM[DroneManager<br/>src/safeflight/link/drone_manager.py]
        CONN[DroneConnection]
        HB[HeartbeatMonitor]
        CTRL[Keyboard / Trajectory<br/>controllers]
        VID[Vídeo en directo<br/>src/safeflight/ui/live_video.py]
    end
    subgraph Ext["Bibliotecas"]
        DK[DroneKit / pymavlink]
        AV[flet-video / libmpv]
    end

    APP --> PANEL --> PROF
    APP --> PROF
    PROF --> PATHS
    LOG --> PATHS
    APP -->|cadena de conexión del perfil| DM
    DM --> CONN --> DK
    DM --> HB
    DM --> CTRL --> DK
    APP -->|fuente del perfil| VID --> AV
```

| Componente | Responsabilidad | Hilo |
|---|---|---|
| `SafeFlightApp` | Construcción de la UI, bucles de refresco (`asyncio` de Flet) | principal / tareas Flet |
| `ProfileStore` | Cargar, validar, migrar y guardar perfiles de forma atómica | principal |
| `ConnectionProfilesPanel` | Editor modal de perfiles | principal |
| `DroneManager` | Conexión DroneKit, despegue, selección de controlador | `connection-worker`, `takeoff-sequence` |
| `HeartbeatMonitor` | Ordena `LAND` tras 15 s sin heartbeat (comportamiento previo) | propio |
| `LiveVideo` | Reproductor nativo por sesión; vigila la posición, reconecta y da el estado (`VideoStatus`) | tarea Flet |
| `AppLogging` | Duplica stdout/stderr a un log por sesión | — |

## 3. Flujo de datos

1. Al arrancar, `ProfileStore.load()` lee `connection_profiles.json`; si no existe,
   crea los perfiles de fábrica migrando `video_settings.json` y las variables
   `SIM_CONN_STR`/`REAL_CONN_STR` del `.env` (comportamiento anterior conservado).
2. La fuente de vídeo del perfil activo se publica con `_set_global_video_source()`.
   El receptor detecta el cambio de «generación» y reabre la fuente sin reiniciar
   la aplicación.
3. **CONNECT** usa `profile.mavlink_connection_string()` (p. ej. `udpin:0.0.0.0:14560`)
   y los tiempos de espera del perfil. Mientras hay sesión MAVLink, el selector de
   perfil queda bloqueado: cambiar de endpoint exige reiniciar la aplicación.
4. El bucle de UI muestra modo, armado, posición, altitud y, nuevo, la **edad del
   último heartbeat** con el umbral `telemetry_stale_s`.

## 4. Configuración y persistencia

| Sistema | Configuración | Logs |
|---|---|---|
| Windows | `%APPDATA%\SafeFlightDesktop\` (misma ruta que v0.2) | `%LOCALAPPDATA%\SafeFlightDesktop\logs\` |
| macOS | `~/Library/Application Support/SafeFlightDesktop/` | `~/Library/Logs/SafeFlightDesktop/` |
| Linux | `$XDG_CONFIG_HOME/SafeFlightDesktop/` (`~/.config`) | `$XDG_STATE_HOME/SafeFlightDesktop/logs/` |

* Escritura atómica (`.tmp` + `fsync` + `os.replace`).
* Fichero corrupto o de versión futura: se conserva como `*.corrupt-<fecha>` y se
  restauran los valores de fábrica; la aplicación arranca igualmente.
* Perfiles inválidos se ignoran con aviso; los de fábrica eliminados del fichero se restauran.
* Las contraseñas de URL RTSP se ocultan en logs e interfaz (`redact_url`).
* `SAFEFLIGHT_CONFIG_DIR` y `SAFEFLIGHT_LOG_DIR` permiten aislar pruebas.

## 5. Vídeo

| Modo | Fuente | Implementación |
|---|---|---|
| `rtsp` | Servidor RTSP: cámaras SIYI, conversor HDMI de a bordo o MediaMTX en la Raspberry | `flet-video` (libmpv, baja latencia) con `rtsp_transport` tcp/udp del perfil |
| `none` | — | receptor inactivo |

Todas las fuentes son RTSP. El antiguo modo `rtp_udp` (RTP con un SDP local) se
eliminó: los perfiles guardados con ese modo se migran a RTSP al cargarlos y se avisa
al usuario. La Raspberry publica su cámara con MediaMTX
([docs/operations/raspberry-rtsp](../operations/raspberry-rtsp/README.md)).

Los fotogramas no pasan por Python: libmpv decodifica (por hardware cuando la plataforma
lo permite) y Flutter pinta. Python solo vigila el reproductor:

* **Estado** (`src/safeflight/video/video_status.py`): *En directo* mientras la posición de reproducción
  avanza; *Sin señal* si deja de avanzar más de `video_stale_s` o el flujo termina;
  *Error de recepción* con el motivo que da libmpv (conexión rechazada, ruta, credenciales).
  No hay FPS, resolución ni origen declarado: el reproductor nativo no los expone.
* **Un reproductor por hueco durante toda la vida de la app**: destruir un `Video` deja el
  motor de vídeo del cliente Flutter en mal estado (los reproductores siguientes se cuelgan
  o el cliente cierra la sesión). Cambiar de fuente actualiza la URL del mismo reproductor;
  «sin vídeo» lo pausa y lo tapa. El transporte TCP/UDP se fija al crearlo: un cambio se
  aplica al reiniciar la app.
* **Reconexión**: libmpv no se reconecta solo; tras un error o fin de flujo se recarga el
  mismo reproductor (`stop` + `play`) cada `video_reconnect_interval_s`, y también si la
  imagen se congela o no llega a arrancar en 8 s. Las llamadas al reproductor tienen un
  tiempo máximo de 1,5 s para que uno que no responda no bloquee la interfaz.
* **AR**: HOME y waypoints se dibujan en un `Canvas` de Flet superpuesto al vídeo,
  proyectados sobre un fotograma virtual 1280×720 ajustado como el vídeo (`COVER`, 16:9).
* **Intercambio mapa/vídeo**: el contenedor del vídeo nunca cambia de padre ni de orden
  (mover un `Video` cierra la sesión del cliente Flutter y reordenarlo reinicia el
  reproductor); solo cambia de tamaño y el mapa se mueve entre un hueco inferior y la
  miniatura superior.
* **Web**: el navegador no reproduce RTSP; el modo web muestra un aviso (pendiente de un
  MediaMTX en tierra que convierta a WebRTC).

## 6. Compatibilidad entre plataformas

| Aspecto | Hallazgo | Tratamiento |
|---|---|---|
| Directorio de configuración | Usaba `%APPDATA%` y, fuera de Windows, `~/SafeFlightDesktop` | `AppPaths` por SO; la ruta antigua se lee para migrar |
| Especificación PyInstaller | Ruta absoluta de Windows en `version=` | Nueva especificación `packaging/desktop/SafeFlightDesktop.spec` |
| Dependencia `av` | Usada pero ausente de `requirements.txt` | Añadida y fijada |
| Consola | Windows mostraba consola de diagnóstico | Se mantiene en Windows; en macOS `.app` sin consola, con log a fichero |
| Cliente Flet | `flet_desktop` contiene el cliente nativo por SO | Incluido con `collect_all("flet_desktop")` |
| `cwd/build/<so>` | Flet busca allí un cliente propio antes que el empaquetado | Salidas de `build.py` en `build/pyinstaller/` y `dist/` |
| Red local en macOS 15 | Requiere declarar el acceso a la red local | `NSLocalNetworkUsageDescription` en `Info.plist` |
| `keyboard` | Requiere privilegios en macOS/Linux | No lo importa `src/safeflight/app.py`; solo los scripts CLI heredados |
| Arquitecturas | Wheels nativos (numpy, av, Pillow) por arquitectura | Paquetes macOS separados arm64 y x64; sin *universal2* |

## 7. Gestión de errores y diagnóstico

* `--self-check`: comprueba recursos, decodificador H.264, OpenCV, Flet y el ciclo de
  persistencia; devuelve JSON y código de salida. `build.py` y CI lo ejecutan sobre el
  **ejecutable empaquetado**.
* Panel lateral: estado MAVLink con edad de heartbeat, fuente de vídeo y ruta del log.
* El cierre de la interfaz detiene el `HeartbeatMonitor` (`health.stop()`). Antes se
  invocaba `_stop_event()` como función, lo que lanzaba una excepción y dejaba el
  monitor activo; el comentario existente ya indicaba que cerrar la interfaz no debe
  enviar comandos.

## 8. Limitaciones conocidas

* La interfaz se ha validado de extremo a extremo solo en Windows (ejecutable empaquetado,
  [ADR-0009](../adr/ADR-0009-gui-validation-method.md)); en Linux se ha verificado la
  compilación y el arranque gráfico, no la interacción; macOS está pendiente.
* `TAKEOFF`/`LAND` de Desktop son funciones previas no probadas (ni SITL ni vuelo físico).
* Cambiar el endpoint MAVLink de una sesión abierta requiere reiniciar la aplicación
  (DroneKit no permite reconectar el mismo `Vehicle` de forma fiable); la fuente de vídeo
  sí cambia en caliente.
* Los botones de solo icono tienen una etiqueta de accesibilidad incorrecta (defecto
  preexistente de `ft.Button` sin `content` en Flet 0.82); se dibujan y funcionan.
* Linux requiere bibliotecas del sistema para el cliente Flet: `libgtk-3-0`, `libmpv2`,
  `libsecret-1-0`, `libgstreamer1.0-0`, `libgstreamer-plugins-base1.0-0`, `libgles2`, `libegl1`.
* macOS mínimo 14.0 por las dependencias nativas.
