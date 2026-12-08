"""Field allowlists for runtime-safe cycling data."""
PUBLIC_FIELDS = ["ride_day", "time_of_day", "distance_km", "active_duration_min", "duration_min", "avg_heart_rate"]
SNAPSHOT_MARKER = "urban-cycling-analytics-sanitized-v1"
SENSITIVE_TOKENS = ("id", "timestamp", "utc", "local", "gps", "coord", "route", "lat", "lon", "start_at", "loaded_at")

def public_frame(frame):
    return frame.loc[:, [c for c in PUBLIC_FIELDS if c in frame.columns]].copy()
