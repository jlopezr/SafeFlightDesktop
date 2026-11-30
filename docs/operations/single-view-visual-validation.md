# Corrección visual individual: 28/11/2026

Base: fe42e3559c265689674c099cc4ae3e89a6e2de7c, conservada intacta.
Rama hija: fix/desktop-single-visuals. No se modifica la implementación multidrón,
la lógica de vuelo, los callbacks ni los mecanismos de seguridad.

| Defecto | Causa raíz | Corrección de presentación |
|---|---|---|
| Intercambio mapa/vídeo muestra Error displaying Button | ft.Button creado solo con icon; el renderer 0.82 exige content para ese componente | ft.IconButton con el mismo icono, dimensiones, estilo y callback; tooltip identificable |
| Apertura/cierre de controles muestra el mismo error | mismo uso de Button para un botón de solo icono | IconButton con el mismo _toggle_sidebar; conserva visibilidad y color según el estado existente |
| Apertura/cierre de telemetría muestra el mismo error | mismo uso de Button para un botón de solo icono | IconButton con el mismo _toggle_telemetry y su estado existente |

Los tres constructores están en SafeFlightApp._build_main_area. No se añaden
labels de vuelo ni cambios a sus handlers. Las evidencias previas siguen en la
entrega, con sus hashes. La barra lateral sigue oculta al abrir: el nuevo test
pulsa el botón real antes de buscar CONNECT, como el runner público existente.

## Regresión GUI sin MAVLink

En Windows con pywinauto 0.6.9, sesión desbloqueada y ninguna otra ventana de la
aplicación abierta, usar un directorio de resultados nuevo:

```powershell
& .\.venv\Scripts\python.exe tests\gui\desktop_single_visuals_windows.py --executable .\dist\desktop\windows-x64\SafeFlight\SafeFlight.exe --output .\build\gui-single-visuals
& .\.venv\Scripts\python.exe tests\gui\desktop_fleet_windows_smoke.py --executable .\dist\desktop\windows-x64\SafeFlight\SafeFlight.exe --output .\build\gui-fleet
```

El nuevo runner comprueba ausencia de errores de renderizado, controles de icono
identificables, CONNECT y monitorización, LAND/RTL y trayectoria tras desplazar
la barra, ocultar/restaurar controles, abrir/cerrar telemetría y alternar mapa/vídeo
en los dos sentidos. No pulsa CONNECT, autorización ni controles de vuelo.
Rechaza capturas que no correspondan a la ventana en primer plano. Flutter expone
los iconos como Group con tooltip y un Button hijo sin texto; se pulsa ese hijo,
no el texto emergente de la ayuda. Las capturas e informe quedan en la salida.

La suite integrada del build se ejecuta mediante `python -B build.py --target desktop`,
sin skip. Su metadata refleja suite y self-check; el resultado GUI se conserva
además en un informe independiente. No se repiten vuelos SITL: el único código de
aplicación modificado es la representación de esos tres controles monodrón.
