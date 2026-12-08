# G-Health Pipeline — Pixel Watch → GCP

Pipeline de datos personal que lleva lo que mide un **Google Pixel Watch** (ejercicio, rutas GPS, frecuencia cardiaca, sueño y recuperación) desde **Google Health API** hasta un **dashboard de ciclismo urbano** en GCP. El objetivo final es conectar los datos a un LLM para obtener recomendaciones y apoyo en el análisis.

## Arquitectura

![Arquitectura](docs/img/arquitectura.png)

| Capa               | Tecnología                                           | Dónde                                                                              |
| ------------------ | ---------------------------------------------------- | ---------------------------------------------------------------------------------- |
| Ingesta            | Cloud Functions Gen2 (Python 3.12) + Cloud Scheduler | [`cloud_functions/g-heal-ingestion/`](cloud_functions/g-heal-ingestion/README.md)  |
| Data lake (bronze) | Cloud Storage, NDJSON con particiones `year=/month=` | `gs://raw_fit_healt`                                                               |
| Warehouse          | BigQuery (`bronze`, `silver`, `gold`)                | proyecto `proyecto-personal-454101`                                                |
| Transformación     | Dataform (core 3.0)                                  | repo aparte: [`saul-code/dataform-gcp`](https://github.com/saul-code/dataform-gcp) |
| Visualización      | Dash + Plotly + Dash Bootstrap Components            | [`urban-cycling-analytics/`](urban-cycling-analytics/README.md)                    |
| Carga histórica    | Scripts Python locales                               | [`ingestion/`](ingestion/)                                                         |


## Dashboard

El dashboard por el momento muestra mis viajes en bici por la ciudad, simplemente quiero ver que tanto mejoro con el tiempo y que tan constante soy.
![dashboard](docs/img/dashboard.png)
## Estado

| Componente                                                                                                    | Estado                                                            |
| ------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------- |
| Ingesta diaria (10 datasets, GPS incluido)                                                                    | ✅ En producción                                                  |
| Carga histórica del export de Google Takeout                                                                  | ✅ Hecha                                                          |
| Dataform: staging, silver (`daily_health`, `exercise_*`, `sleep_*`), gold (`cycling_rides`, `cycling_splits`) | ✅ En producción · 🚧 sleep score estimado en desarrollo          |
| Dashboard de ciclismo (4 pestañas)                                                                            | ✅ Desplegado, privado con IAP                                    |
| `cardio_acwr`, `cardio_load`, `daily_readiness`, `live_pace`, `sleep_score` vía API                           | ⏸️ Sin mapeo verificable en la API; se toman del export histórico |
| Capa LLM                                                                                                      | 📋 Pendiente                                                      |

## Estructura del repositorio

```text
.
├── cloud_functions/g-heal-ingestion/   # Ingesta diaria Google Health API → GCS
│   ├── main.py                         # Entry point: ingest_health
│   ├── params.json                     # Contrato del body (lo usa Scheduler)
│   ├── params-gps.json                 # Body para pruebas aisladas de GPS
│   ├── fixtures/bronze_contract.json   # Esquema bronze real usado en tests
│   ├── deploy.sh                       # Deploy de la función + Scheduler
│   └── tests/
├── ingestion/                          # Scripts locales
│   ├── google_health_to_ndjson.py      # Export de Takeout → NDJSON particionado
│   ├── create_bronze_tables.py         # Crea las tablas externas bronze.raw_<dataset>
│   ├── authorize_gps.py                # Reautoriza OAuth (incluye scope de ubicación)
│   └── schemas/                        # Esquemas BigQuery por dataset
├── urban-cycling-analytics/            # Dashboard Dash (Cloud Function + IAP)
├── notebook/                           # Prueba de conexión a Google Health API
├── prompt.md                           # Especificación original del dashboard
├── README.md
└── RUNBOOK.md                          # Operación, despliegues y troubleshooting
```

## Datasets bronze

Cada dataset vive en `gs://raw_fit_healt/<dataset>/year=YYYY/month=MM/<dataset>_YYYY-MM.ndjson` y se expone como tabla externa `bronze.raw_<dataset>`.

| Dataset                                                                                                   | Contenido                                                                     |
| --------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| `daily_hrv`, `daily_resting_heart_rate`, `daily_respiratory_rate`, `daily_spo2`, `daily_heart_rate_zones` | Métricas diarias de recuperación                                              |
| `exercise`, `exercise_details`                                                                            | Sesiones de ejercicio (resumen y detalle), con minutos por nivel de actividad |
| `heart_rate_exercise`                                                                                     | FC muestra a muestra durante el ejercicio y 10 min de recuperación            |
| `gps_location`                                                                                            | Rutas GPS desde el export TCX de cada sesión                                  |
| `sleep`                                                                                                   | Sesiones de sueño con etapas                                                  |

Las reglas de conversión, idempotencia y límites están documentadas en el [README de la ingesta](cloud_functions/g-heal-ingestion/README.md).

## Inicio rápido

Requisitos: Python 3.12, [`uv`](https://docs.astral.sh/uv/), `gcloud` y una service account con acceso al proyecto, con su llave en `.secrets/`.

```bash
git clone <este-repo> g-healt-project && cd g-healt-project
git clone git@github.com:saul-code/dataform-gcp.git   # transformaciones (opcional)
export SA_KEY="$PWD/.secrets/<llave-service-account>.json"
```

Dashboard local con datos de demostración (no requiere GCP):

```bash
cd urban-cycling-analytics
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python3.12 -r requirements.txt
.venv/bin/python3.12 app.py    # http://localhost:8050
```

Tests:

```bash
(cd urban-cycling-analytics && .venv/bin/python3.12 -m pytest -q tests)
(cd cloud_functions/g-heal-ingestion && uv run --python 3.12 --with-requirements requirements.txt --with pytest python -m pytest -q tests)
uv run --python 3.12 --with pytest --with google-auth-oauthlib --with google-cloud-secret-manager python -m pytest -q ingestion/test_authorize_gps.py
```

Despliegues, cargas manuales, backfills, reautorización OAuth y solución de problemas: ver **[RUNBOOK.md](RUNBOOK.md)**.

## Seguridad y privacidad

- Sin secretos en el código: el refresh token OAuth está en Secret Manager (`health-api-oauth`) y las llaves de service account en `.secrets/`, que está ignorado.
- La función de ingesta y el dashboard son **privados** (`--no-allow-unauthenticated`). El dashboard se abre con IAP o con `gcloud run services proxy`.
- El dashboard corre con una service account de solo lectura sobre una única tabla, y al navegador nunca llegan IDs, horas exactas ni coordenadas.
- Para scripts locales, la credencial se inyecta por comando (`GOOGLE_APPLICATION_CREDENTIALS=... comando`) y no en la configuración global del shell.
