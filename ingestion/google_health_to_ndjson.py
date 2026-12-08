"""Convierte el export de Google Health a NDJSON particionado para gs://raw_fit_healt.

Replica el layout que ya usan `exercise/` y `sleep/`:
    <dataset>/year=YYYY/month=MM/<dataset>_YYYY-MM.ndjson

Reglas del raw:
- Nombres de campo en snake_case derivados de los encabezados del CSV; valores tal cual
  (timestamps como string, sin convertir zona horaria). Números a int/float, vacíos a null.
- `year` y `month` NO van dentro del JSON: los aporta el hive partitioning.
- La partición se toma de los primeros 7 caracteres del timestamp del registro.
- Solo se eliminan filas duplicadas exactas.

Uso:
    python ingestion/google_health_to_ndjson.py [--export-dir "Google Health"] [--out-dir ndjson_out]
"""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import re
import shutil
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ACTIVITY = "Physical Activity_GoogleData"
HEALTH_FITNESS = "Health Fitness Data_GoogleData"

# FC posterior al fin del ejercicio que se conserva, para medir recuperación.
HR_RECOVERY_WINDOW = timedelta(minutes=10)

_INT_RE = re.compile(r"^-?\d+$")
_FLOAT_RE = re.compile(r"^-?\d+\.\d*(e-?\d+)?$", re.IGNORECASE)
# Columnas que parecen número pero son identificadores: se quedan como string.
_ID_COLUMNS = {"exercise_id", "sleep_log_entry_id"}


def snake(name: str) -> str:
    return re.sub(r"[^0-9a-z]+", "_", name.strip().lower()).strip("_")


def cast(key: str, value: str | None):
    if value is None or value == "":
        return None
    if key in _ID_COLUMNS:
        return value
    if _INT_RE.match(value):
        return int(value)
    if _FLOAT_RE.match(value):
        return float(value)
    if value in ("true", "false"):
        return value == "true"
    return value


def read_csv_rows(paths: list[Path]):
    for path in paths:
        with path.open(newline="") as fh:
            reader = csv.reader(fh)
            header = [snake(h) for h in next(reader)]
            for row in reader:
                # Algunos exports traen columnas extra vacías al final; se ignoran.
                yield {k: cast(k, v) for k, v in zip(header, row)}


class PartitionWriter:
    """Acumula registros por (year, month) y los escribe al cerrar, sin duplicados exactos."""

    def __init__(self, out_dir: Path, dataset: str):
        self.out_dir = out_dir
        self.dataset = dataset
        self.rows: dict[str, dict[str, None]] = defaultdict(dict)

    def add(self, record: dict, ts: str) -> None:
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        self.rows[ts[:7]][line] = None

    def close(self) -> int:
        total = 0
        for ym, lines in sorted(self.rows.items()):
            year, month = ym.split("-")
            path = self.out_dir / self.dataset / f"year={year}" / f"month={month}" / f"{self.dataset}_{ym}.ndjson"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(lines) + "\n")
            total += len(lines)
        print(f"{self.dataset}: {total} registros en {len(self.rows)} particiones")
        return total


def simple_dataset(out_dir: Path, dataset: str, paths: list[Path], ts_field: str = "timestamp") -> None:
    writer = PartitionWriter(out_dir, dataset)
    for record in read_csv_rows(paths):
        writer.add(record, str(record[ts_field]))
    writer.close()


def heart_rate_zones(out_dir: Path, path: Path) -> None:
    """`heart_rate_zone` viene como pseudo-JSON sin comillas en el tipo; se vuelve un array real."""
    writer = PartitionWriter(out_dir, "daily_heart_rate_zones")
    zone_re = re.compile(
        r'"heart_rate_zone_type":\s*(\w+),\s*"min_heart_rate_bpm":\s*(\d+),\s*"max_heart_rate_bpm":\s*(\d+)'
    )
    for record in read_csv_rows([path]):
        zones = [
            {"zone_type": t, "min_bpm": int(lo), "max_bpm": int(hi)}
            for t, lo, hi in zone_re.findall(str(record["heart_rate_zone"]))
        ]
        writer.add({"timestamp": record["timestamp"], "zones": zones, "data_source": record["data_source"]}, record["timestamp"])
    writer.close()


def _parse_utc(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def exercise_windows(user_exercises: Path) -> list[tuple[datetime, datetime, str]]:
    windows = []
    for r in read_csv_rows([user_exercises]):
        if r.get("exercise_start") and r.get("exercise_end"):
            windows.append((_parse_utc(r["exercise_start"]), _parse_utc(r["exercise_end"]) + HR_RECOVERY_WINDOW, r["exercise_id"]))
    return sorted(windows)


def heart_rate_exercise(out_dir: Path, paths: list[Path], windows: list[tuple[datetime, datetime, str]]) -> None:
    """FC por segundo solo dentro de ventanas de ejercicio (+ recuperación), con su exercise_id."""
    writer = PartitionWriter(out_dir, "heart_rate_exercise")
    starts = [w[0] for w in windows]
    for record in read_csv_rows(paths):
        ts = _parse_utc(record["timestamp"])
        i = bisect.bisect_right(starts, ts) - 1
        # Se revisan las ventanas previas por si dos ejercicios se solapan.
        while i >= 0 and ts - starts[i] < timedelta(hours=12):
            start, end, exercise_id = windows[i]
            if start <= ts <= end:
                writer.add({**record, "exercise_id": exercise_id}, record["timestamp"])
                break
            i -= 1
    writer.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--export-dir", type=Path, default=ROOT / "Google Health")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "ndjson_out")
    args = parser.parse_args()

    act = args.export_dir / ACTIVITY
    hf = args.export_dir / HEALTH_FITNESS
    out = args.out_dir
    if out.exists():
        shutil.rmtree(out)

    # Recuperación diaria
    simple_dataset(out, "daily_readiness", [act / "daily_readiness.csv"])
    simple_dataset(out, "daily_hrv", [act / "daily_heart_rate_variability.csv"])
    simple_dataset(out, "daily_resting_heart_rate", [act / "daily_resting_heart_rate.csv"])
    simple_dataset(out, "daily_respiratory_rate", [act / "daily_respiratory_rate.csv"])
    simple_dataset(out, "daily_spo2", [act / "daily_oxygen_saturation.csv"])
    simple_dataset(out, "sleep_score", [args.export_dir / "Sleep Score" / "sleep_score.csv"])

    # Carga de entrenamiento y zonas
    simple_dataset(out, "cardio_acwr", [act / "cardio_acute_chronic_workload_ratio.csv"])
    simple_dataset(out, "cardio_load", sorted(act.glob("cardio_load_2*.csv")))
    heart_rate_zones(out, act / "daily_heart_rate_zones.csv")

    # Detalle por ejercicio
    user_exercises = next(hf.glob("UserExercises_*.csv"))
    simple_dataset(out, "exercise_details", [user_exercises], ts_field="exercise_start")
    simple_dataset(out, "gps_location", sorted(act.glob("gps_location_2*.csv")))
    simple_dataset(out, "live_pace", sorted(act.glob("live_pace_2*.csv")))
    heart_rate_exercise(out, sorted(act.glob("heart_rate_2*.csv")), exercise_windows(user_exercises))


if __name__ == "__main__":
    main()
