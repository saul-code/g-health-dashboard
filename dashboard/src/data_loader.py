"""Carga de datos con una sola consulta a BigQuery y caché en memoria por instancia.

Seguridad:
- Nunca se embebe una llave en el código: el cliente usa Application Default Credentials (ADC).
  En local, ADC = GOOGLE_APPLICATION_CREDENTIALS inyectada en la línea del comando.
  En Cloud Functions/Run, ADC = la cuenta de servicio adjunta al servicio (sin archivo JSON).
- El nombre de la tabla se valida con una expresión estricta antes de interpolarlo en SQL.
- La consulta solo proyecta las seis columnas permitidas (allowlist) y tiene tope de bytes facturados.
"""
import os
import re
import threading
import time
from pathlib import Path

import pandas as pd

from .preprocessing import clean_raw, clean_snapshot
from .privacy import PUBLIC_FIELDS, SNAPSHOT_MARKER

DEFAULT_TABLE = "proyecto-personal-454101.silver.exercise_cycling"
_TABLE_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]\.[A-Za-z0-9_]{1,1024}\.[A-Za-z0-9_]{1,1024}$")
MAX_BYTES_BILLED = 100 * 1024 * 1024  # 100 MB: la tabla pesa ~70 KB; cualquier exceso indica un error.

_lock = threading.Lock()
_cache = {"key": None, "value": None, "loaded_at": 0.0}


def bq_table():
    table = os.getenv("DASHBOARD_BQ_TABLE", DEFAULT_TABLE)
    if not _TABLE_RE.match(table):
        raise ValueError("DASHBOARD_BQ_TABLE debe tener el formato proyecto.dataset.tabla")
    return table


def bq_sql(table):
    return f"""
SELECT start_date_local AS ride_day, time_of_day, distance_km, active_duration_min, duration_min, avg_heart_rate
FROM `{table}`
WHERE LOWER(TRIM(tracking_mode)) = 'manual'
QUALIFY exercise_log_id IS NULL
     OR ROW_NUMBER() OVER (PARTITION BY exercise_log_id ORDER BY loaded_at DESC) = 1"""


def _query_bigquery():
    from google.cloud import bigquery

    table = bq_table()
    client = bigquery.Client(project=table.split(".")[0])
    config = bigquery.QueryJobConfig(
        use_query_cache=True,
        maximum_bytes_billed=MAX_BYTES_BILLED,
        labels={"app": "urban-cycling-analytics"},
    )
    rows = client.query(bq_sql(table), job_config=config).result()
    frame = pd.DataFrame.from_records([dict(r.items()) for r in rows], columns=PUBLIC_FIELDS)
    return clean_snapshot(frame, SNAPSHOT_MARKER), "bigquery", pd.Timestamp.now(tz="America/Mexico_City").strftime("%Y-%m-%d %H:%M")


def load_data():
    """Lee la fuente sin caché. Usa get_data() desde la app."""
    source = os.getenv("DASHBOARD_SOURCE", "demo").lower()
    if source == "demo":
        from .demo import demo_frame
        return clean_raw(demo_frame()), "demo", ""
    if source == "csv":
        p = os.getenv("DASHBOARD_CSV_PATH")
        if not p:
            raise ValueError("DASHBOARD_CSV_PATH is required for csv source")
        return clean_raw(pd.read_csv(p)), "csv", ""
    if source == "snapshot":
        p = os.getenv("DASHBOARD_SNAPSHOT_PATH", str(Path(__file__).parents[1] / "data" / "snapshot.csv"))
        marker_path = Path(p).with_suffix(".marker")
        date_path = Path(p).with_suffix(".date")
        if not marker_path.exists():
            raise ValueError("Snapshot provenance marker missing")
        if not date_path.exists():
            raise ValueError("Snapshot update date missing")
        return clean_snapshot(pd.read_csv(p), marker_path.read_text().strip()), "snapshot", date_path.read_text().strip()
    if source == "bigquery":
        return _query_bigquery()
    raise ValueError("DASHBOARD_SOURCE must be demo, csv, bigquery, or snapshot")


def cache_ttl():
    return max(0, int(os.getenv("DASHBOARD_CACHE_TTL_SECONDS", "21600")))  # 6 h por defecto


def get_data(force=False):
    """Devuelve (frame, source, updated) desde caché; consulta la fuente solo si expiró el TTL.

    El lock evita que varias peticiones simultáneas en frío disparen varias consultas.
    Se devuelve una copia para que ningún callback mute el caché compartido.
    """
    key = (os.getenv("DASHBOARD_SOURCE", "demo").lower(), os.getenv("DASHBOARD_BQ_TABLE", DEFAULT_TABLE),
           os.getenv("DASHBOARD_CSV_PATH"), os.getenv("DASHBOARD_SNAPSHOT_PATH"))
    with _lock:
        fresh = _cache["key"] == key and (time.monotonic() - _cache["loaded_at"]) < cache_ttl()
        if force or not fresh or _cache["value"] is None:
            _cache.update(key=key, value=load_data(), loaded_at=time.monotonic())
        frame, source, updated = _cache["value"]
    return frame.copy(), source, updated


def clear_cache():
    with _lock:
        _cache.update(key=None, value=None, loaded_at=0.0)
