# Contratos compartidos

SafeFlight Desktop (Python) y SafeFlight Android (Kotlin) no comparten código:
comparten **contratos** verificables por pruebas en ambos lenguajes.

| Ruta | Contenido | Consumidores |
|---|---|---|
| `schemas/connection-profiles.schema.json` | Esquema JSON de los perfiles de conexión | `src/safeflight/config/connection_profiles.py`, `config/ConnectionProfile.kt` |
| `examples/connection-profiles.example.json` | Perfiles de fábrica generados por Desktop | `ProfilesTest.sharedExampleIsReadable` (Android) |
| `protocols/mavlink-telemetry-contract.md` | Interpretación del subconjunto MAVLink | ambos clientes |
| `protocols/mavlink-test-vectors.json` | Tramas reales (pymavlink) y valores esperados | `test_mavlink_vectors.py`, `SharedVectorsTest.kt` |
| `schemas/sitl-result.schema.json`, `protocols/sitl-result-contract.md` | Resultado de una ejecución SITL de un `.plan` y su recibo HMAC | ejecutor SITL (Agentic_Drone_Mission_Control) → `src/safeflight/mission/sitl_result.py`, `src/safeflight/safety/sitl_trust.py` |
| `examples/sitl-receipt.test-vector.json` | Vector público del recibo HMAC (clave de prueba rechazada como clave real) | `test_sitl_trust.py`, ejecutor SITL |

Regenerar los vectores tras modificar el contrato:

```bash
python scripts/mavlink/generate_mavlink_vectors.py
```

Un cambio en `shared/` dispara en CI tanto el *workflow* de Desktop como el de Android.
