# RUNBOOK — G-Health Pipeline

Procedimientos de operación: verificar la carga diaria, cargas manuales y backfills, despliegues, reautorización OAuth y solución de problemas. Para la arquitectura, ver [README.md](README.md).

## 0. Referencia rápida

| Recurso | Valor |
|---|---|
| Proyecto GCP | `proyecto-personal-454101` |
| Región | `us-central1` |
| Función de ingesta | `health-api-ingest` (Gen2, privada, entry point `ingest_health`) |
| SA de runtime de la ingesta | `health-api-ingest@proyecto-personal-454101.iam.gserviceaccount.com` |
| Job de Scheduler | `health-api-daily`: `0 6 * * *` `America/Mexico_City`, últimos 16 días |
| Secreto OAuth | `health-api-oauth` (Secret Manager) |
| Bucket bronze | `gs://raw_fit_healt` |
| Datasets BigQuery | `bronze`, `silver`, `gold`, `dataform_assertions` |
| Repo Dataform (GCP) | `transformacion-datos` (us-central1); runner `dataform-runner@proyecto-personal-454101` |
| Dashboard | `urban-cycling-analytics` (Gen2, privada, IAP); SA `cycling-dashboard-reader` |

### Variables de entorno (`.env`)
 valores de la tabla anterior están en `.env`, que no se versiona. La plantilla es [`.env.example`](.env.example). Para empezar:

```bash
cp .env.example .env          # completar los valores
set -a; source .env; set +a   # carga las variables solo en esta terminal
echo "$PROJECT_ID $REGION $FUNCTION_NAME"
```

- Las variables de la ingesta (`PROJECT_ID`, `REGION`, `FUNCTION_NAME`, `RUNTIME_SERVICE_ACCOUNT`, `SCHEDULER_JOB`, `SCHEDULER_SERVICE_ACCOUNT`, `TIME_ZONE`, `CRON`, `TIMEOUT`) tienen el mismo nombre que lee `deploy.sh`. Con el `.env` cargado no hace falta pasarlas.
- El dashboard toma del `.env` `RUNTIME_SA`, `DASHBOARD_BQ_TABLE`, `DASHBOARD_CACHE_TTL_SECONDS`, `USER_EMAIL` e `IAP_CLIENT_ID`. El proyecto, la región y el servicio siguen escritos en sus scripts.
- `source .env` afecta solo la terminal actual. Nunca se agrega a `~/.zshrc`.

### Credenciales locales

Nunca se configuran globalmente. Se inyectan **en la misma línea** del comando. `SA_KEY` viene del `.env`, o se define a mano:

```bash
export SA_KEY="$PWD/.secrets/<llave-service-account>.json"
```

- Python (BigQuery, GCS y Secret Manager): `GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" python ...`
- `gcloud` ignora `GOOGLE_APPLICATION_CREDENTIALS`, así que hay que añadir `CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE="$SA_KEY"`.
- `bq` CLI: mejor usar el cliente Python de BigQuery.
- La SA **no** puede habilitar APIs, crear service accounts ni administrar IAM. Esas tareas se hacen con la cuenta owner (`CLOUDSDK_CORE_ACCOUNT=<owner>`).

Atajo usado en este documento. Hay que definirlo en cada terminal nueva, después de cargar el `.env`. No se llama `gcp` porque oh-my-zsh ya usa ese nombre como alias de `git cherry-pick`:

```bash
gcloud_sa() { GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE="$SA_KEY" gcloud "$@"; }
```

---

## 1. Verificar la carga diaria

1. Último intento del Scheduler:
   ```bash
   gcloud_sa scheduler jobs describe health-api-daily --location=us-central1 --project=proyecto-personal-454101 \
     --format='value(state,lastAttemptTime,status)'
   ```
   Un `status` vacío o `code: 0` indica éxito. **`code: 14` (UNAVAILABLE) significa que la función respondió `503`**: la ingesta falló y no escribió nada.
2. Logs de la función en las últimas 24 h:
   ```bash
   gcloud_sa functions logs read health-api-ingest --gen2 --region=us-central1 --project=proyecto-personal-454101 --limit=50
   ```
   La función **no registra el motivo** del error, para no exponer datos de salud ni tokens: solo aparece la petición con `503`. Para ver el mensaje, hacer un `dry_run` de 1 día (sección 2): la respuesta trae `{"error": "..."}`. Si dice `Google Health API request failed after retries`, revisar primero el token OAuth (sección 3.1).
3. Revisar que las particiones del mes se actualizaron:
   ```bash
   gcloud_sa storage ls -l "gs://raw_fit_healt/exercise/year=$(date +%Y)/month=$(date +%m)/"
   ```
4. Si Dataform corre por workflow config, revisar la última ejecución en **Dataform → transformacion-datos → Workflow execution logs**. Si falla alguna aserción, ver la sección 5.

## 2. Ejecución manual y backfill

La función acepta el mismo body que `params.json`. En `request` se puede indicar `start_date`/`end_date` (ISO, fin exclusivo) o `lookback_days` (1–90), además de `datasets` y `dry_run`.

```bash
FUNCTION_URL=$(gcloud_sa functions describe health-api-ingest --gen2 --region=us-central1 \
  --project=proyecto-personal-454101 --format='value(serviceConfig.uri)')
ID_TOKEN=$(gcloud_sa auth print-identity-token --audiences="$FUNCTION_URL")
```

**Siempre ejecutar primero en `dry_run`.** Consulta la API, convierte los datos y valida las particiones sin escribir en GCS:

```bash
jq '.request += {"start_date":"2026-10-01","end_date":"2026-11-01","dry_run":true} | del(.request.lookback_days)' \
  cloud_functions/g-heal-ingestion/params.json > /tmp/backfill.json
curl -sS -X POST "$FUNCTION_URL" -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $ID_TOKEN" --data-binary @/tmp/backfill.json | jq
```

Revisar `counts`, `unsupported`, `skipped_incompatible_ids`, `gps_location_exports` y `exercise_activity_level_coverage`. Si todo es correcto, repetir con `"dry_run": false`.

- Un backfill largo puede pasar del timeout de 540 s. Conviene partirlo en meses.
- Para limitar a ciertos datasets: `"datasets": ["exercise"]`. Para GPS aislado: `jq '.request += {"datasets":["gps_location"],"lookback_days":3,"dry_run":true}' cloud_functions/g-heal-ingestion/params.json`.
- La escritura es idempotente por partición mensual, así que repetir un rango no duplica filas.
- Después de un backfill hay que ejecutar Dataform (sección 5) para propagar los datos a silver y gold.

## 3. Token OAuth de Google Health

### 3.1 Síntomas y diagnóstico

- El Scheduler muestra `status.code: 14` y la función responde `503` todos los días.
- Un `dry_run` responde `{"error": "Google Health API request failed after retries"}`. Cuando falla la renovación del token, la función da este mismo mensaje genérico, no un 401.
- La última partición escrita en bronze tiene fecha de hace varios días.

Para confirmar que la causa es el token, renovarlo localmente. El script imprime solo el resultado, nunca el token:

```bash
GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" uv run --quiet --python 3.12 \
  --with google-cloud-secret-manager --with google-auth --with requests python - <<'EOF'
import json
from google.cloud import secretmanager
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
v = json.loads(secretmanager.SecretManagerServiceClient().access_secret_version(
    name="projects/proyecto-personal-454101/secrets/health-api-oauth/versions/latest").payload.data)
c = Credentials(None, refresh_token=v["refresh_token"], token_uri="https://oauth2.googleapis.com/token",
                client_id=v["client_id"], client_secret=v["client_secret"])
try: c.refresh(Request()); print("refresh OK")
except Exception as e: print("refresh FALLÓ:", type(e).__name__, str(e)[:150])
EOF
```

Si imprime `invalid_grant: Token has been expired or revoked`, hay que reautorizar (3.2). Para saber cuándo se emitió el token actual:

```bash
gcloud_sa secrets versions list health-api-oauth --project=proyecto-personal-454101 --limit=3
```

> **Causa conocida: expira cada 7 días.** Mientras la pantalla de consentimiento OAuth esté en modo **Testing**, Google invalida los refresh tokens a los 7 días. Pasó el 2026-12-02: el token se emitió el 25-nov a las 18:25 UTC y la última carga correcta fue el 2-dic a las 16:31 UTC. La solución permanente está en 3.3.

### 3.2 Reautorizar

También se reautoriza al agregar un scope nuevo. Se corre en la terminal propia, porque abre el navegador para dar el consentimiento:

```bash
GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" uv run --python 3.12 --with google-auth-oauthlib --with google-cloud-secret-manager \
  python ingestion/authorize_gps.py
```

- Usa el cliente OAuth de `.secrets/g-healt-creds.json` y abre el navegador con el callback `http://localhost:8080/`.
- Pide todos los scopes de lectura (`activity_and_fitness`, `health_metrics_and_measurements`, `sleep`, `location`) y guarda **una nueva versión** de `health-api-oauth`. Nunca imprime tokens.
- La función lee siempre `latest`, así que no hace falta redesplegar. Para validar, repetir la prueba de 3.1 o hacer un `dry_run` corto (sección 2).
- Si aparece `redirect_uri_mismatch`, registrar `http://localhost:8080/` (con barra final) en el cliente OAuth. Ver el notebook `notebook/g_healt_api_connection.ipynb`.

Después de reautorizar, lanzar la carga sin esperar al día siguiente. La ventana de 16 días recupera el hueco si la caída fue de menos de 16 días; si fue más larga, hacer un backfill (sección 2):

```bash
gcloud_sa scheduler jobs run health-api-daily --location=us-central1 --project=proyecto-personal-454101
```

Luego verificar como en la sección 1 y ejecutar Dataform (sección 5).

### 3.3 Evitar la expiración semanal

En [Google Auth Platform → Público](https://console.cloud.google.com/auth/audience), cambiar el estado de publicación de **Testing** a **In production** y reautorizar una vez más. Para uso personal no hace falta la verificación de Google: al autorizar aparece un aviso de "app no verificada", que se acepta. Mientras siga en Testing, hay que reautorizar antes de que pasen 7 días desde la última versión del secreto.

## 4. Desplegar la ingesta

```bash
(cd cloud_functions/g-heal-ingestion && uv run --python 3.12 --with-requirements requirements.txt --with pytest python -m pytest -q tests)
set -a; source .env; set +a
CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE="$SA_KEY" bash cloud_functions/g-heal-ingestion/deploy.sh
```

- Al terminar, la salida muestra la revisión nueva (`serviceConfig.revision`) y el job del Scheduler. El `status` del job es el de la **última ejecución anterior** al deploy: un `code: 14` ahí no significa que el deploy haya fallado (ver sección 1).
- En la salida, el body del Scheduler aparece enmascarado con `•`. Es `params.json` en base64, no una llave.

- `deploy.sh` despliega la función privada (1 GiB, máximo 1 instancia, 540 s), le da `run.invoker` a la SA del Scheduler y crea o actualiza `health-api-daily` con el body de `params.json`.
- **Cambiar datasets o la ventana diaria = editar `params.json` y redesplegar.** El Scheduler lee el body en el momento del deploy.
- Variables opcionales: `PROJECT_ID`, `REGION`, `FUNCTION_NAME`, `RUNTIME_SERVICE_ACCOUNT`, `SCHEDULER_SERVICE_ACCOUNT`, `SCHEDULER_JOB`, `TIME_ZONE`, `CRON`, `TIMEOUT`.
- El script no habilita APIs, no crea service accounts y no otorga IAM fuera del invoker. Los permisos requeridos están en el [README de la ingesta](cloud_functions/g-heal-ingestion/README.md#despliegue-e-iam).
- **Rollback:** en Cloud Run, mover el tráfico a la revisión anterior:
  ```bash
  gcloud_sa run services update-traffic health-api-ingest --region=us-central1 --project=proyecto-personal-454101 \
    --to-revisions=<revision-anterior>=100
  ```

## 5. Transformaciones (Dataform)

El código está en el repo aparte [`saul-code/dataform-gcp`](https://github.com/saul-code/dataform-gcp) (rama `wks-g-healt`). Para ejecutar localmente:

```bash
cd dataform-gcp
# Credenciales temporales: borrar al terminar
python3 -c 'import json,os;print(json.dumps({"projectId":"proyecto-personal-454101","location":"US","credentials":open(os.environ["SA_KEY"]).read()}))' > /tmp/df-creds.json
npx @dataform/cli compile
npx @dataform/cli run --credentials /tmp/df-creds.json --actions cycling_rides --include-deps --include-dependents
rm /tmp/df-creds.json
```

- `--actions X` se repite por cada acción. `--include-dependents` agrega las aserciones y los modelos que dependen de ella.
- En GCP, los workflow configs deben correr como `dataform-runner@` (strict act-as).
- Las tablas bronze son **externas** sobre GCS: los datos nuevos se ven sin recrearlas. Solo hace falta recrearlas si cambia el esquema (sección 6).

## 6. Carga histórica y tablas bronze

Solo se usa para reconstruir desde un export de Google Takeout.

```bash
python3 ingestion/google_health_to_ndjson.py --export-dir "Google Health" --out-dir ndjson_out
gcloud_sa storage rsync -r ndjson_out gs://raw_fit_healt     # revisar antes con --dry-run
GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" uv run --python 3.12 --with google-cloud-bigquery python ingestion/create_bronze_tables.py --dry-run
GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" uv run --python 3.12 --with google-cloud-bigquery python ingestion/create_bronze_tables.py           # --replace si cambió el esquema
```

> ⚠️ El `rsync` sobrescribe los archivos canónicos `<dataset>_YYYY-MM.ndjson`. Si la ingesta diaria ya escribió esos meses, se pierden los datos que no venían en el export. Para meses ya cubiertos por la API, preferir el backfill por API (sección 2).

## 7. Dashboard

```bash
cd urban-cycling-analytics
.venv/bin/python3.12 -m pytest -q tests
GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" ./deploy.sh
```

- El deploy aborta si el servicio tiene un invocador público, y restaura IAP si el deploy lo desactivó.
- Configurar IAP la primera vez (con la cuenta owner): `USER_EMAIL=<tu-cuenta> ./setup_iap.sh [client_secret.json]`.
- Acceso sin IAP: `gcloud_sa run services proxy urban-cycling-analytics --project=proyecto-personal-454101 --region=us-central1 --port=8765`.
- Los datos se cachean 6 h por instancia (`DASHBOARD_CACHE_TTL_SECONDS`). Para forzar un refresco, redesplegar o esperar a que arranque una instancia nueva.
- Local con BigQuery: `DASHBOARD_SOURCE=bigquery GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" .venv/bin/python3.12 app.py`.

## 8. Troubleshooting

| Síntoma | Causa probable | Acción |
|---|---|---|
| Scheduler con `code: 14` y `503` diarios, sin mensaje en logs | La función no registra el motivo | `dry_run` de 1 día para leer `error` (sección 1) |
| `Google Health API request failed after retries` | Casi siempre es el refresh token expirado (`invalid_grant`). También puede ser un 429/5xx persistente de la API | Diagnóstico 3.1 → reautorizar 3.2 |
| Hay que reautorizar cada ~7 días | Pantalla de consentimiento OAuth en modo Testing | Publicar en *In production* (3.3) |
| `Google Health API returned HTTP 401/403` | Token sin los scopes necesarios | Reautorizar con todos los scopes (3.2) |
| `503` con error 403 en GPS | Falta el scope `location` o el permiso de ubicación | Reautorizar con todos los scopes |
| `400` en la respuesta | Body inválido: fechas, `lookback_days` fuera de 1–90 o `prefix` no vacío | Corregir `params.json` o el body |
| `415` / `405` | Falta `Content-Type: application/json` o el método no es POST | Revisar el curl o el Scheduler |
| Falla por "objeto no canónico" en una partición | Hay un archivo extra bajo `<dataset>/year=/month=` | Moverlo fuera de la ruta bronze (no borrarlo sin revisar) y reintentar |
| Conflictos 412 repetidos | Dos ejecuciones simultáneas escribiendo la misma partición | No lanzar manuales mientras corre el Scheduler; reintentar |
| Dataset en `unsupported` | `cardio_*`, `daily_readiness`, `live_pace`, `sleep_score` no tienen mapeo en la API | Esperado; no es error |
| IDs en `skipped_incompatible_ids` | IDs no numéricos (UUID) que no caben en `logId INT64` | Se guardan bajo `_api/`; no se pierden |
| `minutes_*` NULL en ejercicio | Cobertura incompleta de `activity-level` | Esperado. Si la API completa los datos después, repetir el backfill de `exercise` |
| Horas corridas 6 h en análisis | `start_at` de `stg_exercise` está en UTC | Usar `datetime(timestamp(start_at), 'America/Mexico_City')` o `start_at_local` |
| `list_rows` da 400 en bronze | Las tablas externas no soportan `list_rows` | Usar `client.query(...)` |
| `gcloud` usa otra cuenta | No se pasó el override | Agregar `CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE="$SA_KEY"` |
| Deploy gen2 con 403 `actAs` | La SA que despliega no tiene `serviceAccountUser` sobre la SA de runtime o la de cómputo por defecto | Otorgarlo con la cuenta owner |

## 9. Checklist antes de hacer push

- [ ] `git status` sin `.secrets/`, `.env` (solo `.env.example`, con valores de ejemplo), datos de salud (`Google Health/`, `*_data/`, `ndjson_*`) ni `__pycache__`.
- [ ] Sin rutas absolutas locales ni correos personales: `git grep -nE '/Users/|@gmail' -- ':!RUNBOOK.md'`.
- [ ] Los tests de las tres partes pasan (ver [README](README.md#inicio-rápido)).
