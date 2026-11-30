# ADR-0010: Código de escritorio en `src/safeflight`, organizado por área

**Estado:** aceptado (2026-11-30). Sustituye la parte "sin mover" de ADR-0001 para el código Python.

## Contexto

El código de escritorio estaba en `App_flet.py` y en `models/` (31 módulos de áreas muy distintas: enlace
MAVLink, seguridad de órdenes, misiones, flota, Supervisor, cámara, vídeo, configuración) y `ui/`, con nombres
de fichero en PascalCase. Los scripts compartían una carpeta plana. Los tests y scripts añadían la raíz a
`sys.path` para importar.

## Decisión

* Paquete instalable `src/safeflight` (uv, `package = true`), con el comando `safeflight` y `python -m safeflight`.
  `src/` deja sitio para otras aplicaciones Python.
* Módulos agrupados por área (`link`, `safety`, `mission`, `fleet`, `video`, `supervisor`, `camera`, `config`, `ui`)
  y nombres de fichero en snake_case; las clases conservan su nombre.
* `scripts/` por área (`sitl`, `mavlink`, `camera`, `mission`, `evidence`); cada herramienta con dependencias propias
  las declara en un grupo de uv.
* PyInstaller arranca desde `packaging/desktop/launch.py`; Docker ejecuta `safeflight`.

## Consecuencias

* Imports absolutos `safeflight.<área>.<módulo>`; ya no hace falta tocar `sys.path` para importar la app.
* Las rutas antiguas solo aparecen en los registros históricos (`docs/evaluation/`, integración y consolidación).
* Pendiente: partir `app.py` (vista individual) en `ui/single/`.
