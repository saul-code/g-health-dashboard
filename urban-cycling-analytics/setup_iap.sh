#!/usr/bin/env bash
# Configura Identity-Aware Proxy (IAP) en el dashboard para entrar con tu cuenta de Google, sin proxy.
# Requiere una identidad con permisos de IAM (tu usuario owner). Uso:
#   ./setup_iap.sh                          # pide el client secret de forma oculta
#   ./setup_iap.sh ~/Downloads/client_secret_XXXX.json   # lo lee del JSON descargado
# El secreto nunca se imprime ni se guarda en el repo.
set -euo pipefail
PROJECT="proyecto-personal-454101"
PROJECT_NUMBER="633695431625"
REGION="us-central1"
SERVICE="urban-cycling-analytics"
USER_EMAIL="${USER_EMAIL:?Define USER_EMAIL con la cuenta de Google que tendrá acceso por IAP}"
CLIENT_ID="${IAP_CLIENT_ID:-633695431625-278ijq42ttug4ib5958tu5qovo271kak.apps.googleusercontent.com}"
IAP_AGENT="service-${PROJECT_NUMBER}@gcp-sa-iap.iam.gserviceaccount.com"

if [[ $# -ge 1 ]]; then
  CLIENT_SECRET="$(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));d=d.get("web") or d.get("installed");assert d["client_id"]==sys.argv[2],"El JSON no corresponde al CLIENT_ID";print(d["client_secret"])' "$1" "$CLIENT_ID")"
else
  read -r -s -p "Client secret del cliente OAuth de IAP: " CLIENT_SECRET; echo
fi
[[ -n "$CLIENT_SECRET" ]] || { echo "Client secret vacío." >&2; exit 1; }

echo "1/5 Habilitando la API de IAP"
gcloud services enable iap.googleapis.com --project="$PROJECT"

echo "2/5 Creando el agente de servicio de IAP y permitiéndole invocar el servicio"
gcloud beta services identity create --service=iap.googleapis.com --project="$PROJECT" >/dev/null
gcloud run services add-iam-policy-binding "$SERVICE" --region="$REGION" --project="$PROJECT" \
  --member="serviceAccount:${IAP_AGENT}" --role="roles/run.invoker" >/dev/null

echo "3/5 Activando IAP en el servicio"
gcloud run services update "$SERVICE" --region="$REGION" --project="$PROJECT" --iap

echo "4/5 Configurando el cliente OAuth propio"
SETTINGS="$(mktemp)"; trap 'rm -f "$SETTINGS"' EXIT
chmod 600 "$SETTINGS"
CLIENT_SECRET="$CLIENT_SECRET" python3 - "$SETTINGS" "$CLIENT_ID" <<'PY'
import json, os, sys
json.dump({"access_settings": {"oauth_settings": {"client_id": sys.argv[2], "client_secret": os.environ["CLIENT_SECRET"]}}}, open(sys.argv[1], "w"))
PY
gcloud iap settings set "$SETTINGS" --project="$PROJECT" --resource-type=cloud-run --region="$REGION" --service="$SERVICE" >/dev/null

echo "5/5 Dando acceso solo a ${USER_EMAIL}"
gcloud iap web add-iam-policy-binding --resource-type=cloud-run --service="$SERVICE" --region="$REGION" --project="$PROJECT" \
  --member="user:${USER_EMAIL}" --role="roles/iap.httpsResourceAccessor" >/dev/null

URL="$(gcloud run services describe "$SERVICE" --region="$REGION" --project="$PROJECT" --format='value(status.url)')"
echo "Listo. Abre ${URL} e inicia sesión con ${USER_EMAIL}."
