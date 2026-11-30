# Arquitectura de compilación y despliegue

## 1. Punto único de entrada

```bash
uv run python build.py                    # Desktop para el SO anfitrión
uv run python build.py --target android   # APK de depuración (Gradle)
uv run python build.py --target all       # todo lo compilable en este anfitrión
uv run python build.py --skip-tests       # empaqueta sin pruebas: resultado NO validado
uv run python build.py --clean            # borra intermedios (build/pyinstaller, dist/desktop, build/test-*);
                                   # conserva dist/artifacts (paquetes e informes como evidencia)
```

`all` no promete paquetes de otros sistemas operativos: PyInstaller no hace
compilación cruzada y cada plataforma se construye en su propio sistema (localmente o
en CI). Ver [ADR-0003](../adr/ADR-0003-desktop-packaging.md) y [ADR-0007](../adr/ADR-0007-build-strategy.md).

## 2. Flujo de compilación Desktop

```mermaid
flowchart LR
    A[Comprobar entorno<br/>Python 3.14, paquetes,<br/>cliente Flet del SO] --> B[pytest<br/>tests/desktop]
    B --> C[PyInstaller<br/>packaging/desktop/*.spec]
    C --> D[Smoke test<br/>ejecutable --self-check]
    D --> E[Archivo<br/>.zip / .tar.gz / .dmg]
    E --> F[Informe JSON<br/>pruebas, smoke, SHA-256,<br/>commit, validated]
```

| SO | Artefacto | Notas |
|---|---|---|
| Windows | `SafeFlightDesktop-<v>-windows-x64.zip` | Carpeta con `SafeFlightDesktop.exe`; consola de diagnóstico |
| macOS | `SafeFlightDesktop-<v>-macos-<arch>.zip` (+ `.dmg`) | `.app` sin firmar ni notarizar; arm64 y x64 por separado |
| Linux | `SafeFlightDesktop-<v>-linux-x64.tar.gz` | Requiere GTK3 y `libmpv` del sistema para el cliente Flet |

Un paquete solo se marca `validated: true` si pasaron las pruebas **y** el *smoke test*
del ejecutable empaquetado. El informe incluye `test_summary` (pruebas ejecutadas,
superadas, fallidas y omitidas) obtenido del JUnit XML de pytest o de Gradle.
El *smoke test* (`--self-check`) comprueba en el ejecutable: recursos, plantilla SDP,
decodificador H.264, OpenCV, Flet, dialectos MAVLink 1 y 2 y el ciclo de persistencia. La compilación correcta no sustituye a la validación
funcional ([validation-matrix](../evaluation/validation-matrix.md)).

## 3. Flujo de compilación Android

`build.py --target android` localiza un JDK ≥ 17 (`JAVA_HOME` o el JBR de Android
Studio) y el SDK (`ANDROID_HOME`, `local.properties` o ruta por defecto) y ejecuta
`gradlew testDebugUnitTest lintDebug assembleDebug`. El APK se copia a
`dist/artifacts/SafeFlight-Android-<v>-debug.apk`. No se configura firma de
producción en el repositorio.

## 4. Integración continua

```mermaid
flowchart TB
    P[push / PR / manual] --> F{rutas modificadas}
    F -->|Desktop o shared/| D[desktop.yml<br/>matriz: windows-x64, linux-x64,<br/>macos-arm64, macos-x64]
    F -->|android/ o shared/| A[android.yml<br/>ubuntu: test + lint + APK]
    T[etiqueta v*] --> R[release.yml]
    R --> D & A
    D & A --> REL[Release en BORRADOR<br/>con artefactos e informes]
```

* Mismos comandos en local y en CI (`uv sync --locked` y `uv run python build.py`); Python 3.14 y las versiones exactas salen de `.python-version` y `uv.lock`.
* Filtros de rutas: un cambio solo en `android/` no recompila Desktop y viceversa;
  `shared/` dispara ambos.
* En Linux, el servidor RTSP de pruebas se arranca con Docker para ejecutar también
  la prueba RTSP del receptor de Desktop.
* No hay secretos ni certificados en el repositorio. Firma de código y notarización
  de macOS quedan como trabajo futuro (requieren cuenta de Apple Developer).

### 4.1 Runners y versiones (revisado el 2026-11-19)

| Job | Runner | Toolchain | Artefacto |
|---|---|---|---|
| Desktop Windows | `windows-2025` | uv, Python 3.14 | `SafeFlightDesktop-<v>-windows-x64.zip` |
| Desktop Linux | `ubuntu-24.04` | uv, Python 3.14, `libgl1 libgles2 libegl1 libglib2.0-0t64 libgtk-3-0t64 libmpv2 libsecret-1-0 libgstreamer1.0-0 libgstreamer-plugins-base1.0-0` | `…-linux-x64.tar.gz` |
| Desktop macOS Apple Silicon | `macos-15` (arm64) | uv, Python 3.14 | `…-macos-arm64.zip` + `.dmg` |
| Desktop macOS Intel | `macos-15-intel` (x64) | uv, Python 3.14 | `…-macos-x64.zip` + `.dmg` |
| Android | `ubuntu-24.04` | Temurin JDK 17, SDK 36, build-tools 35.0.0 | `SafeFlight-Android-<v>-debug.apk` |

Acciones en sus versiones mayores vigentes (todas con runtime Node 24): `checkout@v7`,
`astral-sh/setup-uv@v10.4.0` (no publica etiqueta `v10`), `upload-artifact@v7`, `download-artifact@v8`, `setup-java@v6`,
`android-actions/setup-android@v4`, `gradle/actions/setup-gradle@v6`,
`softprops/action-gh-release@v3`.

Comprobaciones realizadas **sin** ejecutar GitHub Actions:

| Comprobación | Método | Resultado |
|---|---|---|
| Dependencias instalables por plataforma | `uv.lock` exportado y `uv pip compile --only-binary :all:` con Python 3.14 para Windows x64, Linux x64 (manylinux 2.28) y macOS arm64/x64 | Todas resuelven con *wheels* (pymavlink 2.4.50: la 2.4.49 solo tenía código fuente); el grupo `camera` pide macOS ≥ 14 |
| Requisito de macOS | Etiquetas de los *wheels* | macOS ≥ 14 (`numpy` arm64, vía matplotlib; el cliente Flet 1.1 pide 12); `LSMinimumSystemVersion` = 14.0 |
| Cliente Flet por plataforma | Desde Flet 1.0 el *wheel* `flet-desktop` no lo incluye: `build.py` descarga el del *release* oficial (`build/flet-client/<versión>/`) y el paquete lo lleva en `flet_desktop/app/` | Publicado para Windows, macOS y Linux x64/arm64 |
| Compilación Linux | `python build.py` en un contenedor `ubuntu:24.04` | Ver [test-log.md](../evaluation/test-log.md) T-17 |
| Sintaxis de *workflows* | Análisis YAML | Correcta |

Solo verificable tras el primer *push* autorizado: ejecución real en los runners, caché de
uv/Gradle, `hdiutil`/`ditto` en macOS, subida de artefactos y el borrador de *release*.

### 4.2 Workflow heredado de Docker Hub

En el clon local existe `.github/workflows/main.yml`, que nunca ha estado en el historial
de Git (estaba cubierto por la regla `.github/` del `.gitignore` original). Con cada *push*
a `main` cuyo mensaje empezase por «v», construiría la imagen del `Dockerfile` y la
publicaría en Docker Hub usando los secretos `DOCKER_HUB_*`, con el mensaje de commit
como etiqueta. Usa acciones obsoletas (`checkout@v2`, `docker/*@v1–v2`). Incluirlo
provocaría publicaciones no previstas (o fallos si los secretos no existen). **Decisión:**
se conserva en disco sin modificar y se excluye explícitamente en `.gitignore`; SafeFlight
no lo necesita para compilar ni distribuir.

## 5. Versionado

La versión del producto está solo en `pyproject.toml` (`[project] version`), común a
escritorio y Android: `build.py` la usa para nombrar los artefactos y la inyecta en el
`Info.plist` de macOS, y Gradle la lee para `versionName`/`versionCode`. Para subirla:
`uv version --bump patch` (o `minor`/`major`), o `uv version 0.4.0`.

## 6. Ciclo de desarrollo

1. Editar código en VS Code.
2. `uv run python build.py` (o `--target android`).
3. Revisar el resumen: ruta del artefacto, pruebas, *smoke test* y `validated`.
4. Si falla, el mensaje `BUILD FAILED` y el campo `error` del informe indican el paso.
