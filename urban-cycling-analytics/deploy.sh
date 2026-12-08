#!/usr/bin/env bash
# Despliega el dashboard como Cloud Function Gen2 privada.
# En runtime la función consulta BigQuery con la cuenta de servicio adjunta (ADC, sin llave JSON),
# una sola vez por instancia y por TTL (DASHBOARD_CACHE_TTL_SECONDS).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
PROJECT="proyecto-personal-454101"
REGION="us-central1"
SERVICE="urban-cycling-analytics"
RUNTIME_SA="${RUNTIME_SA:-cycling-dashboard-reader@${PROJECT}.iam.gserviceaccount.com}"
TABLE="${DASHBOARD_BQ_TABLE:-proyecto-personal-454101.silver.exercise_cycling}"
CACHE_TTL="${DASHBOARD_CACHE_TTL_SECONDS:-21600}"
CREDENTIALS="${GOOGLE_APPLICATION_CREDENTIALS:?Define GOOGLE_APPLICATION_CREDENTIALS con la ruta de la llave de la service account}"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/src" "$TMP/assets"
cp "$ROOT/app.py" "$ROOT/main.py" "$ROOT/requirements.txt" "$TMP/"
for file in __init__.py data_loader.py preprocessing.py privacy.py metrics.py figures.py insights.py demo.py; do
  [[ -f "$ROOT/src/$file" ]] && cp "$ROOT/src/$file" "$TMP/src/$file"
done
cp "$ROOT/assets/styles.css" "$TMP/assets/styles.css"
if find "$TMP" -type d -name __pycache__ | grep -q .; then echo "No se permite __pycache__ en el staging." >&2; exit 1; fi

gcp() { GOOGLE_APPLICATION_CREDENTIALS="$CREDENTIALS" CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE="$CREDENTIALS" gcloud "$@"; }

# La identidad de runtime debe existir (ver README → "Cuenta de servicio de solo lectura").
if ! gcp iam service-accounts describe "$RUNTIME_SA" --project="$PROJECT" >/dev/null 2>&1; then
  echo "No existe $RUNTIME_SA. Créala primero (README)." >&2; exit 1
fi

# No ampliar acceso: abortar si el servicio ya tiene invocador público.
set +e
POLICY_RESULT="$(gcp run services get-iam-policy "$SERVICE" --region="$REGION" --project="$PROJECT" --format=json 2>&1)"
POLICY_STATUS=$?
set -e
if [[ "$POLICY_STATUS" -ne 0 ]] && ! printf '%s' "$POLICY_RESULT" | grep -q 'NOT_FOUND'; then
  echo "No se pudo verificar la política de invocación existente:" >&2; printf '%s\n' "$POLICY_RESULT" >&2; exit "$POLICY_STATUS"
fi
if [[ "$POLICY_STATUS" -eq 0 ]] && printf '%s' "$POLICY_RESULT" | grep -Eq 'allUsers|allAuthenticatedUsers'; then
  echo "Servicio existente tiene invocador público; detener para no ampliar acceso." >&2; exit 1
fi

# Recordar si IAP estaba activo para restaurarlo tras el deploy.
IAP_WAS_ON=0
if [[ "$POLICY_STATUS" -eq 0 ]] && gcp run services describe "$SERVICE" --region="$REGION" --project="$PROJECT" --format=yaml 2>/dev/null | grep -q "iap-enabled: 'true'"; then IAP_WAS_ON=1; fi

PUBLIC_URL="$(gcp run services describe "$SERVICE" --region="$REGION" --project="$PROJECT" --format='value(status.url)' 2>/dev/null || true)"

gcp functions deploy "$SERVICE" --gen2 --project="$PROJECT" --region="$REGION" --runtime=python312 \
  --source="$TMP" --entry-point=dashboard --trigger-http --no-allow-unauthenticated \
  --service-account="$RUNTIME_SA" --memory=512Mi --max-instances=2 \
  --set-env-vars="DASHBOARD_SOURCE=bigquery,DASHBOARD_BQ_TABLE=${TABLE},DASHBOARD_CACHE_TTL_SECONDS=${CACHE_TTL},DASHBOARD_PUBLIC_URL=${PUBLIC_URL}"

AFTER="$(gcp run services get-iam-policy "$SERVICE" --region="$REGION" --project="$PROJECT" --format=json)"
if printf '%s' "$AFTER" | grep -Eq 'allUsers|allAuthenticatedUsers'; then echo "Error: política pública detectada tras deploy." >&2; exit 1; fi
if [[ "$IAP_WAS_ON" -eq 1 ]] && ! gcp run services describe "$SERVICE" --region="$REGION" --project="$PROJECT" --format=yaml | grep -q "iap-enabled: 'true'"; then
  echo "Restaurando IAP desactivado por el deploy"; gcp run services update "$SERVICE" --region="$REGION" --project="$PROJECT" --iap
fi
echo "Desplegado. Con IAP abre la URL del servicio; sin IAP: gcloud run services proxy $SERVICE --project=$PROJECT --region=$REGION --port=8765"
