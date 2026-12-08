#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ID="${PROJECT_ID:-proyecto-personal-454101}"
REGION="${REGION:-us-central1}"
FUNCTION_NAME="${FUNCTION_NAME:-health-api-ingest}"
RUNTIME_SERVICE_ACCOUNT="${RUNTIME_SERVICE_ACCOUNT:-health-api-ingest@${PROJECT_ID}.iam.gserviceaccount.com}"
SCHEDULER_JOB="${SCHEDULER_JOB:-health-api-daily}"
SCHEDULER_SERVICE_ACCOUNT="${SCHEDULER_SERVICE_ACCOUNT:-${RUNTIME_SERVICE_ACCOUNT}}"
TIME_ZONE="${TIME_ZONE:-America/Mexico_City}"
CRON="${CRON:-0 6 * * *}"
TIMEOUT="${TIMEOUT:-540s}"

# Auth, IAM grants, API enablement and secret provisioning are intentionally managed separately.
gcloud functions deploy "$FUNCTION_NAME" \
  --gen2 --project "$PROJECT_ID" --region "$REGION" --runtime python312 \
  --source "$ROOT" --ignore-file "$ROOT/.gcloudignore" --entry-point ingest_health --trigger-http \
  --no-allow-unauthenticated --service-account "$RUNTIME_SERVICE_ACCOUNT" \
  --timeout "$TIMEOUT" --memory 1GiB --max-instances 1

gcloud run services add-iam-policy-binding "$FUNCTION_NAME" \
  --project "$PROJECT_ID" --region "$REGION" \
  --member="serviceAccount:${SCHEDULER_SERVICE_ACCOUNT}" \
  --role="roles/run.invoker" >/dev/null

FUNCTION_URL="$(gcloud functions describe "$FUNCTION_NAME" --gen2 --project "$PROJECT_ID" --region "$REGION" --format='value(serviceConfig.uri)')"
if gcloud scheduler jobs describe "$SCHEDULER_JOB" --project "$PROJECT_ID" --location "$REGION" >/dev/null 2>&1; then
  ACTION=update
else
  ACTION=create
fi
SCHEDULER_ARGS=(
  --project "$PROJECT_ID" --location "$REGION" --schedule "$CRON" --time-zone "$TIME_ZONE"
  --uri "$FUNCTION_URL" --http-method POST --message-body-from-file "$ROOT/params.json"
  --oidc-service-account-email "$SCHEDULER_SERVICE_ACCOUNT" --oidc-token-audience "$FUNCTION_URL"
  --attempt-deadline "$TIMEOUT" --max-retry-attempts 3 --max-retry-duration 1800s
  --min-backoff 60s --max-backoff 300s
)
if [[ "$ACTION" == create ]]; then
  gcloud scheduler jobs create http "$SCHEDULER_JOB" "${SCHEDULER_ARGS[@]}" --headers "Content-Type=application/json"
else
  gcloud scheduler jobs update http "$SCHEDULER_JOB" "${SCHEDULER_ARGS[@]}" --update-headers "Content-Type=application/json"
fi


