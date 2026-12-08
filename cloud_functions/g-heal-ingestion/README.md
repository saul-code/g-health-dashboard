# Google Health API bronze ingestion

HTTP Cloud Function Gen2 que recibe el contrato `params.json`, consulta Google Health API v4 y actualiza NDJSON en `gs://raw_fit_healt` usando las particiones mensuales que ya consume BigQuery. No transforma Dataform ni actualiza silver/gold. El fixture `fixtures/bronze_contract.json` copia el metadata/schema real consultado para evitar desalinear los nombres y tipos.

## Solicitud

Enviar `POST` con `Content-Type: application/json`; body completo igual a `params.json`. En `request` se aceptan `start_date` y `end_date` ISO (fin exclusivo), `lookback_days` de 1 a 90 (default 7), `timezone` (default `America/Mexico_City`), `datasets` y `dry_run`. Si no se indican fechas se selecciona hasta mañana exclusiva, calculada a partir de `X-CloudScheduler-ScheduleTime` cuando está presente y del reloj UTC en ejecución local; `start_date=end_date-lookback_days`. Así los retries de Scheduler mantienen el mismo rango. `prefix` debe permanecer vacío porque BigQuery consume todos los blobs bajo cada dataset.

Los datasets soportados son `daily_hrv`, `daily_resting_heart_rate`, `daily_respiratory_rate`, `daily_spo2`, `daily_heart_rate_zones`, `exercise`, `exercise_details`, `heart_rate_exercise`, `gps_location` y `sleep`. Se pueden incluir `cardio_acwr`, `cardio_load`, `daily_readiness`, `live_pace` y `sleep_score`; se devuelven en `unsupported` sin modificar GCS. No hay un mapeo implementado y verificable para esos datasets; no se inventan campos que la API no devuelve.

```sh
curl -X POST "$FUNCTION_URL" -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${ID_TOKEN}" \
  --data-binary @cloud_functions/g-heal-ingestion/params.json
```

Para simular la consulta, conversión y revisión de particiones sin escribir:

```sh
jq '.request.dry_run = true' cloud_functions/g-heal-ingestion/params.json > /tmp/health-dry-run.json
curl -X POST "$FUNCTION_URL" -H 'Content-Type: application/json' -H "Authorization: Bearer ${ID_TOKEN}" --data-binary @/tmp/health-dry-run.json
```

## Conversión y límites

| Destino | API / filtro probado | Conversión y brechas |
|---|---|---|
| `daily_hrv` | `dailyHeartRateVariability`, `daily_heart_rate_variability.date` | `date` civil a `timestamp`; mapea RMSSD, no-REM HR, entropía y RMSSD profundo. |
| `daily_resting_heart_rate` | `dailyRestingHeartRate`, `daily_resting_heart_rate.date` | `beatsPerMinute`. |
| `daily_respiratory_rate` | `dailyRespiratoryRate`, `daily_respiratory_rate.date` | `breathsPerMinute`. |
| `daily_spo2` | `dailyOxygenSaturation`, `daily_oxygen_saturation.date` | porcentajes disponibles; valores no enviados quedan nulos. |
| `daily_heart_rate_zones` | `dailyHeartRateZones`, `daily_heart_rate_zones.date` | zonas API a `zone_type/min_bpm/max_bpm`. |
| `exercise_details` | `exercise`, `exercise.interval.civil_start_time` | ID textual de `name`; métricas de la API ya expresadas en mm y mm/s se conservan en esos campos del esquema. Datos ausentes nulos. |
| `exercise` | mismo endpoint | Solo IDs numéricos exactos entran a `logId INT64`; fechas en UTC con formato histórico `%m/%d/%y %H:%M:%S` sin sufijo, duraciones en milisegundos, distancia km y velocidad km/h; `elevationGain` pasa de mm de API a metros. Pool API en mm se convierte a metros en `raw_exercise`; en `exercise_details` se conserva en mm. Zonas `light/moderate/vigorous/peak` se mapean a `OUT_OF_ZONE/FAT_BURN/CARDIO/PEAK` con multiplicadores `0/1/2/2`. Offset de detalle se serializa como `±HH:MM`; `logType` solo se deriva de `ACTIVELY_MEASURED` (`tracker`) o `PASSIVELY_MEASURED` (`auto_detected`). Campos sin equivalencia exacta quedan null. UUID/IDs no numéricos se guardan en `_api/exercise/...` y aparecen en `skipped_incompatible_ids`. |
| `heart_rate_exercise` | `heartRate`, `heart_rate.sample_time.physical_time` | muestras asociadas solo dentro del ejercicio y diez minutos de recuperación. Solapes: inicio más reciente y luego ID ordenado. |
| `gps_location` | `exercise` + `:exportExerciseTcx?alt=media` por ID | Descarga TCX para sesiones con `exerciseMetadata.hasGps = true`. Convierte posiciones a `timestamp`, `latitude`, `longitude`, `altitude` (metros) y `data_source`. Conserva precisión temporal UTC y particiona por mes UTC de cada punto. |
| `sleep` | `sleep`, `sleep.interval.end_time` | Solo ID numérico entra a `logId INT64`; el original incompatible se guarda bajo `_api/sleep/...`. `dateOfSleep` es fecha civil de fin; partición usa el mes local de `startTime`, igual que el histórico confirmado. Stages AWAKE se traduce a `wake` para `STAGES` y a `awake` para `CLASSIC`; los agregados contienen solo los tipos devueltos por la API. |

Cuando se solicita `exercise`, la ingesta consulta también `activity-level` con el filtro `activity_level.interval.start_time`. Recorta sus intervalos a cada ejercicio y agrega los segundos por nivel: `SEDENTARY` → `sedentary`, `LIGHTLY_ACTIVE` → `lightly`, `MODERATELY_ACTIVE` → `fairly`, `VERY_ACTIVE` → `very`. Guarda el resultado en el array legado `activityLevel`, que Dataform convierte en `minutes_sedentary`, `minutes_lightly`, `minutes_fairly` y `minutes_very`. Este endpoint es una dependencia interna de `exercise`, no un dataset bronze nuevo. Los niveles de actividad son distintos de las zonas de frecuencia cardiaca.

Las consultas de niveles usan ventanas fusionadas con un día previo para incluir observaciones que empiezan antes del ejercicio; se pagina hasta completar. Se exige cobertura continua del intervalo completo de la sesión: si faltan observaciones, el nivel es desconocido o hay niveles contradictorios solapados sin una cobertura válida única, se conserva `activityLevel: []`. Así las columnas quedan NULL, en lugar de convertir faltantes en ceros. Las observaciones repetidas del mismo nivel no se duplican. Sólo con cobertura completa se emiten los cuatro niveles (incluidos los ceros observados), redondeando a minutos enteros después de sumar los segundos de cada nivel; la suma redondeada puede diferir ligeramente de la duración de la sesión. La respuesta incluye `exercise_activity_level_coverage.complete` y `missing_or_conflicting`. Las solicitudes de sólo `exercise_details` o `heart_rate_exercise` no añaden esta consulta.

La ruta `activity-level` y los filtros se verificaron con datos reales de octubre de 2026. Referencias: [contrato ActivityLevel](https://developers.google.com/health/reference/rest/v4/users.dataTypes.dataPoints#ActivityLevel) y [filtros de intervalos](https://developers.google.com/health/filters). Para recuperar filas ya cargadas, después de desplegar esta versión se debe volver a solicitar el rango histórico con `datasets: ["exercise"]` (primero `dry_run: true`, luego `false`) y ejecutar las transformaciones Dataform dependientes. La fusión por ID completa arrays vacíos y conserva el histórico cuando una nueva consulta no trae niveles; no hace falta cambiar el esquema de BigQuery.

Los campos INTEGER requieren valores exactos si el origen es int64; métricas numéricas destinadas a INTEGER se redondean al entero más próximo. Booleanos, no finitos y valores fuera de int64 fallan. Los timestamps diarios usan fecha civil en medianoche UTC (`timestamp[:10]` mantiene la llave diaria). Ejercicios se particionan por inicio UTC y muestras por timestamp UTC. Sleeps conservan fecha/hora local en las columnas históricas sin offset y con milisegundos; su partición mensual usa el mes local de inicio, como los objetos históricos confirmados. Este formato pierde el offset porque el esquema legado no tiene columna para él.

La API devuelve hasta 10 000 registros por página para datos diarios/FC y 25 para ejercicio/sueño. Se pagina hasta completar el resultado; hay reintentos acotados para HTTP 429/5xx y transporte. La frecuencia cardiaca se consulta por ventanas fusionadas alrededor de ejercicios, limitada a la solicitud y diez minutos de recuperación; así evita descargar todas las muestras semanales. Se consulta ejercicio desde un día antes del inicio para asociar recuperación/FC; el filtro de ejercicio probado es `civil_start_time`, mientras que sus timestamps resultantes mantienen UTC. Las filas de FC fuera de ejercicio más recuperación quedan fuera.

## Rutas GPS por TCX

`gps_location` consulta ejercicios como dependencia incluso si no se solicita `exercise`; no hace una llamada a un endpoint de puntos llamado `gps-location`. Incluye un día previo para encontrar sesiones que crucen la medianoche, descarga cada ruta una sola vez por ID y recorta los puntos al rango de la solicitud y de la sesión (incluyendo su punto final). Omite sesiones sin `hasGps = true` y puntos TCX sin posición. No interpola coordenadas ni sustituye posiciones ausentes por cero; coordenadas fuera de rango, valores no finitos, timestamps inválidos o documentos XML inválidos cancelan el lote antes de escribir.

La clave de fusión GPS es `(timestamp UTC, data_source)`, conservando fuentes históricas distintas. Las rutas nuevas usan `data_source = 'Google Health TCX:<exercise_id>'`, sin añadir campos al esquema bronze existente. La respuesta incluye el número de posiciones en `counts.gps_location` y `gps_location_exports` con rutas exportadas, sesiones sin GPS y exportaciones sin posiciones. Los reintentos 429/5xx y de transporte están acotados. Un error 403 se reporta con los permisos necesarios y no se omite silenciosamente; ningún destino se escribe si falla una descarga.

Se necesitan ambos scopes OAuth de lectura: `https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly` y `https://www.googleapis.com/auth/googlehealth.location.readonly`. Agregar un scope al código no amplía un refresh token existente: para ampliar permisos se repite el consentimiento del usuario conservando los demás scopes y se guarda el nuevo refresh token en una versión de `health-api-oauth`. La autorización de ubicación ya está concedida y la descarga TCX se verificó con rutas reales.

Para pruebas de GPS aisladas genera el body desde `params.json` con `jq '.request += {"datasets":["gps_location"],"lookback_days":3,"dry_run":true}' params.json`, revisa el conteo y repite con `dry_run: false` para cargar. `gps_location` está incluido en `request.datasets` de `params.json` y en el body de Scheduler; la carga diaria ejecuta a las 06:00 de `America/Mexico_City` y consulta los últimos 16 días. Los TCX se procesan en memoria; sólo se escriben las posiciones NDJSON en el bucket. Referencia del [método exportExerciseTcx](https://developers.google.com/health/reference/rest/v4/users.dataTypes.dataPoints/exportExerciseTcx).

Para repetir el consentimiento desde la raíz del proyecto, `ingestion/authorize_gps.py` usa el cliente OAuth existente en `.secrets/g-healt-creds.json`, abre el navegador con callback `http://localhost:8080/`, solicita los scopes de lectura actuales más ubicación y guarda una nueva versión de `health-api-oauth`. Requiere `google-auth-oauthlib` y `google-cloud-secret-manager`; no imprime ni guarda tokens en archivos locales. Verifica que el cliente coincida con el secreto y que se concedan todos los permisos antes de actualizarlo:

```sh
GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" \
  .venv/bin/python ingestion/authorize_gps.py
```

La función desplegada está activa en la revisión `health-api-ingest-00003-yab`. La carga GPS de octubre recuperó 9 rutas con 15,410 posiciones y actualizó el pipeline de rutas en BigQuery. La configuración diaria de Scheduler incluye GPS y conserva el horario y los demás datasets existentes.

## Idempotencia y riesgos

Una partición se reescribe como un único archivo canónico `<dataset>/year=YYYY/month=MM/<dataset>_YYYY-MM.ndjson`, con una línea JSON y newline final. Antes de guardar se lee el archivo previo, se deduplica por llave estable y se fusionan dicts de manera profunda: valores nuevos no nulos completan/reemplazan, `null` y listas/dicts vacíos no borran datos previos; zonas se combinan por identidad y stages nuevos no vacíos reemplazan los antiguos. Para daily la llave es día civil y, si la API devuelve múltiples fuentes el mismo día, se conserva determinísticamente la fila serializada lexicográficamente menor. Reintentos y ventanas solapadas no duplican. La idempotencia está acotada a la partición mensual: si una corrección remota cambia el inicio de una sesión a otro mes, el ID puede permanecer en ambas particiones porque no se hace migración ni borrado entre meses. Tampoco se detectan borrados remotos.

Si existe cualquier objeto no canónico bajo la partición, incluso sin extensión, la ejecución falla antes de empezar commits. Se exige `if_generation_match` al crear/reemplazar; un conflicto 412 hace hasta tres recargas/merges sin volver a llamar API. La validación previa de destinos evita iniciar escrituras si se detectan blobs incompatibles, aunque fallos de red entre particiones no son una transacción global. `dry_run` consulta y convierte y comprueba particiones, pero no modifica GCS. Los NDJSON `_api` son archivo fuera de las rutas wildcard bronze y se actualizan por clave estable para sesiones incompatibles.

## Despliegue e IAM

`deploy.sh` prepara función Gen2 Python 3.12 privada y Scheduler diario 06:00 `America/Mexico_City`, con body desde `params.json`, OIDC, 540 s y retries limitados. Requiere `gcloud` ya autenticado según el procedimiento local; el script no autentica, habilita APIs, crea cuentas, otorga IAM ni crea/activa secretos.

El refresh token debe haber sido autorizado con los scopes de lectura requeridos por los tipos consultados (`activity_and_fitness`, `health_metrics_and_measurements`, `sleep` y, para GPS, `location`); el código conserva los scopes concedidos en ese flujo. La cuenta de ejecución necesita `roles/secretmanager.secretAccessor` sobre el secreto OAuth, `roles/storage.objectViewer` para listar/leer y `roles/storage.objectUser` (o permisos equivalentes acotados) para crear y reemplazar objetos, y permisos para usar el bucket. Para llamar la función privada con curl, envía `Authorization: Bearer $ID_TOKEN` con audiencia igual a la URL de la función. La cuenta invocadora de Scheduler necesita `roles/run.invoker` sobre el servicio Gen2; la identidad que administra Scheduler necesita `iam.serviceAccounts.actAs` sobre ella. Las credenciales OAuth guardadas en Secret Manager son un JSON con `client_id`, `client_secret`, `refresh_token` y opcionalmente `token_uri` exactamente `https://oauth2.googleapis.com/token`. No se aceptan secretos en el body ni se registran tokens o registros de salud. Revisa scopes efectivos y políticas OAuth antes de ejecutar en producción.

Para desplegar desde la raíz:

```sh
GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" \
CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE="$SA_KEY" \
  bash cloud_functions/g-heal-ingestion/deploy.sh
```

Variables opcionales: `PROJECT_ID`, `REGION`, `FUNCTION_NAME`, `RUNTIME_SERVICE_ACCOUNT`, `SCHEDULER_SERVICE_ACCOUNT`, `SCHEDULER_JOB`, `TIME_ZONE`, `CRON`, `TIMEOUT`. El soporte GPS está desplegado y habilitado en Scheduler; el body canónico de la carga diaria está en `params.json`.
