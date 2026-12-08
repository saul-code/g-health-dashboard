"""Reauthorize Google Health with location access and update its OAuth secret.

Run locally with explicit GOOGLE_APPLICATION_CREDENTIALS. Opens Google's consent
screen; no tokens or client secrets are printed or written to local files.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

SCOPES = [
    "https://www.googleapis.com/auth/googlehealth.activity_and_fitness.readonly",
    "https://www.googleapis.com/auth/googlehealth.health_metrics_and_measurements.readonly",
    "https://www.googleapis.com/auth/googlehealth.sleep.readonly",
    "https://www.googleapis.com/auth/googlehealth.location.readonly",
]


def authorized_payload(current, credentials, granted):
    if isinstance(granted, str): granted = granted.split()
    previous = current.get("scopes") or []
    if isinstance(previous, str): previous = previous.split()
    if not granted or not (set(SCOPES) | set(previous)).issubset(set(granted)):
        raise ValueError("Google did not grant all required scopes; the existing secret was not changed.")
    if credentials.client_id != current["client_id"] or credentials.client_secret != current["client_secret"]:
        raise ValueError("OAuth client differs from the existing secret; the secret was not changed.")
    if not credentials.refresh_token:
        raise ValueError("Google returned no refresh token; the existing secret was not changed.")
    return {**current, "refresh_token": credentials.refresh_token,
            "token_uri": credentials.token_uri, "scopes": sorted(set(granted))}


def client_configuration(raw):
    if "web" in raw or "installed" in raw: return raw
    required = ("client_id", "client_secret", "auth_uri", "token_uri")
    if not all(isinstance(raw.get(k), str) and raw[k] for k in required):
        raise ValueError("OAuth client file is missing required configuration fields.")
    return {"web": raw}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="proyecto-personal-454101")
    parser.add_argument("--secret", default="health-api-oauth")
    parser.add_argument("--client-file", type=Path,
                        default=Path(__file__).resolve().parents[1] / ".secrets/g-healt-creds.json")
    args = parser.parse_args()
    if not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
        parser.error("Set GOOGLE_APPLICATION_CREDENTIALS for this command.")
    from google.cloud import secretmanager
    from google_auth_oauthlib.flow import InstalledAppFlow

    manager = secretmanager.SecretManagerServiceClient()
    parent = f"projects/{args.project}/secrets/{args.secret}"
    current = json.loads(manager.access_secret_version(request={"name": parent + "/versions/latest"}).payload.data)
    try: config = client_configuration(json.loads(args.client_file.read_text()))
    except ValueError as exc: parser.error(str(exc))
    settings = config.get("installed") or config.get("web") or {}
    if settings.get("client_id") != current.get("client_id") or settings.get("client_secret") != current.get("client_secret"):
        parser.error("Client file must match the OAuth client in the existing secret.")
    # Request existing recorded scopes too, so unrelated granted access is retained.
    previous_scopes = current.get("scopes") or []
    if isinstance(previous_scopes, str): previous_scopes = previous_scopes.split()
    requested = sorted(set(SCOPES) | set(previous_scopes))
    flow = InstalledAppFlow.from_client_config(config, scopes=requested)
    print("Select your Google Health account and grant location access in the browser.", flush=True)
    credentials = flow.run_local_server(host="localhost", port=8080,
        redirect_uri_trailing_slash=True, access_type="offline", prompt="consent",
        include_granted_scopes="true", timeout_seconds=300,
        authorization_prompt_message="Opening Google consent in your browser…",
        success_message="Authorization received. You can close this tab.")
    granted = flow.oauth2session.token.get("scope") or credentials.granted_scopes
    try: payload = authorized_payload(current, credentials, granted)
    except ValueError as exc: parser.error(str(exc))
    version = manager.add_secret_version(request={"parent": parent,
        "payload": {"data": json.dumps(payload).encode()}})
    print(f"Authorization saved to {version.name}. Tokens were not printed.")


if __name__ == "__main__":
    main()
