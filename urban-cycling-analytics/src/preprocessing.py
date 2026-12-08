import pandas as pd
from .privacy import PUBLIC_FIELDS, SNAPSHOT_MARKER

TIME_ORDER = ["Madrugada", "Mañana", "Tarde", "Noche", "Sin clasificar"]

def clean_raw(frame):
    if "tracking_mode" not in frame:
        raise ValueError("Raw input must include tracking_mode")
    data = frame.copy()
    data = data[data.tracking_mode.fillna("").astype(str).str.strip().str.casefold().eq("manual")]
    if "exercise_log_id" in data:
        if "loaded_at" in data:
            data = data.sort_values("loaded_at", ascending=False, na_position="last")
        valid = data.exercise_log_id.notna()
        data = pd.concat([data.loc[valid].drop_duplicates("exercise_log_id"), data.loc[~valid]])
    rename = {"start_date_local":"ride_day"}
    data = data.rename(columns=rename)
    required = ["ride_day", "time_of_day", "distance_km", "active_duration_min", "duration_min", "avg_heart_rate"]
    for c in required:
        if c not in data: data[c] = pd.NA
    data["ride_day"] = pd.to_datetime(data.ride_day, errors="coerce").dt.strftime("%Y-%m-%d")
    for c in ["distance_km", "active_duration_min", "duration_min", "avg_heart_rate"]:
        data[c] = pd.to_numeric(data[c], errors="coerce")
    data["time_of_day"] = data.time_of_day.fillna("Sin clasificar").astype(str).str.strip().replace("", "Sin clasificar")
    return data[required].dropna(subset=["ride_day"]).reset_index(drop=True)

def clean_snapshot(frame, marker):
    if marker != SNAPSHOT_MARKER or list(frame.columns) != PUBLIC_FIELDS:
        raise ValueError("Snapshot marker or whitelist schema is invalid")
    data = frame.copy()
    data["ride_day"] = pd.to_datetime(data.ride_day, errors="coerce").dt.strftime("%Y-%m-%d")
    for c in ["distance_km", "active_duration_min", "duration_min", "avg_heart_rate"]: data[c] = pd.to_numeric(data[c], errors="coerce")
    return data.dropna(subset=["ride_day"]).reset_index(drop=True)
