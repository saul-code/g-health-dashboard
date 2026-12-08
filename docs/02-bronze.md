# 2. Capa bronze — data lake y tablas externas

Bronze guarda el dato **tal como llega**, en NDJSON particionado en Cloud Storage. BigQuery lo lee como **tablas externas**, sin copiarlo, así que una carga nueva en el bucket es visible al instante.

## Layout en GCS

```text
gs://raw_fit_healt/
├── <dataset>/year=YYYY/month=MM/<dataset>_YYYY-MM.ndjson   # un archivo canónico por mes
└── _api/<dataset>/...                                      # sesiones de la API con ID no numérico (fuera de bronze)
```

- Hive partitioning: `year` y `month` salen de la ruta y **no** van dentro del JSON.
- Una línea JSON por registro, con nombres en `snake_case`.
- Los timestamps se guardan como string, con el mismo formato del export original. El ejercicio está en **UTC** y el sueño en **hora local** (ver la sección de zonas horarias).

## Tablas externas `bronze.raw_<dataset>`

| Tabla | Fuente de datos nuevos | Grano |
|---|---|---|
| `raw_daily_hrv` | API diaria | día |
| `raw_daily_resting_heart_rate` | API diaria | día |
| `raw_daily_respiratory_rate` | API diaria | día |
| `raw_daily_spo2` | API diaria | día |
| `raw_daily_heart_rate_zones` | API diaria | día |
| `raw_exercise` | API diaria | sesión |
| `raw_exercise_details` | API diaria | sesión |
| `raw_heart_rate_exercise` | API diaria | segundo dentro de una sesión |
| `raw_gps_location` | API diaria (TCX) | punto GPS |
| `raw_sleep` | API diaria | sesión de sueño |
| `raw_daily_readiness` | Solo export histórico | día |
| `raw_sleep_score` | Solo export histórico | sesión de sueño |
| `raw_cardio_acwr` | Solo export histórico | día |
| `raw_cardio_load` | Solo export histórico | minuto (cobertura parcial) |
| `raw_live_pace` | Solo export histórico | segundo |

Los esquemas de las tablas están en [`ingestion/schemas/`](../ingestion/schemas/), en el formato de la API de BigQuery. En Dataform se declaran como fuentes en `definitions/sources.js`.

## Carga histórica (Google Takeout)

Antes de la ingesta por API, el histórico se cargó desde el export de Google Health (Takeout), con dos scripts locales:

| Script | Qué hace |
|---|---|
| [`ingestion/google_health_to_ndjson.py`](../ingestion/google_health_to_ndjson.py) | Convierte los CSV y JSON del export (`Google Health/`) al layout bronze en `ndjson_out/`. Pasa los nombres a `snake_case`, los números a int/float y los vacíos a `null`. Toma la partición de los primeros 7 caracteres del timestamp y quita solo los duplicados exactos. |
| [`ingestion/create_bronze_tables.py`](../ingestion/create_bronze_tables.py) | Infiere el esquema desde `ndjson_out/`, lo guarda en `ingestion/schemas/` y crea las tablas externas `bronze.raw_<dataset>`. Admite `--dry-run` y `--replace`. |

El export crudo (`Google Health/`), `exercise_data/`, `sleep_data/` y `ndjson_out/` **no se versionan**. Los comandos están en [RUNBOOK §6](../RUNBOOK.md#6-carga-histórica-y-tablas-bronze), con la advertencia de no sobrescribir meses que ya cubrió la API.

## Zonas horarias

| Dato | Zona en bronze | Cómo convertir |
|---|---|---|
| Ejercicio (`startTime`) | **UTC**, aunque la documentación de staging dice "hora local" | `datetime(timestamp(start_at), 'America/Mexico_City')`. Silver ya entrega `start_at_local` |
| Sueño | Hora local, sin offset | Usar tal cual |
| Métricas diarias | Fecha civil (medianoche UTC en el timestamp) | `timestamp[:10]` es la llave del día |
| GPS y FC por segundo | UTC | Convertir a local en silver |

Esto se verificó cruzando ciclismo contra sueño: con `start_at` sin convertir, 62 de 183 recorridos caían dentro de una sesión de sueño; con −6 h, ninguno.
