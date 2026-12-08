"""Google Health API v4 to the existing raw_fit_healt BigQuery bronze layout."""
from __future__ import annotations

import json
import math
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import functions_framework
import requests
from google.cloud import secretmanager, storage
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import AuthorizedSession

API = "https://health.googleapis.com/v4/users/me/dataTypes/{}/dataPoints"
API_TYPES = {
    "daily_hrv": "daily-heart-rate-variability",
    "daily_resting_heart_rate": "daily-resting-heart-rate",
    "daily_respiratory_rate": "daily-respiratory-rate",
    "daily_spo2": "daily-oxygen-saturation",
    "daily_heart_rate_zones": "daily-heart-rate-zones",
    "exercise": "exercise", "sleep": "sleep", "heart_rate": "heart-rate", "activity_level": "activity-level",
}
MAX_PAGES = 1000
MAX_RETRIES = 3
DAILY_TYPES = {
    "daily_hrv": ("dailyHeartRateVariability", "daily_heart_rate_variability.date"),
    "daily_resting_heart_rate": ("dailyRestingHeartRate", "daily_resting_heart_rate.date"),
    "daily_respiratory_rate": ("dailyRespiratoryRate", "daily_respiratory_rate.date"),
    "daily_spo2": ("dailyOxygenSaturation", "daily_oxygen_saturation.date"),
    "daily_heart_rate_zones": ("dailyHeartRateZones", "daily_heart_rate_zones.date"),
}
UNSUPPORTED = sorted({"cardio_acwr", "cardio_load", "daily_readiness", "live_pace", "sleep_score"})
SUPPORTED = set(DAILY_TYPES) | {"exercise", "exercise_details", "heart_rate_exercise", "gps_location", "sleep"} | set(UNSUPPORTED)
INT64_MIN, INT64_MAX = -(2**63), 2**63 - 1


class IngestionError(Exception):
    """Expected operational failure; HTTP handler returns a retryable status."""


def _date(value: Any, name: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"request.{name} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"request.{name} must be a valid date") from exc


def normalize_request(body: Any, schedule_time: str | None = None) -> dict[str, Any]:
    if not isinstance(body, dict) or set(body) - {"gcp", "request"}:
        raise ValueError("body must be an object containing only gcp and request")
    gcp = body.get("gcp")
    if not isinstance(gcp, dict) or set(gcp) - {"project_id", "secret_id", "bucket_name", "prefix"} or not all(isinstance(gcp.get(k), str) and gcp[k] for k in ("project_id", "secret_id", "bucket_name")):
        raise ValueError("gcp.project_id, secret_id and bucket_name are required strings")
    prefix = gcp.get("prefix", "")
    if not isinstance(prefix, str) or prefix.strip("/") or ".." in prefix.split("/"):
        raise ValueError("gcp.prefix must be empty to preserve bronze wildcard visibility")
    req = body.get("request", {})
    allowed = {"start_date", "end_date", "lookback_days", "timezone", "datasets", "dry_run"}
    if not isinstance(req, dict) or set(req) - allowed:
        raise ValueError("request has unsupported keys")
    tzname = req.get("timezone", "America/Mexico_City")
    if not isinstance(tzname, str):
        raise ValueError("request.timezone must be a string")
    try:
        zone = ZoneInfo(tzname)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("request.timezone is unknown") from exc
    lookback = req.get("lookback_days", 7)
    if isinstance(lookback, bool) or not isinstance(lookback, int) or not 1 <= lookback <= 90:
        raise ValueError("request.lookback_days must be an integer from 1 to 90")
    dry = req.get("dry_run", False)
    if not isinstance(dry, bool):
        raise ValueError("request.dry_run must be boolean")
    datasets = req.get("datasets", sorted(SUPPORTED))
    if not isinstance(datasets, list) or not datasets or any(not isinstance(x, str) or x not in SUPPORTED for x in datasets):
        raise ValueError("request.datasets must be a non-empty list of supported dataset names")
    datasets = sorted(set(datasets))
    now = datetime.now(timezone.utc)
    if schedule_time:
        try:
            now = datetime.fromisoformat(schedule_time.replace("Z", "+00:00"))
            if now.tzinfo is None:
                raise ValueError
        except ValueError as exc:
            raise ValueError("X-CloudScheduler-ScheduleTime must be an RFC3339 timestamp") from exc
    local_day = now.astimezone(zone).date()
    default_end = local_day + timedelta(days=1)
    end = _date(req["end_date"], "end_date") if "end_date" in req else default_end
    start = _date(req["start_date"], "start_date") if "start_date" in req else end - timedelta(days=lookback)
    if start >= end or (end - start).days > 91:
        raise ValueError("date range must be positive and no longer than 91 days")
    gcp_out = {k: gcp[k] for k in ("project_id", "secret_id", "bucket_name")}
    gcp_out["prefix"] = ""
    return {"gcp": gcp_out, "request": {"start_date": start, "end_date": end, "timezone": tzname,
            "datasets": datasets, "dry_run": dry, "lookback_days": lookback}}


def parse_dt(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp missing")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timestamp must include an offset")
    return dt


def utc_z(value: str) -> str:
    return parse_dt(value).astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def integer(value: Any, *, exact: bool = False) -> int | None:
    if value is None: return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("expected finite numeric value")
    if isinstance(value, int):
        v = value
    elif exact and isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value):
        v = int(value)
    else:
        try: numeric = float(value)
        except (ValueError, TypeError) as exc: raise ValueError("expected finite numeric value") from exc
        if not math.isfinite(numeric): raise ValueError("expected finite numeric value")
        v = int(numeric) if exact else int(round(numeric))
        if exact and numeric != v: raise ValueError("expected exact integer")
    if not INT64_MIN <= v <= INT64_MAX: raise ValueError("integer outside INT64 range")
    return v


def number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("expected finite number")
    try: result = float(value)
    except (ValueError, TypeError) as exc: raise ValueError("expected finite number") from exc
    if not math.isfinite(result): raise ValueError("expected finite number")
    return result


def unwrap_datapoint(record: dict, field: str) -> dict:
    payload = record.get(field)
    if not isinstance(payload, dict):
        raise ValueError(f"DataPoint has no {field} payload")
    merged = dict(payload)
    for key in ("name", "id", "dataSource"):
        if key in record: merged[key] = record[key]
    return merged


def date_value(record: dict) -> str:
    d = record.get("date") or {}
    try:
        return date(int(d["year"]), int(d["month"]), int(d["day"])).isoformat()
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("daily record has invalid date") from exc


def source(record: dict) -> str | None:
    src = record.get("dataSource")
    return json.dumps(src, sort_keys=True, separators=(",", ":"), ensure_ascii=False) if src is not None else None


def map_daily(dataset: str, rec: dict) -> dict:
    api_field = DAILY_TYPES[dataset][0]
    v = unwrap_datapoint(rec, api_field)
    day = date_value(v)
    out: dict[str, Any] = {"timestamp": day + "T00:00:00Z", "data_source": source(v)}
    if dataset == "daily_hrv":
        out.update(average_heart_rate_variability_milliseconds=number(v.get("averageHeartRateVariabilityMilliseconds")),
          non_rem_heart_rate_beats_per_minute=number(v.get("nonRemHeartRateBeatsPerMinute")), entropy=number(v.get("entropy")),
          deep_sleep_root_mean_square_of_successive_differences_milliseconds=number(v.get("deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds")))
    elif dataset == "daily_resting_heart_rate":
        out["beats_per_minute"] = number(v.get("beatsPerMinute"))
    elif dataset == "daily_respiratory_rate":
        out["breaths_per_minute"] = number(v.get("breathsPerMinute"))
    elif dataset == "daily_spo2":
        for api, col in (("averagePercentage", "average_percentage"), ("lowerBoundPercentage", "lower_bound_percentage"), ("upperBoundPercentage", "upper_bound_percentage"), ("baselinePercentage", "baseline_percentage"), ("standardDeviationPercentage", "standard_deviation_percentage")):
            out[col] = number(v.get(api))
    else:
        zones = []
        for z in v.get("heartRateZones", []):
            zones.append({"zone_type": z.get("heartRateZoneType"), "min_bpm": integer(z.get("minBeatsPerMinute"), exact=True), "max_bpm": integer(z.get("maxBeatsPerMinute"))})
        out["zones"] = zones
    return out


def _offset_seconds(value: str | None) -> float | None:
    if value is None: return None
    if not isinstance(value, str) or not value.endswith("s"):
        raise ValueError("UTC offset must be a duration in seconds")
    return float(value[:-1])


def _local_dt(value: str, offset: str | None = None) -> datetime:
    dt = parse_dt(value)
    seconds = _offset_seconds(offset)
    if seconds is not None:
        return dt.astimezone(timezone.utc) + timedelta(seconds=seconds)
    return dt.astimezone(dt.tzinfo)


def _fmt_local_millis(value: str, offset: str | None = None) -> str:
    local = _local_dt(value, offset)
    return local.strftime("%Y-%m-%dT%H:%M:%S.") + f"{local.microsecond // 1000:03d}"


def _sleep_numeric_id(point: dict, rec: dict) -> int | None:
    external = (rec.get("metadata") or {}).get("externalId")
    for value in (external, _session_id(rec)):
        if isinstance(value, bool): continue
        if isinstance(value, (str, int)) and re.fullmatch(r"[+-]?\d+", str(value)):
            return integer(value, exact=True)
    return None


def _session_id(rec: dict) -> str | None:
    name = rec.get("name", "")
    suffix = name.rsplit("/", 1)[-1] if name else None
    return str(suffix) if suffix else None


def _exercise_details(rec: dict, eid: str, start: str, end: str) -> dict:
    m = rec.get("metricsSummary", {}) or {}
    distance_mm = number(m.get("distanceMillimeters"))
    speed_mm_s = number(m.get("averageSpeedMillimetersPerSecond"))
    meta = rec.get("exerciseMetadata", {}) or {}
    pool_mm = integer(meta.get("poolLengthMillimeters"), exact=True)
    offset = _utc_offset_hhmm(rec.get("interval", {}).get("startUtcOffset"))
    return {"exercise_id": eid, "exercise_start": start, "exercise_end": end,
      "utc_offset": offset, "exercise_created": rec.get("createTime"), "exercise_last_updated": rec.get("updateTime"),
      "activity_name": rec.get("displayName"), "log_type": {"tracker": "TRACKER", "auto_detected": "AUTO_DETECTED"}.get(_recording_mode(rec)),
      "pool_length": pool_mm, "pool_length_unit": "Millimeter" if pool_mm is not None else None,
      "intervals": json.dumps(rec.get("splits", []), sort_keys=True, separators=(",", ":")) if rec.get("splits") else None,
      "distance_units": "millimeter" if distance_mm is not None else None,
      "tracker_total_calories": integer(m.get("caloriesKcal")),
      "tracker_total_steps": integer(m.get("steps"), exact=True), "tracker_total_distance_mm": integer(distance_mm),
      "tracker_total_altitude_mm": integer(m.get("elevationGainMillimeters")),
      "tracker_avg_heart_rate": integer(m.get("averageHeartRateBeatsPerMinute"), exact=True), "tracker_peak_heart_rate": None,
      "tracker_avg_pace_mm_per_second": integer(1000 / number(m["averagePaceSecondsPerMeter"])) if m.get("averagePaceSecondsPerMeter") else None,
      "tracker_avg_speed_mm_per_second": integer(speed_mm_s), "tracker_peak_speed_mm_per_second": None,
      "tracker_auto_stride_run_mm": None, "tracker_auto_stride_walk_mm": None,
      "tracker_swim_lengths": integer(m.get("totalSwimLengths")), "tracker_pool_length": pool_mm,
      "tracker_pool_length_unit": "Millimeter" if pool_mm is not None else None, "tracker_cardio_load": None,
      "manually_logged_total_calories": None, "manually_logged_total_steps": None, "manually_logged_total_distance_mm": None,
      "manually_logged_pool_length": None, "manually_logged_pool_length_unit": None, "events": None,
      "activity_type_probabilities": None, "autodetected_confirmed": None, "autodetected_start_timestamp": None,
      "autodetected_end_timestamp": None, "autodetected_utc_offset": None, "autodetected_activity_name": None,
      "autodetected_sensor_based_activity_name": None, "deletion_reason": None, "activity_label": None,
      "suggested_start_timestamp": None, "suggested_end_timestamp": None, "reconciliation_status": None, "location_metadata": None}


def duration_millis(value: Any) -> int | None:
    if value is None: return None
    if isinstance(value, str) and value.endswith("s"): value = value[:-1]
    seconds = number(value)
    return integer(seconds * 1000) if seconds is not None else None


def duration_seconds(value: Any) -> int | None:
    if value is None: return None
    if isinstance(value, str) and value.endswith("s"): value = value[:-1]
    return integer(value)


def _utc_offset_hhmm(value: str | None) -> str | None:
    seconds = _offset_seconds(value)
    if seconds is None: return None
    total_minutes = int(round(abs(seconds) / 60))
    return f"{'-' if seconds < 0 else '+'}{total_minutes // 60:02d}:{total_minutes % 60:02d}"


def _recording_mode(rec: dict) -> str | None:
    method = (rec.get("dataSource") or {}).get("recordingMethod")
    return {"ACTIVELY_MEASURED": "tracker", "PASSIVELY_MEASURED": "auto_detected"}.get(method)


def map_exercise(point: dict) -> tuple[dict, dict, str, str]:
    rec = unwrap_datapoint(point, "exercise")
    interval = rec.get("interval") or {}
    start, end = utc_z(interval.get("startTime")), utc_z(interval.get("endTime"))
    start_dt, end_dt = parse_dt(start), parse_dt(end)
    if end_dt < start_dt: raise ValueError("exercise end precedes start")
    eid = _session_id(rec)
    if not eid: raise ValueError("exercise has no stable API id")
    m = rec.get("metricsSummary", {}) or {}
    distance_mm = number(m.get("distanceMillimeters"))
    distance_m = distance_mm / 1000 if distance_mm is not None else None
    speed_mm_s = number(m.get("averageSpeedMillimetersPerSecond"))
    active_duration_ms = duration_millis(rec.get("activeDuration"))
    duration_ms = integer((end_dt - start_dt).total_seconds() * 1000)
    numeric_id = integer(eid, exact=True) if re.fullmatch(r"[+-]?\d+", eid) else None
    start_utc = start_dt.astimezone(timezone.utc)
    meta = rec.get("exerciseMetadata", {}) or {}
    pool_mm = integer(meta.get("poolLengthMillimeters"), exact=True)
    zone_durations = m.get("heartRateZoneDurations") or {}
    zone_records = []
    legacy_zones = (("light", "OUT_OF_ZONE", "out_of_zone", 0), ("moderate", "FAT_BURN", "fat_burn", 1),
                    ("vigorous", "CARDIO", "cardio", 2), ("peak", "PEAK", "peak", 2))
    for order, (zone_name, legacy_type, legacy_name, multiplier) in enumerate(legacy_zones):
        millis = duration_millis(zone_durations.get(zone_name + "Time"))
        if millis is not None:
            zone_records.append({"minuteMultiplier": multiplier, "minutes": integer(millis / 60000), "order": order, "type": legacy_type, "zoneName": legacy_name})
    active_zone_total = integer(m.get("activeZoneMinutes"), exact=True)
    active_zone = {"totalMinutes": active_zone_total, "minutesInHeartRateZones": zone_records} if active_zone_total is not None or zone_records else None
    raw = {
      "activeDuration": active_duration_ms, "activeZoneMinutes": active_zone, "activityLevel": [],
      "activityName": rec.get("displayName"), "activityTypeId": None,
      "averageHeartRate": integer(m.get("averageHeartRateBeatsPerMinute"), exact=True), "calories": integer(m.get("caloriesKcal")),
      "distance": distance_m / 1000 if distance_m is not None else None, "distanceUnit": "Kilometer" if distance_m is not None else None,
      "duration": duration_ms, "elevationGain": number(m.get("elevationGainMillimeters")) / 1000 if m.get("elevationGainMillimeters") is not None else None,
      "hasActiveZoneMinutes": (bool(active_zone_total) if active_zone_total is not None else None),
      "hasGps": meta.get("hasGps"), "heartRateZones": [], "lastModified": parse_dt(rec["updateTime"]).astimezone(timezone.utc).strftime("%m/%d/%y %H:%M:%S") if rec.get("updateTime") else None,
      "logId": numeric_id, "logType": _recording_mode(rec), "manualValuesSpecified": None, "originalDuration": None,
      "originalStartTime": None,
      "pace": number(m.get("averagePaceSecondsPerMeter")) * 1000 if m.get("averagePaceSecondsPerMeter") is not None else (1000 / (distance_m / (duration_ms / 1000)) if distance_m and duration_ms else None),
      "poolLength": integer(pool_mm / 1000) if pool_mm is not None else None, "poolLengthUnit": "Meter" if pool_mm is not None else None,
      "shouldFetchDetails": None, "source": None,
      "speed": (speed_mm_s * 0.0036) if speed_mm_s is not None else ((distance_m / (duration_ms / 1000) * 3.6) if distance_m and duration_ms else None),
      "startTime": start_utc.strftime("%m/%d/%y %H:%M:%S"), "steps": integer(m.get("steps"), exact=True),
      "swimLengths": integer(m.get("totalSwimLengths")), "tcxLink": None,
    }
    details = _exercise_details(rec, eid, start, end)
    return raw, details, start, eid


ACTIVITY_LEVEL_NAMES = {
    "SEDENTARY": "sedentary", "LIGHTLY_ACTIVE": "lightly",
    "MODERATELY_ACTIVE": "fairly", "VERY_ACTIVE": "very",
}


def activity_level_summary(points: list[dict], start: datetime, end: datetime) -> list[dict]:
    """Clip levels to a session; require complete, unambiguous coverage.

    Repeated observations of the same level count once. Gaps or conflicting
    levels leave the legacy array empty rather than inventing zeros.
    """
    if end <= start: return []
    events: dict[datetime, list[tuple[str, int]]] = {start: [], end: []}
    for point in points:
        rec = unwrap_datapoint(point, "activityLevel")
        level = ACTIVITY_LEVEL_NAMES.get(rec.get("activityLevelType"))
        if level is None: continue
        interval = rec.get("interval") or {}
        lo, hi = parse_dt(interval.get("startTime")), parse_dt(interval.get("endTime"))
        if hi <= lo: raise ValueError("activity level interval must be positive")
        lo, hi = max(lo, start), min(hi, end)
        if hi <= lo: continue
        events.setdefault(lo, []).append((level, 1))
        events.setdefault(hi, []).append((level, -1))
    active: dict[str, int] = {}
    seconds = dict.fromkeys(ACTIVITY_LEVEL_NAMES.values(), 0.0)
    previous = start
    for at in sorted(events):
        if at > previous:
            levels = [level for level, count in active.items() if count > 0]
            if len(levels) != 1: return []
            seconds[levels[0]] += (at - previous).total_seconds()
        for level, change in events[at]: active[level] = active.get(level, 0) + change
        previous = at
    # Round after summing seconds, not each minute-level observation separately.
    return [{"name": level, "minutes": integer(value / 60)} for level, value in seconds.items()]


def fetch_exercise_activity_levels(session: Any, exercises: list[dict], req: dict) -> dict[str, list[dict]]:
    """Query activity-level telemetry once per merged window for numeric sessions."""
    sessions = []
    zone = ZoneInfo(req["timezone"])
    for point in exercises:
        rec = unwrap_datapoint(point, "exercise")
        eid = _session_id(rec)
        if not eid or not re.fullmatch(r"[+-]?\d+", eid): continue
        interval = rec.get("interval") or {}
        lo, hi = parse_dt(interval.get("startTime")), parse_dt(interval.get("endTime"))
        if not req["start_date"] <= lo.astimezone(zone).date() < req["end_date"]: continue
        if hi < lo: raise ValueError("exercise end precedes start")
        if hi > lo: sessions.append((eid, lo, hi))
    windows: list[tuple[datetime, datetime]] = []
    for _, lo, hi in sorted(sessions, key=lambda item: item[1]):
        # Filters select interval START. Include preceding observations so an
        # interval crossing the session start is clipped rather than dropped.
        # Bound downloads to one day of lookback; incomplete coverage stays missing.
        lo -= timedelta(days=1)
        if windows and lo <= windows[-1][1]: windows[-1] = (windows[-1][0], max(windows[-1][1], hi))
        else: windows.append((lo, hi))
    points = []
    for lo, hi in windows:
        points.extend(fetch_all(session, "activity_level", req["start_date"], req["end_date"], req["timezone"], lo, hi))
    return {eid: activity_level_summary(points, lo, hi) for eid, lo, hi in sessions}


def map_sleep(point: dict) -> dict:
    rec = unwrap_datapoint(point, "sleep")
    interval = rec.get("interval") or {}; start, end = interval.get("startTime"), interval.get("endTime")
    if not start or not end:
        raise ValueError("sleep interval incomplete")
    start_dt, end_dt = parse_dt(start), parse_dt(end)
    if end_dt < start_dt: raise ValueError("sleep end precedes start")
    stages = []
    for s in rec.get("stages", []):
        st, en = s.get("startTime"), s.get("endTime")
        if not st or not en: raise ValueError("sleep stage interval is incomplete")
        stage_start, stage_end = parse_dt(st), parse_dt(en)
        if stage_end < stage_start: raise ValueError("sleep stage end precedes start")
        typ = str(s.get("type", "")).upper()
        sleep_kind = str(rec.get("type", "")).upper().removeprefix("SLEEP_TYPE_")
        level = {"AWAKE": ("awake" if sleep_kind == "CLASSIC" else "wake"), "LIGHT": "light", "REM": "rem", "DEEP": "deep", "RESTLESS": "restless", "ASLEEP": "asleep"}.get(typ, typ.lower())
        duration = s.get("duration") or s.get("durationSeconds")
        seconds = duration_seconds(duration) if duration is not None else integer((stage_end-stage_start).total_seconds())
        stages.append({"dateTime": _fmt_local_millis(st, s.get("startUtcOffset")), "level": level, "seconds": seconds})
    # BigQuery export schema has no UTC offset; keep wall-clock time with milliseconds.
    summary = {}
    for s in (rec.get("summary", {}) or {}).get("stagesSummary", []):
        typ = str(s.get("type", "")).upper()
        sleep_kind = str(rec.get("type", "")).upper().removeprefix("SLEEP_TYPE_")
        level = {"AWAKE": ("awake" if sleep_kind == "CLASSIC" else "wake"), "LIGHT": "light", "REM": "rem", "DEEP": "deep", "RESTLESS": "restless", "ASLEEP": "asleep"}.get(typ, typ.lower())
        summary[level] = {"count": integer(s.get("count"), exact=True), "minutes": integer(s.get("minutes"), exact=True)}
    sm = rec.get("summary", {}) or {}; md = rec.get("metadata", {}) or {}
    return {"dateOfSleep": _local_dt(end, interval.get("endUtcOffset")).date().isoformat(), "duration": integer((end_dt-start_dt).total_seconds()*1000),
      "efficiency": None, "endTime": _fmt_local_millis(end, interval.get("endUtcOffset")), "infoCode": None,
      "levels": {"data": stages, "shortData": [], "summary": summary or None}, "logId": _sleep_numeric_id(point, rec),
      "logType": _recording_mode(rec), "mainSleep": md.get("mainSleep"), "minutesAfterWakeup": integer(sm.get("minutesAfterWakeUp"), exact=True),
      "minutesAsleep": integer(sm.get("minutesAsleep"), exact=True), "minutesAwake": integer(sm.get("minutesAwake"), exact=True),
      "minutesToFallAsleep": integer(sm.get("minutesToFallAsleep"), exact=True), "startTime": _fmt_local_millis(start, interval.get("startUtcOffset")),
      "timeInBed": integer(sm.get("minutesInSleepPeriod"), exact=True), "type": str(rec.get("type", "")).upper().removeprefix("SLEEP_TYPE_").lower()}


def parse_tcx_gps(content: bytes, exercise_id: str, start: datetime, end: datetime) -> list[dict]:
    """Map TCX positions to the existing bronze schema, preserving UTC precision."""
    try:
        # ElementTree does not resolve external entities; reject declarations too.
        if b"<!DOCTYPE" in content.upper() or b"<!ENTITY" in content.upper():
            raise ValueError("XML declarations are not supported")
        root = ET.fromstring(content)
        namespace = "{http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2}"
        if root.tag == "TrainingCenterDatabase": namespace = ""
        elif root.tag != namespace + "TrainingCenterDatabase": raise ValueError("unexpected TCX document")
        rows = {}
        for point in root.iter(namespace + "Trackpoint"):
            position = point.find(namespace + "Position")
            if position is None: continue  # TCX may also contain HR-only points.
            recorded = parse_dt(point.findtext(namespace + "Time"))
            if not start <= recorded < end: continue
            lat = number(position.findtext(namespace + "LatitudeDegrees"))
            lon = number(position.findtext(namespace + "LongitudeDegrees"))
            if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
                raise ValueError("invalid coordinates")
            row = {"timestamp": utc_z(recorded.isoformat()), "latitude": lat, "longitude": lon,
                   "altitude": number(point.findtext(namespace + "AltitudeMeters")),
                   "data_source": f"Google Health TCX:{exercise_id}"}
            # Same physical point may repeat across TCX tracks/laps; deterministic tie.
            key = row["timestamp"]
            if key not in rows or json.dumps(row, sort_keys=True) < json.dumps(rows[key], sort_keys=True):
                rows[key] = row
        return [rows[key] for key in sorted(rows)]
    except (ET.ParseError, ValueError, TypeError) as exc:
        raise IngestionError("Google Health returned invalid TCX GPS data") from exc


def fetch_exercise_tcx(session: Any, exercise_id: str) -> bytes:
    url = API.format("exercise") + "/" + quote(exercise_id, safe="") + ":exportExerciseTcx"
    for attempt in range(MAX_RETRIES):
        try:
            response = session.get(url, params={"alt": "media"}, timeout=(10, 60))
        except requests.RequestException as exc:
            if attempt + 1 == MAX_RETRIES: raise IngestionError("GPS export failed after retries") from exc
            time.sleep(min(2**attempt, 4)); continue
        if response.status_code == 403:
            raise IngestionError("GPS export forbidden: authorize googlehealth.location.readonly and googlehealth.activity_and_fitness.readonly")
        if response.status_code == 429 or response.status_code >= 500:
            if attempt + 1 < MAX_RETRIES:
                time.sleep(min(2**attempt, 4)); continue
        try: response.raise_for_status()
        except requests.RequestException as exc:
            raise IngestionError(f"GPS export returned HTTP {response.status_code}") from exc
        return response.content
    raise IngestionError("GPS export failed after retries")


def _date_filter(dt: date) -> str:
    return f'"{dt.isoformat()}"'


def _rfc3339_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def build_filter(dataset: str, start: date, end: date, timezone_name: str = "UTC", start_time: datetime | None = None, end_time: datetime | None = None) -> str:
    if dataset in DAILY_TYPES:
        api_type, field = DAILY_TYPES[dataset]
        return f"{field} >= {_date_filter(start)} AND {field} < {_date_filter(end)}"
    if dataset == "exercise":
        zone = ZoneInfo(timezone_name)
        local_start = datetime.combine(start, dtime.min, tzinfo=zone).date()
        local_end = datetime.combine(end, dtime.min, tzinfo=zone).date()
        return f'exercise.interval.civil_start_time >= "{local_start.isoformat()}" AND exercise.interval.civil_start_time < "{local_end.isoformat()}"'
    if dataset == "sleep":
        zone = ZoneInfo(timezone_name)
        start_dt = datetime.combine(start, dtime.min, tzinfo=zone)
        end_dt = datetime.combine(end, dtime.min, tzinfo=zone)
        return f'sleep.interval.end_time >= "{_rfc3339_utc(start_dt)}" AND sleep.interval.end_time < "{_rfc3339_utc(end_dt)}"'
    zone = ZoneInfo(timezone_name)
    start_dt = start_time or datetime.combine(start, dtime.min, tzinfo=zone)
    end_dt = end_time or datetime.combine(end, dtime.min, tzinfo=zone)
    if dataset == "activity_level":
        return f'activity_level.interval.start_time >= "{_rfc3339_utc(start_dt)}" AND activity_level.interval.start_time < "{_rfc3339_utc(end_dt)}"'
    return f'heart_rate.sample_time.physical_time >= "{_rfc3339_utc(start_dt)}" AND heart_rate.sample_time.physical_time < "{_rfc3339_utc(end_dt)}"'


def fetch_all(session: Any, dataset: str, start: date, end: date, timezone_name: str = "UTC", start_time: datetime | None = None, end_time: datetime | None = None) -> list[dict]:
    if dataset == "exercise_details": dataset = "exercise"
    if dataset == "heart_rate_exercise": dataset = "heart_rate"
    api_type = API_TYPES.get(dataset, dataset)
    page_token = None; seen: set[str] = set(); records = []
    for _ in range(MAX_PAGES):
        params: dict[str, Any] = {"filter": build_filter(dataset, start, end, timezone_name, start_time, end_time), "pageSize": 25 if dataset in ("exercise", "sleep") else 10000}
        if page_token: params["pageToken"] = page_token
        url = API.format(api_type)
        response = None
        for attempt in range(MAX_RETRIES):
            try:
                response = session.get(url, params=params, timeout=(10, 60))
                if response.status_code == 429 or response.status_code >= 500:
                    if attempt + 1 < MAX_RETRIES:
                        time.sleep(min(2**attempt, 4)); continue
                response.raise_for_status(); break
            except (requests.RequestException, Exception) as exc:
                # HTTPError for permanent responses is surfaced immediately.
                code = getattr(response, "status_code", None)
                if code is not None and code < 500 and code != 429:
                    raise IngestionError(f"Google Health API returned HTTP {code}") from exc
                if attempt + 1 == MAX_RETRIES:
                    raise IngestionError("Google Health API request failed after retries") from exc
                time.sleep(min(2**attempt, 4))
        if response is None:
            raise IngestionError("Google Health API returned no response")
        try: page = response.json()
        except Exception as exc: raise IngestionError("Google Health API returned invalid JSON") from exc
        records.extend(page.get("dataPoints", []))
        token = page.get("nextPageToken")
        if not token: return records
        if token in seen: raise IngestionError("Google Health API repeated a page token")
        seen.add(token); page_token = token
    raise IngestionError("Google Health API exceeded maximum page count")


def credentials(secret_client: Any, project: str, secret_id: str) -> Credentials:
    name = f"projects/{project}/secrets/{secret_id}/versions/latest"
    try:
        raw = secret_client.access_secret_version(request={"name": name}).payload.data.decode("utf-8")
        values = json.loads(raw)
        required = ("client_id", "client_secret", "refresh_token")
        if not isinstance(values, dict) or any(not isinstance(values.get(k), str) or not values[k] for k in required):
            raise ValueError("secret is missing OAuth fields")
        token_uri = values.get("token_uri", "https://oauth2.googleapis.com/token")
        if token_uri != "https://oauth2.googleapis.com/token": raise ValueError("token_uri must be Google's OAuth endpoint")
        return Credentials(token=None, refresh_token=values["refresh_token"], token_uri=token_uri,
             client_id=values["client_id"], client_secret=values["client_secret"])
    except Exception as exc:
        raise IngestionError("unable to load valid OAuth credentials from Secret Manager") from exc


def _month(dt: datetime) -> tuple[int, str]:
    # Naive values here are legacy sleep wall-clock timestamps; preserve their local month.
    d = dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt
    return d.year, f"{d.month:02d}"


def semantic_key(dataset: str, row: dict) -> str:
    if dataset.startswith("daily_"): return row["timestamp"][:10]
    if dataset == "exercise": return str(row.get("logId"))
    if dataset == "exercise_details": return row["exercise_id"]
    if dataset == "sleep": return str(row.get("logId"))
    if dataset == "gps_location": return f'{utc_z(row["timestamp"])}|{row.get("data_source") or ""}'
    return f'{utc_z(row["timestamp"])}|{row.get("exercise_id") or ""}'


def _merge_value(old: Any, new: Any, path: str = "") -> Any:
    if new is None or new == [] or new == {}: return old
    if old is None or old == [] or old == {}: return new
    if isinstance(old, dict) and isinstance(new, dict):
        return {k: _merge_value(old.get(k), new.get(k), path + "." + k) for k in old.keys() | new.keys()}
    if isinstance(old, list) and isinstance(new, list):
        if path.endswith(".levels.data") or path.endswith(".levels.shortData"):
            return new
        def ident(x):
            if not isinstance(x, dict): return json.dumps(x, sort_keys=True)
            return x.get("zone_type") or x.get("name") or x.get("type") or json.dumps(x, sort_keys=True)
        values = {ident(x): x for x in old}
        for x in new: values[ident(x)] = _merge_value(values.get(ident(x)), x, path)
        return [values[k] for k in sorted(values)]
    return new


@dataclass
class GCSStore:
    bucket: Any
    max_conflicts: int = 3

    def list_partition(self, dataset: str, year: str, month: str) -> list[Any]:
        return list(self.bucket.list_blobs(prefix=f"{dataset}/year={year}/month={month}/"))

    def read(self, blob: Any, generation: int) -> list[dict]:
        try: raw = blob.download_as_bytes(if_generation_match=generation)
        except Exception as exc:
            if getattr(exc, "code", None) == 412: raise
            raise IngestionError("failed reading existing bronze partition") from exc
        rows = []
        for line in raw.splitlines():
            if not line.strip(): continue
            try: obj = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc: raise IngestionError("existing bronze partition contains invalid NDJSON") from exc
            if not isinstance(obj, dict): raise IngestionError("existing bronze partition rows must be JSON objects")
            rows.append(obj)
        return rows

    def merge_write(self, dataset: str, year: str, month: str, newrows: list[dict]) -> None:
        canonical = f"{dataset}/year={year}/month={month}/{dataset}_{year}-{month}.ndjson"
        for attempt in range(self.max_conflicts):
            blobs = self.list_partition(dataset, year, month)
            unexpected = [b.name for b in blobs if b.name != canonical]
            if unexpected: raise IngestionError(f"non-canonical object in {dataset}/{year}/{month}; refusing write")
            existing = blobs[0] if blobs else None
            blob = existing if existing is not None else self.bucket.blob(canonical)
            generation = int(existing.generation) if existing is not None and existing.generation is not None else 0
            try:
                oldrows = self.read(blob, generation) if existing is not None else []
                merged: dict[str, dict] = {}
                for row in oldrows: merged[semantic_key(dataset, row)] = row
                for row in newrows:
                    key = semantic_key(dataset, row)
                    merged[key] = _merge_value(merged.get(key), row)
                data = "".join(json.dumps(merged[k], ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))+"\n" for k in sorted(merged)).encode("utf-8")
                blob.upload_from_string(data, content_type="application/x-ndjson", if_generation_match=generation)
                return
            except Exception as exc:
                if getattr(exc, "code", None) == 412 and attempt + 1 < self.max_conflicts: continue
                if getattr(exc, "code", None) == 412: raise IngestionError("bronze partition changed repeatedly during update") from exc
                if isinstance(exc, IngestionError): raise
                raise IngestionError("failed writing bronze partition with generation protection") from exc
        raise IngestionError("bronze partition changed repeatedly during update")


def run_ingestion(config: dict, secret_client: Any, storage_client: Any, session_factory: Any = AuthorizedSession) -> dict:
    gcp, req = config["gcp"], config["request"]
    creds = credentials(secret_client, gcp["project_id"], gcp["secret_id"])
    session = session_factory(creds)
    bucket = storage_client.bucket(gcp["bucket_name"]); store = GCSStore(bucket)
    datasets = req["datasets"]
    need_exercises = bool(set(datasets) & {"exercise", "exercise_details", "heart_rate_exercise", "gps_location"})
    results: dict[str, Any] = {"requested": datasets, "unsupported": [x for x in UNSUPPORTED if x in datasets], "counts": {}, "skipped_incompatible_ids": {}}
    raw_data: dict[str, list[dict]] = {}
    api_start = req["start_date"] - timedelta(days=1) if need_exercises else req["start_date"]
    for ds in datasets:
        if ds in UNSUPPORTED or ds in ("heart_rate_exercise", "gps_location"): continue
        api_ds = "exercise" if ds == "exercise_details" else ds
        if api_ds not in raw_data:
            raw_data[api_ds] = fetch_all(session, api_ds, api_start if api_ds == "exercise" else req["start_date"], req["end_date"], req["timezone"])
    if need_exercises and "exercise" not in raw_data:
        raw_data["exercise"] = fetch_all(session, "exercise", api_start, req["end_date"], req["timezone"])
    activity_levels = fetch_exercise_activity_levels(session, raw_data["exercise"], req) if "exercise" in datasets else {}
    if "exercise" in datasets:
        results["exercise_activity_level_coverage"] = {
            "complete": sum(bool(levels) for levels in activity_levels.values()),
            "missing_or_conflicting": sum(not levels for levels in activity_levels.values()),
        }

    writes: dict[tuple[str, str, str], list[dict]] = {}
    archives: dict[tuple[str, str, str, str], dict] = {}
    tz = ZoneInfo(req["timezone"])
    request_start = datetime.combine(req["start_date"], dtime.min, tzinfo=tz).astimezone(timezone.utc)
    request_end = datetime.combine(req["end_date"], dtime.min, tzinfo=tz).astimezone(timezone.utc)

    for ds in datasets:
        if ds in UNSUPPORTED: continue
        if ds == "gps_location":
            rows_by_key = {}; exported = set(); without_gps = 0; no_positions = 0
            for point in raw_data.get("exercise", []):
                rec = unwrap_datapoint(point, "exercise")
                interval = rec.get("interval") or {}
                lo, hi = parse_dt(interval.get("startTime")), parse_dt(interval.get("endTime"))
                if hi < lo: raise ValueError("exercise end precedes start")
                if hi < request_start or lo >= request_end: continue
                if (rec.get("exerciseMetadata") or {}).get("hasGps") is not True:
                    without_gps += 1; continue
                eid = _session_id(rec)
                if not eid: raise ValueError("exercise has no stable API id")
                if eid in exported: continue
                # Include the final sample of a session, but not the next request day.
                clipped_start = max(lo, request_start)
                clipped_end = min(hi + timedelta(microseconds=1), request_end)
                rows = parse_tcx_gps(fetch_exercise_tcx(session, eid), eid, clipped_start, clipped_end)
                exported.add(eid)
                if not rows: no_positions += 1
                for row in rows: rows_by_key[semantic_key(ds, row)] = row
            rows = [rows_by_key[key] for key in sorted(rows_by_key)]
            results["counts"][ds] = len(rows)
            results["gps_location_exports"] = {"exported": len(exported), "without_gps": without_gps, "no_positions": no_positions}
            for row in rows:
                year, month = _month(parse_dt(row["timestamp"]))
                writes.setdefault((ds, str(year), month), []).append(row)
            continue
        if ds == "heart_rate_exercise":
            sessions = []
            for point in raw_data.get("exercise", []):
                _, _, start_text, eid = map_exercise(point)
                payload = unwrap_datapoint(point, "exercise")
                start_dt = parse_dt(start_text).astimezone(timezone.utc)
                end_dt = parse_dt(utc_z(payload["interval"]["endTime"])) + timedelta(minutes=10)
                if end_dt < start_dt: raise ValueError("exercise end precedes start")
                if end_dt < request_start or start_dt >= request_end + timedelta(minutes=10): continue
                lo, hi = max(start_dt, request_start), min(end_dt, request_end + timedelta(minutes=10))
                if hi > lo: sessions.append((start_dt, end_dt, lo, hi, eid))
            windows: list[tuple[datetime, datetime]] = []
            for _, _, lo, hi, _ in sorted(sessions, key=lambda item: (item[2], item[3])):
                if windows and lo <= windows[-1][1]: windows[-1] = (windows[-1][0], max(windows[-1][1], hi))
                else: windows.append((lo, hi))
            points_by_time: dict[str, dict] = {}
            for lo, hi in windows:
                # The API upper bound is exclusive; add one microsecond so a
                # sample exactly at the inclusive recovery limit is returned.
                for point in fetch_all(session, "heart_rate", req["start_date"], req["end_date"], req["timezone"], lo, hi + timedelta(microseconds=1)):
                    payload = point.get("heartRate")
                    if not isinstance(payload, dict): raise ValueError("DataPoint has no heartRate payload")
                    sample = payload.get("sampleTime") or {}; timestamp = sample.get("physicalTime")
                    if timestamp:
                        normalized = utc_z(timestamp)
                        previous = points_by_time.get(normalized)
                        if previous is None or json.dumps(point, sort_keys=True, separators=(",", ":")) < json.dumps(previous, sort_keys=True, separators=(",", ":")):
                            points_by_time[normalized] = point
            rows = []
            for normalized, point in sorted(points_by_time.items()):
                payload = point["heartRate"]; at = parse_dt(normalized)
                matches = [item for item in sessions if item[0] <= at <= item[1]]
                if not matches: continue
                chosen = sorted(matches, key=lambda item: (-item[0].timestamp(), item[4]))[0]
                rows.append({"timestamp": normalized, "beats_per_minute": number(payload.get("beatsPerMinute")), "data_source": source(point), "exercise_id": chosen[4]})
            results["counts"][ds] = len(rows)
            for row in rows:
                y, m = _month(parse_dt(row["timestamp"])); writes.setdefault((ds, str(y), m), []).append(row)
            continue

        recs = raw_data.get("exercise" if ds == "exercise_details" else ds, [])
        if ds in ("exercise", "exercise_details"):
            rows = []
            skipped = 0
            for point in recs:
                raw, details, start_text, eid = map_exercise(point)
                started = parse_dt(start_text).astimezone(tz).date()
                if not req["start_date"] <= started < req["end_date"]: continue
                if ds == "exercise_details": rows.append(details)
                elif raw["logId"] is None:
                    skipped += 1
                    y, m = _month(parse_dt(start_text))
                    archives[("exercise", str(y), m, re.sub(r"[^A-Za-z0-9._-]", "_", eid))] = point
                else:
                    raw["activityLevel"] = activity_levels.get(eid, [])
                    rows.append(raw)
            results["counts"][ds] = len(rows)
            if ds == "exercise": results["skipped_incompatible_ids"][ds] = skipped
            for row in rows:
                if ds == "exercise":
                    instant = datetime.strptime(row["startTime"], "%m/%d/%y %H:%M:%S").replace(tzinfo=timezone.utc)
                else: instant = parse_dt(row["exercise_start"])
                y, m = _month(instant); writes.setdefault((ds, str(y), m), []).append(row)
            continue

        if ds == "sleep":
            rows = []; skipped = 0
            for point in recs:
                row = map_sleep(point); payload = unwrap_datapoint(point, "sleep")
                if row["logId"] is None:
                    skipped += 1
                    api_id = (payload.get("metadata") or {}).get("externalId") or _session_id(payload) or "unknown"
                    local_start = datetime.fromisoformat(row["startTime"])
                    archives[("sleep", str(local_start.year), f"{local_start.month:02d}", re.sub(r"[^A-Za-z0-9._-]", "_", str(api_id)))] = point
                else: rows.append(row)
            results["counts"][ds] = len(rows); results["skipped_incompatible_ids"][ds] = skipped
            for row in rows:
                local_start = datetime.fromisoformat(row["startTime"])
                writes.setdefault((ds, str(local_start.year), f"{local_start.month:02d}"), []).append(row)
            continue

        rows = [map_daily(ds, point) for point in recs]
        chosen = {}
        for row in rows:
            key = row["timestamp"][:10]
            payload = json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False)
            if key not in chosen or payload < chosen[key][0]: chosen[key] = (payload, row)
        rows = [chosen[k][1] for k in sorted(chosen)]
        results["counts"][ds] = len(rows)
        for row in rows:
            day = date.fromisoformat(row["timestamp"][:10])
            writes.setdefault((ds, str(day.year), f"{day.month:02d}"), []).append(row)

    # Inspect all bronze destinations before committing any writes.
    for (ds, year, month) in writes:
        canonical = f"{ds}/year={year}/month={month}/{ds}_{year}-{month}.ndjson"
        unexpected = [blob.name for blob in store.list_partition(ds, year, month) if blob.name != canonical]
        if unexpected: raise IngestionError(f"non-canonical object in {ds}/{year}/{month}; refusing write")
    results["planned_partitions"] = len(writes) + len(archives)
    if not req["dry_run"]:
        for (ds, year, month), rows in sorted(writes.items()): store.merge_write(ds, year, month, rows)
        for (kind, year, month, key), point in sorted(archives.items()):
            blobname = f"_api/{kind}/year={year}/month={month}/{key}.ndjson"
            blob = bucket.blob(blobname)
            try:
                exists = blob.exists()
                if exists: blob.reload()
                blob.upload_from_string(json.dumps(point, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")) + "\n",
                                        content_type="application/x-ndjson", if_generation_match=int(blob.generation) if exists else 0)
            except Exception as exc: raise IngestionError("failed archiving incompatible API session") from exc
    results["dry_run"] = req["dry_run"]
    results["unsupported_available"] = UNSUPPORTED
    return results


@functions_framework.http
def ingest_health(request):
    if request.method != "POST": return ({"error": "method not allowed"}, 405)
    if request.mimetype != "application/json": return ({"error": "content-type must be application/json"}, 415)
    try:
        body = request.get_json(silent=False)
        config = normalize_request(body, request.headers.get("X-CloudScheduler-ScheduleTime"))
    except Exception as exc:
        return ({"error": str(exc)}, 400)
    try:
        sc = secretmanager.SecretManagerServiceClient(); gc = storage.Client(project=config["gcp"]["project_id"])
        result = run_ingestion(config, sc, gc)
        return (result, 200)
    except IngestionError as exc:
        # Messages are intentionally generic; never log response bodies, tokens or health records.
        return ({"error": str(exc)}, 503)
    except Exception:
        return ({"error": "ingestion failed; see restricted operational logs"}, 503)
