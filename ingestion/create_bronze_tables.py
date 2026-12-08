"""Crea tablas externas bronze.raw_<dataset> en BigQuery a partir de los NDJSON
en gs://raw_fit_healt/<dataset>/, infiriendo el esquema desde las copias locales
en ndjson_out/<dataset>/**/*.ndjson.

Uso:
  GOOGLE_APPLICATION_CREDENTIALS="..." \
    .venv/bin/python ingestion/create_bronze_tables.py [--dry-run] [--replace]

- Sin flags: crea las tablas externas si no existen (exists_ok=True).
- --dry-run: solo infiere e imprime los esquemas (no toca BigQuery).
- --replace: borra y recrea cada tabla externa.

El esquema inferido de cada dataset se guarda en ingestion/schemas/<dataset>.json
en formato de la API de BigQuery.
"""

import argparse
import json
import pathlib

from google.cloud import bigquery
from google.cloud.exceptions import Forbidden

PROJECT = "proyecto-personal-454101"
DATASET_ID = "bronze"
BUCKET = "gs://raw_fit_healt"

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
NDJSON_ROOT = REPO_ROOT / "ndjson_out"
SCHEMAS_DIR = REPO_ROOT / "ingestion" / "schemas"

DATASETS = [
    "daily_readiness",
    "daily_hrv",
    "daily_resting_heart_rate",
    "daily_respiratory_rate",
    "daily_spo2",
    "sleep_score",
    "cardio_acwr",
    "cardio_load",
    "daily_heart_rate_zones",
    "exercise_details",
    "gps_location",
    "live_pace",
    "heart_rate_exercise",
]


def _bq_type_for_python_type(py_type):
    if py_type is bool:
        return "BOOLEAN"
    if py_type is int:
        return "INTEGER"
    if py_type is float:
        return "FLOAT"
    return "STRING"


def _merge_scalar_types(types_seen):
    """Dado un set de tipos Python vistos para un campo escalar, decide el tipo BQ."""
    types_seen = types_seen - {type(None)}
    if not types_seen:
        return "STRING"  # solo-null
    if types_seen == {bool}:
        return "BOOLEAN"
    if types_seen <= {int, float} and types_seen:
        # int -> INTEGER, float -> FLOAT, int+float -> FLOAT
        if types_seen == {int}:
            return "INTEGER"
        return "FLOAT"
    return "STRING"


class FieldInfo:
    """Acumula información de un campo mientras se escanea el NDJSON."""

    def __init__(self):
        self.order = None  # posición global de primera aparición
        self.scalar_types = set()
        self.is_record = False
        self.is_repeated = False
        self.children = {}  # nombre -> FieldInfo (para RECORD)
        self.any_seen = False  # si alguna vez tuvo valor no-null


_GLOBAL_COUNTER = {"n": 0}


def _next_order():
    _GLOBAL_COUNTER["n"] += 1
    return _GLOBAL_COUNTER["n"]


def _observe(fields: dict, key, value):
    info = fields.get(key)
    if info is None:
        info = FieldInfo()
        info.order = _next_order()
        fields[key] = info

    if value is None:
        return

    info.any_seen = True

    if isinstance(value, dict):
        info.is_record = True
        for k, v in value.items():
            _observe(info.children, k, v)
    elif isinstance(value, list):
        info.is_record = True
        info.is_repeated = True
        for item in value:
            if isinstance(item, dict):
                for k, v in item.items():
                    _observe(info.children, k, v)
            else:
                # lista de escalares: no contemplado en el plan (solo
                # daily_heart_rate_zones.zones es lista de objetos), pero por
                # robustez lo tratamos como campo escalar repetido "value".
                info.scalar_types.add(type(item))
    else:
        info.scalar_types.add(type(value))


def _fields_to_schema(fields: dict):
    ordered = sorted(fields.items(), key=lambda kv: kv[1].order)
    schema = []
    for name, info in ordered:
        if info.is_record:
            mode = "REPEATED" if info.is_repeated else "NULLABLE"
            sub_schema = _fields_to_schema(info.children)
            schema.append(
                bigquery.SchemaField(name, "RECORD", mode=mode, fields=sub_schema)
            )
        else:
            bq_type = _merge_scalar_types(info.scalar_types)
            schema.append(bigquery.SchemaField(name, bq_type, mode="NULLABLE"))
    return schema


def infer_schema(dataset: str):
    """Escanea ndjson_out/<dataset>/**/*.ndjson y devuelve una lista de
    bigquery.SchemaField en orden de primera aparición."""
    dataset_dir = NDJSON_ROOT / dataset
    files = sorted(dataset_dir.glob("**/*.ndjson"))
    if not files:
        raise FileNotFoundError(f"No se encontraron NDJSON en {dataset_dir}")

    fields = {}
    for f in files:
        with f.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                for k, v in obj.items():
                    _observe(fields, k, v)

    return _fields_to_schema(fields)


def schema_field_to_dict(field: bigquery.SchemaField):
    d = {
        "name": field.name,
        "type": field.field_type,
        "mode": field.mode,
    }
    if field.field_type == "RECORD":
        d["fields"] = [schema_field_to_dict(f) for f in field.fields]
    return d


def save_schema(dataset: str, schema):
    SCHEMAS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = SCHEMAS_DIR / f"{dataset}.json"
    with out_path.open("w", encoding="utf-8") as fh:
        json.dump([schema_field_to_dict(f) for f in schema], fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return out_path


def print_schema(dataset: str, schema):
    print(f"\n=== {dataset} ({len(schema)} columnas) ===")
    for f in schema:
        if f.field_type == "RECORD":
            sub = ", ".join(f"{sf.name}:{sf.field_type}" for sf in f.fields)
            print(f"  {f.name}: {f.field_type} {f.mode} [{sub}]")
        else:
            print(f"  {f.name}: {f.field_type} {f.mode}")


def build_external_table(dataset: str, schema):
    table_ref = bigquery.TableReference(
        bigquery.DatasetReference(PROJECT, DATASET_ID), f"raw_{dataset}"
    )
    table = bigquery.Table(table_ref, schema=schema)

    external_config = bigquery.ExternalConfig("NEWLINE_DELIMITED_JSON")
    external_config.source_uris = [f"{BUCKET}/{dataset}/*"]
    external_config.ignore_unknown_values = True

    hive_options = bigquery.HivePartitioningOptions()
    hive_options.mode = "CUSTOM"
    hive_options.source_uri_prefix = f"{BUCKET}/{dataset}/{{year:INTEGER}}/{{month:STRING}}"
    external_config.hive_partitioning = hive_options

    table.external_data_configuration = external_config
    return table


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()

    schemas = {}
    for dataset in DATASETS:
        schema = infer_schema(dataset)
        schemas[dataset] = schema
        print_schema(dataset, schema)
        path = save_schema(dataset, schema)
        print(f"  esquema guardado en {path}")

    if args.dry_run:
        print("\n--dry-run: no se creó ninguna tabla en BigQuery.")
        return

    client = bigquery.Client(project=PROJECT)

    for dataset in DATASETS:
        schema = schemas[dataset]
        table = build_external_table(dataset, schema)
        try:
            if args.replace:
                client.delete_table(table.reference, not_found_ok=True)
                client.create_table(table)
            else:
                client.create_table(table, exists_ok=True)
            print(f"OK: bronze.raw_{dataset} creada/existente.")
        except Forbidden as e:
            print(f"403 FORBIDDEN creando bronze.raw_{dataset}: {e}")
            print("Deteniendo creación de tablas. Aplicar Plan B (ver plan).")
            raise

    print("\nVerificando tablas creadas...")
    for dataset in DATASETS:
        table_id = f"{PROJECT}.{DATASET_ID}.raw_{dataset}"
        t = client.get_table(table_id)
        print(f"get_table OK: {table_id} ({len(t.schema)} columnas, tipo={t.table_type})")
        try:
            rows = list(client.list_rows(t, max_results=3))
            print(f"  list_rows OK: {len(rows)} filas de muestra")
        except Exception as e:
            print(f"  list_rows FALLÓ (tabla externa): {e}")


if __name__ == "__main__":
    main()
