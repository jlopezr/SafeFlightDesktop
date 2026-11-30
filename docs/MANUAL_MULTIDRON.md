# Manual multidrón: laboratorio SITL

## Visualizar los tres vehículos sin iniciar simuladores

Usar primero el [replay histórico de dos terminales](REPLAY_OBSERVATION_VIEW.md)
si solo se quiere observar el vuelo del TFG. No requiere las instancias del
apartado siguiente: lee current.json y observation.json mediante adaptadores
separados. El selector de consulta no cambia el vehículo operativo. Los drones
pueden estar COMPLETED y el rover UNKNOWN; la relación de evidencias explica la
diferencia. Las fotografías sintéticas se mantienen en su propio panel, sin AGL
atribuida al vuelo. La recepción de archivos no concede permisos de vuelo.


## Alcance

La flota es SITL local. La procedencia, SYSID/COMPID, endpoint y UUID son obligatorios. Los comandos aquí descritos pueden mover simuladores; no ejecutar contra Cube, radio, USB/serie ni hardware físico. Esta consolidación no necesita repetir el vuelo histórico de 25 comprobaciones.

## Preparar dos instancias

Consultar primero [el procedimiento completo existente](operations/multidrone-windows.md). Requiere Docker Desktop, imagen local `tfg/safeflight-sitl-base:2026-11-26`, binario ArduCopter y parámetros previamente acreditados en `build/fleet-sitl`. No están incluidos en el bundle de código.

En PowerShell, desde el clon WSL de laboratorio que ya tiene esos artefactos:

```powershell
# Diagnóstico de solo lectura; no inicia vuelo:
wsl.exe -d Ubuntu --cd /ruta/al/clon .venv/bin/python scripts/sitl/fleet_sitl.py --help
# Inicia únicamente los dos SITL de laboratorio, sin escribir parámetros:
wsl.exe -d Ubuntu --cd /ruta/al/clon .venv/bin/python scripts/sitl/fleet_sitl.py start --reuse-config
```

No sustituir `/ruta/al/clon` por un checkout inexistente ni retirar `--reuse-config` para saltar una comprobación. Si falta la imagen/binario/configuración, preparar el laboratorio por separado. El launcher comprueba puertos/experimentos de vuelo incompatibles y registra `build/fleet-sitl/isolation.json`; no arrancar sobre trabajos activos.

| Vehículo lógico | SYSID | COMPID | TCP Windows publicado | Vídeo de demostración |
|---|---:|---:|---|---|
| drone_01 | 1 | 1 | 127.0.0.1:15760 | sim:drone_01 |
| drone_02 | 2 | 1 | 127.0.0.1:15761 | sim:drone_02 |

Son procesos/autopilotos y endpoints distintos, no dos clientes del mismo dron. UDP está probado mediante pares fijos y puertos locales independientes; esta demostración nativa documentada utiliza TCP. No reutilizar un puerto de control simultáneamente desde el validador y la GUI.

## Abrir, conectar y comprobar

```powershell
Set-Location C:\Users\joelm\Development\SafeFlightDesktop\candidate
$python = Join-Path $PWD '.venv\Scripts\python.exe'
& $python -B -m safeflight --fleet
```

1. Seleccionar Dron 1; verificar IP, puerto, SYSID y pulsar Conectar.
2. Esperar heartbeat, GPS, identidad y procedencia; no interpretar una tarjeta visible como conexión válida.
3. Seleccionar Dron 2 y repetir. Dron 1 debe conservar su UUID, telemetría y posición.
4. Comprobar dos marcadores y las tarjetas; cambiar la selección en ambos sentidos. Los vídeos `SIMULADO` no proceden de cámaras.
5. Si hay identidad duplicada, peer extraño, ausencia de parámetros o edad inválida, mantener MONITOR y conservar logs. No cambiar la identidad esperada para aceptar al emisor incorrecto.

## Demostración GUIDED supervisada

Solo con ambos SITL acreditados, entorno despejado simulado y configuración de retorno/lecho/techo revisada:

1. Introducir rutas diferentes `lat, lon, altura` o dibujarlas sobre puntos cercanos al HOME real observado; no copiar coordenadas arbitrarias de otra parcela. Asignar cada trayectoria con su selección activa y comprobar el identificador.
2. Revisar consigna de velocidad horizontal y techo relativo validado. La previsión de RTL puede elevarse por encima del TAKEOFF; no rebajar parámetros para ocultarlo.
3. Abrir Autorizar SITL para Dron 1, marcar las cinco confirmaciones y escribir SYSID 1. Dron 2 debe seguir MONITOR.
4. Pulsar GUIDED, ARM y TAKEOFF como acciones separadas. Esperar confirmación por telemetría antes de Ejecutar GUIDED.
5. Repetir para Dron 2 con SYSID 2; cambiar selección mientras navegan y comprobar progreso separado.
6. Detener trayectoria detiene el secuenciador; no acredita aterrizaje. LAND o RTL necesitan permiso válido. Ante revocación en vuelo, autorizar recuperación restringida; no se reactiva navegación automáticamente.
7. Esperar LAND/DISARM en Dron 1 y comprobar que desconectarlo no cambia el otro enlace. Finalizar Dron 2 mediante RTL/DISARM y cerrar normalmente.

Este procedimiento no carga una misión embarcada AUTO. El registro histórico observó 15 m durante RTL de Dron 2 por parámetros del autopiloto; esa altura no era su TAKEOFF de 4 m. No se modificaron failsafes.

## Pruebas y evidencia de aislamiento

Sin vuelo ni GUI:

```powershell
& $python -m pytest tests\fleet tests\desktop -q
```

Cubren filtros de destinatario, SYSID inesperado, peers múltiples, broadcast, reconexiones, captura del destinatario, UUID y separación de estados. Los logs por vehículo registran los comandos del guarda.

Con el laboratorio acreditado ya activo y ninguna otra ventana, el runner siguiente **envía órdenes de vuelo a esos SITL**:

```powershell
& $python -B tests\gui\desktop_fleet_windows_e2e.py
# Alternativa sin autorización ni vuelo; sí abre enlaces y asigna rutas:
& $python -B tests\gui\desktop_fleet_windows_e2e.py --prepare-only
```

No se ha ejecutado un nuevo vuelo durante esta consolidación. Evidencias localizadas: [22 comprobaciones desde fuente](evaluation/multidrone-windows-e2e/README.md), [24 desde fuente estabilizada y 25 desde EXE](evaluation/multidrone-stabilization/README.md). Cada campaña conserva versión, pasos, telemetría, UUID, capturas y límites. La ausencia de órdenes cruzadas se evalúa con esos registros y los tests; no es una garantía universal sobre cualquier router MAVLink.

Para detener solo recursos propios después de confirmar desarmado:

```powershell
wsl.exe -d Ubuntu --cd /ruta/al/clon .venv/bin/python scripts/sitl/fleet_sitl.py stop
```

Conservar evidencias. El cierre de la GUI con un vehículo armado/desconocido retiene enlaces y revoca permisos; matar procesos o apagar el equipo exige confiar en el failsafe independiente del autopiloto y queda fuera de esa retención.
