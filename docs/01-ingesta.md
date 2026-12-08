# 1. Ingesta — Google Health API → GCS

La ingesta diaria lleva los datos del Pixel Watch desde **Google Health API v4** hasta el data lake en `gs://raw_fit_healt`. No transforma nada en BigQuery: solo escribe NDJSON en el layout bronze, que Dataform consume después.

- **Código:** [`cloud_functions/g-heal-ingestion/`](../cloud_functions/g-heal-ingestion/)
- **Referencia técnica completa** (mapeos campo a campo, idempotencia, IAM): [README de la ingesta](../cloud_functions/g-heal-ingestion/README.md)
- **Operación:** [RUNBOOK §1–4](../RUNBOOK.md)

## Componentes

```mermaid
flowchart LR
    S[Cloud Scheduler<br/>health-api-daily<br/>06:00 CDMX] -->|POST params.json<br/>OIDC| F[Cloud Function Gen2<br/>health-api-ingest]
    SM[(Secret Manager<br/>health-api-oauth)] -->|refresh token| F
    F -->|OAuth| API[Google Health API v4]
    F -->|NDJSON por mes<br/>if_generation_match| GCS[(gs://raw_fit_healt)]
```

| Recurso | Detalle |
|---|---|
| Cloud Function | `health-api-ingest`: Gen2, Python 3.12, privada, entry point `ingest_health`, 1 GiB, 1 instancia, 540 s |
| SA de runtime | `health-api-ingest@`: lee el secreto y lee/escribe objetos en el bucket |
| Scheduler | `health-api-daily`: `0 6 * * *` `America/Mexico_City`, body = `params.json`, 3 reintentos |
| Secreto | `health-api-oauth`: JSON con `client_id`, `client_secret` y `refresh_token` |
| Bucket | `raw_fit_healt` |

## Flujo de una ejecución

1. **Validación del body** (`normalize_request`). Calcula el rango `[end - lookback_days, end)`, donde `end` es mañana según `X-CloudScheduler-ScheduleTime`. Así un reintento del Scheduler consulta el mismo rango. Si el body es inválido, responde `400`.
2. **Credenciales.** Lee el secreto y renueva el access token OAuth. Si el refresh token expiró, la función responde `503` (ver [RUNBOOK §3](../RUNBOOK.md#3-token-oauth-de-google-health)).
3. **Consulta por dataset** (`fetch_all`). Pagina la API hasta completar el resultado y reintenta ante 429, 5xx y errores de transporte.
   - El ejercicio se consulta desde un día antes, para las sesiones que cruzan la medianoche.
   - La FC solo se pide en ventanas alrededor de cada ejercicio, más 10 min de recuperación.
   - `activity-level` se recorta a cada sesión para calcular los minutos por nivel.
   - GPS descarga el TCX de cada sesión con `hasGps = true`.
4. **Conversión** al esquema bronze histórico: los mismos nombres, tipos y formatos que el export de Takeout. Validado contra `fixtures/bronze_contract.json`.
5. **Escritura** por partición mensual (ver más abajo).
6. **Respuesta.** JSON con `counts`, `unsupported`, `skipped_incompatible_ids`, `gps_location_exports`, `exercise_activity_level_coverage` y `dry_run`.

## Contrato (`params.json`)

```json
{
  "gcp": { "project_id": "...", "secret_id": "health-api-oauth", "bucket_name": "raw_fit_healt" },
  "request": {
    "lookback_days": 16,
    "timezone": "America/Mexico_City",
    "datasets": ["daily_hrv", "daily_resting_heart_rate", "daily_respiratory_rate", "daily_spo2",
                 "daily_heart_rate_zones", "exercise", "exercise_details", "heart_rate_exercise",
                 "sleep", "gps_location"],
    "dry_run": false
  }
}
```

- `start_date` y `end_date` (ISO, fin exclusivo) reemplazan a `lookback_days` cuando se quiere un rango fijo, por ejemplo en un backfill.
- `dry_run: true` consulta, convierte y valida las particiones **sin escribir**.
- La ventana de 16 días permite recuperar caídas de hasta ~2 semanas sin intervención manual.

## Datasets

| Dataset | Endpoint API | Notas |
|---|---|---|
| `daily_hrv` | `dailyHeartRateVariability` | RMSSD, FC no-REM, entropía |
| `daily_resting_heart_rate` | `dailyRestingHeartRate` | |
| `daily_respiratory_rate` | `dailyRespiratoryRate` | |
| `daily_spo2` | `dailyOxygenSaturation` | |
| `daily_heart_rate_zones` | `dailyHeartRateZones` | Umbrales de zona del día |
| `exercise` | `exercise` + `activity-level` | Resumen por sesión en el formato del export (UTC, km, km/h) |
| `exercise_details` | `exercise` | Detalle por sesión en unidades de la API |
| `heart_rate_exercise` | `heartRate` | Solo durante el ejercicio y 10 min de recuperación |
| `gps_location` | `exportExerciseTcx` | Una posición por punto TCX; `data_source = 'Google Health TCX:<id>'` |
| `sleep` | `sleep` | Etapas `CLASSIC` y `STAGES` |

**No soportados por API:** `cardio_acwr`, `cardio_load`, `daily_readiness`, `live_pace` y `sleep_score`. La función los devuelve en `unsupported`. Sus datos vienen solo del export histórico (ver [02-bronze](02-bronze.md)), así que en silver y gold quedan sin datos nuevos desde la última carga histórica.

## Escritura e idempotencia

- **Una partición mensual = un archivo canónico:** `<dataset>/year=YYYY/month=MM/<dataset>_YYYY-MM.ndjson`.
- Antes de escribir, la función lee el archivo existente, deduplica por llave estable (día, ID de sesión o `(timestamp, data_source)` para GPS) y fusiona. Un `null` nuevo no borra un dato previo.
- La escritura usa `if_generation_match`. Si hay conflicto (412), la función recarga y vuelve a fusionar sin llamar a la API de nuevo.
- Si encuentra un objeto no canónico en la partición, falla antes de escribir.
- Las sesiones con ID no numérico (UUID) no caben en `logId INT64`. Se guardan aparte, bajo `_api/<dataset>/`.

## Errores y observabilidad

| Respuesta | Significado |
|---|---|
| `200` | Éxito. El body trae los conteos |
| `400` | Body inválido |
| `405` / `415` | Método distinto de POST, o falta `Content-Type: application/json` |
| `503` | Fallo operativo: API, token o GCS. El Scheduler reintenta |

Por privacidad, la función **no registra** el detalle de los errores; en Cloud Logging solo aparece la petición con su código. Para ver el mensaje se hace un `dry_run` manual ([RUNBOOK §1](../RUNBOOK.md#1-verificar-la-carga-diaria)).

## OAuth

- Scopes de solo lectura: `activity_and_fitness`, `health_metrics_and_measurements`, `sleep` y `location`.
- El consentimiento se da localmente con [`ingestion/authorize_gps.py`](../ingestion/authorize_gps.py), que guarda una nueva versión del secreto. La función siempre lee `latest`.
- ⚠️ Mientras la app OAuth esté en modo *Testing*, el refresh token expira a los 7 días ([RUNBOOK §3.3](../RUNBOOK.md#33-evitar-la-expiración-semanal)).

## Tests

```bash
cd cloud_functions/g-heal-ingestion
uv run --python 3.12 --with-requirements requirements.txt --with pytest python -m pytest -q tests
```

Los tests usan dobles de Secret Manager, GCS y la API, y validan las filas contra el contrato bronze real.
