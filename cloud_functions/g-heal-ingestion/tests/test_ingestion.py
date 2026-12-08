import importlib.util
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

MAIN = Path(__file__).parents[1] / "main.py"
spec = importlib.util.spec_from_file_location("health_ingestion", MAIN)
app = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = app
spec.loader.exec_module(app)
BRONZE = json.loads((MAIN.parent / "fixtures/bronze_contract.json").read_text())


def body(**request):
    return {"gcp": {"project_id": "p", "secret_id": "s", "bucket_name": "b"}, "request": request}


def test_request_validation_defaults_and_secret_body_rejection():
    result = app.normalize_request(body(), "2026-10-17T12:00:00Z")
    assert result["request"]["end_date"] == date(2026, 10, 18)
    assert result["request"]["start_date"] == date(2026, 10, 11)
    for bad in (
        {"gcp": {"project_id": "p", "secret_id": "s", "bucket_name": "b", "prefix": "nested"}, "request": {}},
        {"gcp": {"project_id": "p", "secret_id": "s", "bucket_name": "b", "oauth": "secret"}, "request": {}},
        {"gcp": {"project_id": "p", "secret_id": "s", "bucket_name": "b"}, "request": {"lookback_days": True}},
    ):
        with pytest.raises(ValueError): app.normalize_request(bad)


def test_filters_use_real_api_names_types_and_timezone_instants():
    assert "daily_heart_rate_variability.date" in app.build_filter("daily_hrv", date(2026, 1, 1), date(2026, 1, 2))
    assert "exercise.interval.civil_start_time" in app.build_filter("exercise", date(2026, 1, 1), date(2026, 1, 2))
    assert "sleep.interval.end_time >= \"2026-01-01T06:00:00Z\"" in app.build_filter("sleep", date(2026, 1, 1), date(2026, 1, 2), "America/Mexico_City")
    heart = app.build_filter("heart_rate", date(2026, 1, 1), date(2026, 1, 2), "America/Mexico_City")
    assert "heart_rate.sample_time.physical_time" in heart
    assert "2026-01-01T06:00:00Z" in heart and "2026-01-02T06:00:00Z" in heart
    assert app.API_TYPES["daily_hrv"] == "daily-heart-rate-variability"
    assert app.API_TYPES["heart_rate"] == "heart-rate"


def test_fetch_pagination_uses_kebab_case_endpoint_and_rejects_token_loop():
    class Response:
        status_code = 200
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): pass
        def json(self): return self.payload
    class Session:
        def __init__(self, pages): self.pages = list(pages); self.calls = []
        def get(self, url, **kwargs): self.calls.append((url, kwargs)); return Response(self.pages.pop(0))
    session = Session([{"dataPoints": [{"id": "a"}], "nextPageToken": "next"}, {"dataPoints": [{"id": "b"}]}])
    assert len(app.fetch_all(session, "daily_hrv", date(2026, 1, 1), date(2026, 1, 2))) == 2
    assert session.calls[0][0].endswith("/daily-heart-rate-variability/dataPoints")
    assert session.calls[1][1]["params"]["pageToken"] == "next"
    loop = Session([{"nextPageToken": "same"}, {"nextPageToken": "same"}])
    with pytest.raises(app.IngestionError, match="repeated"):
        app.fetch_all(loop, "sleep", date(2026, 1, 1), date(2026, 1, 2))


def test_transient_api_failure_retries_without_exposing_response(monkeypatch):
    class Response:
        def __init__(self, status): self.status_code = status
        def raise_for_status(self):
            if self.status_code >= 400: raise app.requests.HTTPError("private response")
        def json(self): return {"dataPoints": []}
    class Session:
        statuses = [503, 200]
        def get(self, *args, **kwargs): return Response(self.statuses.pop(0))
    monkeypatch.setattr(app.time, "sleep", lambda _: None)
    assert app.fetch_all(Session(), "daily_hrv", date(2026, 1, 1), date(2026, 1, 2)) == []


def test_daily_datapoint_wrapper_maps_nested_date_and_outer_source():
    point = {"name": "points/1", "dataSource": {"recordingMethod": "PASSIVELY_MEASURED"},
             "dailyHeartRateVariability": {"date": {"year": 2026, "month": 2, "day": 3},
               "averageHeartRateVariabilityMilliseconds": 24.25, "nonRemHeartRateBeatsPerMinute": "55"}}
    row = app.map_daily("daily_hrv", point)
    assert row["timestamp"] == "2026-02-03T00:00:00Z"
    assert row["non_rem_heart_rate_beats_per_minute"] == 55.0
    assert row["data_source"] == '{"recordingMethod":"PASSIVELY_MEASURED"}'


def test_exercise_wrapper_duration_units_ids_and_timestamp_contract():
    point = {"name": "users/me/dataTypes/exercise/dataPoints/123", "dataSource": {"recordingMethod": "ACTIVELY_MEASURED"},
      "exercise": {"displayName": "Run", "interval": {"startTime": "2026-02-01T08:00:00Z", "endTime": "2026-02-01T08:15:00Z", "startUtcOffset": "-18000s"},
        "activeDuration": "900.25s", "exerciseMetadata": {"hasGps": True, "poolLengthMillimeters": "25000"},
        "metricsSummary": {"distanceMillimeters": 5000000, "averageHeartRateBeatsPerMinute": "140", "averageSpeedMillimetersPerSecond": 5555,
          "elevationGainMillimeters": 12000, "caloriesKcal": 100, "steps": "1500", "activeZoneMinutes": "4",
          "heartRateZoneDurations": {"lightTime": "60s", "moderateTime": "120s"}}}}
    raw, details, start, eid = app.map_exercise(point)
    assert eid == "123" and raw["logId"] == 123
    assert raw["activeDuration"] == 900250 and raw["duration"] == 900000
    assert raw["startTime"] == "02/01/26 08:00:00"
    assert raw["originalDuration"] is None and raw["originalStartTime"] is None
    assert raw["activeZoneMinutes"]["totalMinutes"] == 4
    assert raw["activeZoneMinutes"]["minutesInHeartRateZones"] == [
      {"minuteMultiplier":0,"minutes":1,"order":0,"type":"OUT_OF_ZONE","zoneName":"out_of_zone"},
      {"minuteMultiplier":1,"minutes":2,"order":1,"type":"FAT_BURN","zoneName":"fat_burn"}]
    assert raw["hasGps"] is True and raw["logType"] == "tracker"
    assert raw["elevationGain"] == 12.0 and raw["poolLength"] == 25 and raw["poolLengthUnit"] == "Meter"
    assert details["utc_offset"] == "-05:00" and details["tracker_pool_length"] == 25000
    assert details["log_type"] == "TRACKER" and details["tracker_total_distance_mm"] == 5_000_000
    assert start == "2026-02-01T08:00:00.000000Z"


def test_sleep_wrapper_external_id_classic_stage_and_local_month():
    point = {"name": "users/me/dataTypes/sleep/dataPoints/uuid", "sleep": {
      "type": "CLASSIC", "metadata": {"externalId": "456", "mainSleep": True},
      "interval": {"startTime": "2026-02-01T04:30:00Z", "startUtcOffset": "-18000s", "endTime": "2026-02-01T12:00:00Z", "endUtcOffset": "-18000s"},
      "stages": [{"startTime": "2026-02-01T05:00:00Z", "startUtcOffset": "-18000s", "endTime": "2026-02-01T05:05:00Z", "endUtcOffset": "-18000s", "type": "AWAKE"}],
      "summary": {"stagesSummary": [{"type": "AWAKE", "minutes": "5", "count": "1"}]}}}
    row = app.map_sleep(point)
    assert row["logId"] == 456 and row["type"] == "classic"
    assert row["dateOfSleep"] == "2026-02-01" and row["startTime"] == "2026-01-31T23:30:00.000"
    assert row["levels"]["data"][0]["level"] == "awake"
    assert row["levels"]["summary"] == {"awake": {"count": 1, "minutes": 5}}
    assert app._month(datetime.fromisoformat(row["startTime"])) == (2026, "01")
    point["sleep"]["type"] = "STAGES"
    assert app.map_sleep(point)["levels"]["data"][0]["level"] == "wake"


def test_integer_guards_and_rounding():
    assert app.integer(2.5) == 2
    assert app.integer("9223372036854775807", exact=True) == 9223372036854775807
    for value in (True, float("nan"), 2**63):
        with pytest.raises(ValueError): app.integer(value)


def test_merge_preserves_nonnull_and_replaces_stages():
    old = {"a": {"b": 1, "c": 2}, "zones": [{"zone_type": "fat", "min_bpm": 90, "max_bpm": 100}], "levels": {"data": [{"level": "light"}]}}
    new = {"a": {"b": None, "d": 3}, "zones": [{"zone_type": "fat", "max_bpm": 110}], "levels": {"data": [{"level": "deep"}]}}
    got = app._merge_value(old, new)
    assert got["a"] == {"b": 1, "c": 2, "d": 3}
    assert got["zones"] == [{"zone_type": "fat", "min_bpm": 90, "max_bpm": 110}]
    assert got["levels"]["data"] == [{"level": "deep"}]


class StoredBlob:
    def __init__(self, bucket, name, data, generation):
        self.bucket, self.name, self.data, self.generation = bucket, name, data, generation
        self.uploads = []
    def download_as_bytes(self, if_generation_match=None):
        current = self.bucket.objects[self.name]
        if if_generation_match is not None and current[1] != if_generation_match:
            exc = RuntimeError("precondition"); exc.code = 412; raise exc
        return current[0]
    def upload_from_string(self, data, **kwargs):
        current = self.bucket.objects.get(self.name)
        expected = kwargs.get("if_generation_match")
        if expected == 0 and current is not None or current is None and expected not in (None, 0) or current is not None and expected != current[1]:
            exc = RuntimeError("precondition"); exc.code = 412; raise exc
        generation = 1 if current is None else current[1] + 1
        self.bucket.objects[self.name] = (data, generation)
        self.data, self.generation = data, generation
        self.uploads.append((data, kwargs))
    def exists(self): return self.name in self.bucket.objects
    def reload(self):
        self.data, self.generation = self.bucket.objects[self.name]


class FakeBucket:
    def __init__(self, initial=None): self.objects = dict(initial or {})
    def list_blobs(self, prefix):
        return [StoredBlob(self, n, data, gen) for n, (data, gen) in self.objects.items() if n.startswith(prefix)]
    def blob(self, name): return StoredBlob(self, name, b"", None)


def test_gcs_merge_uses_listed_generation_and_fails_on_bad_ndjson_or_noncanonical():
    name = "daily_hrv/year=2026/month=01/daily_hrv_2026-01.ndjson"
    bucket = FakeBucket({name: (b'{"timestamp":"2026-01-01","a":1}\n', 7)})
    app.GCSStore(bucket).merge_write("daily_hrv", "2026", "01", [{"timestamp":"2026-01-01","b":2}])
    row = json.loads(bucket.objects[name][0])
    assert row == {"a": 1, "b": 2, "timestamp": "2026-01-01"}
    with pytest.raises(app.IngestionError, match="invalid NDJSON"):
        app.GCSStore(FakeBucket({name: (b"not-json\n", 1)})).merge_write("daily_hrv", "2026", "01", [{"timestamp":"2026-01-01"}])
    with pytest.raises(app.IngestionError, match="non-canonical"):
        app.GCSStore(FakeBucket({"daily_hrv/year=2026/month=01/old": (b"{}\n", 1)})).merge_write("daily_hrv", "2026", "01", [])


def test_fetch_retries_and_bad_generation_conflict(monkeypatch):
    class Response:
        def __init__(self, status): self.status_code=status
        def raise_for_status(self):
            if self.status_code >= 400: raise app.requests.HTTPError("upstream")
        def json(self): return {"dataPoints": []}
    class Session:
        statuses = [503, 200]
        def get(self, *args, **kwargs): return Response(self.statuses.pop(0))
    monkeypatch.setattr(app.time, "sleep", lambda _: None)
    assert app.fetch_all(Session(), "daily_hrv", date(2026, 1, 1), date(2026, 1, 2)) == []

    class ConflictBucket(FakeBucket):
        def __init__(self, initial): super().__init__(initial); self.fail_once = True
        def list_blobs(self, prefix):
            blobs = super().list_blobs(prefix)
            if blobs and self.fail_once:
                self.fail_once = False
                # Simulate another writer after listing, before the conditional download.
                current = self.objects[blobs[0].name]
                self.objects[blobs[0].name] = (current[0], current[1] + 1)
            return blobs
    name = "daily_hrv/year=2026/month=01/daily_hrv_2026-01.ndjson"
    bucket = ConflictBucket({name: (b'{"timestamp":"2026-01-01","old":1}\n', 4)})
    app.GCSStore(bucket).merge_write("daily_hrv", "2026", "01", [{"timestamp":"2026-01-01","new":2}])
    assert json.loads(bucket.objects[name][0]) == {"old":1, "new":2, "timestamp":"2026-01-01"}


def _validate_value(value, field, path):
    kind, mode = field["type"], field.get("mode", "NULLABLE")
    if value is None:
        assert mode != "REQUIRED", path
        return
    if mode == "REPEATED":
        assert isinstance(value, list), path
        child = dict(field); child["mode"] = "NULLABLE"
        for i, item in enumerate(value): _validate_value(item, child, f"{path}[{i}]")
    elif kind == "RECORD":
        assert isinstance(value, dict), path
        children = {f["name"]: f for f in field["fields"]}
        assert set(value) <= set(children), f"unknown nested fields at {path}: {set(value)-set(children)}"
        for key, item in value.items(): _validate_value(item, children[key], f"{path}.{key}")
    elif kind == "STRING": assert isinstance(value, str), path
    elif kind == "INTEGER": assert isinstance(value, int) and not isinstance(value, bool), path
    elif kind == "FLOAT": assert isinstance(value, (int, float)) and not isinstance(value, bool), path
    elif kind == "BOOLEAN": assert isinstance(value, bool), path


def validate_bronze_row(dataset, row):
    fields = {field["name"]: field for field in BRONZE[f"raw_{dataset}"]["schema"] if field["name"] not in ("year", "month")}
    assert set(row) <= set(fields), f"unknown columns for {dataset}: {set(row)-set(fields)}"
    for name, value in row.items(): _validate_value(value, fields[name], f"{dataset}.{name}")


def test_mocked_end_to_end_all_bronze_datasets_and_recursive_schema_validation():
    config = app.normalize_request({"gcp": {"project_id":"p", "secret_id":"s", "bucket_name":"b", "prefix":""},
      "request": {"start_date":"2026-02-01", "end_date":"2026-02-03", "timezone":"UTC", "dry_run":False,
        "datasets":["daily_hrv","daily_resting_heart_rate","daily_respiratory_rate","daily_spo2","daily_heart_rate_zones","exercise","exercise_details","heart_rate_exercise","sleep"]}})
    def wrap(payload, field, name, source=None):
        point = {"name": name, field: payload}
        if source is not None: point["dataSource"] = source
        return point
    ds = {"recordingMethod":"ACTIVELY_MEASURED"}
    exercise = wrap({"displayName":"Run", "exerciseType":"RUNNING", "interval":{"startTime":"2026-02-01T08:00:00Z","endTime":"2026-02-01T08:15:00Z","startUtcOffset":"-18000s"},
      "activeDuration":"900.25s", "exerciseMetadata":{"hasGps":False}, "metricsSummary":{"distanceMillimeters":2500000,"caloriesKcal":100,"steps":"500","averageHeartRateBeatsPerMinute":"140","averageSpeedMillimetersPerSecond":2778,"activeZoneMinutes":"4"}},
      "exercise", "users/me/dataTypes/exercise/dataPoints/123", ds)
    sleep = wrap({"type":"STAGES", "metadata":{"externalId":"456","mainSleep":True}, "interval":{"startTime":"2026-02-02T04:00:00Z","startUtcOffset":"-18000s","endTime":"2026-02-02T12:00:00Z","endUtcOffset":"-18000s"},
      "stages":[{"startTime":"2026-02-02T05:00:00Z","startUtcOffset":"-18000s","endTime":"2026-02-02T05:30:00Z","endUtcOffset":"-18000s","type":"DEEP"}],
      "summary":{"minutesAsleep":"420","stagesSummary":[{"type":"DEEP","minutes":"30","count":"1"}]}}, "sleep", "users/me/dataTypes/sleep/dataPoints/uuid")
    heart = wrap({"sampleTime":{"physicalTime":"2026-02-01T08:10:00Z"},"beatsPerMinute":"144"}, "heartRate", "users/me/dataTypes/heart-rate/dataPoints/hr1", ds)
    responses = {
      "daily-heart-rate-variability":[wrap({"date":{"year":2026,"month":2,"day":1},"averageHeartRateVariabilityMilliseconds":25.0},"dailyHeartRateVariability","p/hrv",ds)],
      "daily-resting-heart-rate":[wrap({"date":{"year":2026,"month":2,"day":1},"beatsPerMinute":55},"dailyRestingHeartRate","p/rhr",ds)],
      "daily-respiratory-rate":[wrap({"date":{"year":2026,"month":2,"day":1},"breathsPerMinute":14.0},"dailyRespiratoryRate","p/rr",ds)],
      "daily-oxygen-saturation":[wrap({"date":{"year":2026,"month":2,"day":1},"averagePercentage":97.5},"dailyOxygenSaturation","p/spo2",ds)],
      "daily-heart-rate-zones":[wrap({"date":{"year":2026,"month":2,"day":1},"heartRateZones":[{"heartRateZoneType":"ZONE_1","minBeatsPerMinute":"90","maxBeatsPerMinute":110}]},"dailyHeartRateZones","p/zones",ds)],
      "exercise":[exercise], "sleep":[sleep], "heart-rate":[heart],
      "activity-level": [{"activityLevel": {"interval": {"startTime": "2026-02-01T07:59:00Z", "endTime": "2026-02-01T08:15:00Z"}, "activityLevelType": "MODERATELY_ACTIVE"}}],
    }
    class Response:
        status_code=200
        def __init__(self, payload): self.payload=payload
        def raise_for_status(self): pass
        def json(self): return {"dataPoints":self.payload}
    session_instances=[]
    class Session:
        def __init__(self, credentials): self.calls=[]; session_instances.append(self)
        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            slug=url.split("/dataTypes/")[1].split("/")[0]
            return Response(responses[slug])
    secret=SimpleNamespace(access_secret_version=lambda request: SimpleNamespace(payload=SimpleNamespace(data=json.dumps({"client_id":"i","client_secret":"s","refresh_token":"r"}).encode())))
    bucket=FakeBucket()
    storage_client=SimpleNamespace(bucket=lambda name: bucket)
    result=app.run_ingestion(config, secret, storage_client, Session)
    assert result["counts"]["exercise"] == result["counts"]["exercise_details"] == 1
    assert result["counts"]["heart_rate_exercise"] == 1
    assert result["counts"]["sleep"] == 1
    assert result["exercise_activity_level_coverage"] == {"complete": 1, "missing_or_conflicting": 0}
    exercise_path = "exercise/year=2026/month=02/exercise_2026-02.ndjson"
    assert json.loads(bucket.objects[exercise_path][0])["activityLevel"] == [
        {"name": "sedentary", "minutes": 0}, {"name": "lightly", "minutes": 0},
        {"name": "fairly", "minutes": 15}, {"name": "very", "minutes": 0},
    ]
    expected={"daily_hrv":"daily_hrv", "daily_resting_heart_rate":"daily_resting_heart_rate", "daily_respiratory_rate":"daily_respiratory_rate", "daily_spo2":"daily_spo2", "daily_heart_rate_zones":"daily_heart_rate_zones", "exercise":"exercise", "exercise_details":"exercise_details", "heart_rate_exercise":"heart_rate_exercise", "sleep":"sleep"}
    seen=set()
    for name,(data,generation) in bucket.objects.items():
        dataset=name.split("/",1)[0]
        if dataset.startswith("_"): continue
        assert name.endswith(f"{dataset}_2026-02.ndjson")
        for line in data.splitlines():
            row=json.loads(line); validate_bronze_row(dataset,row); seen.add(dataset)
    assert seen == set(expected)
    calls=session_instances[0].calls
    assert sum("/exercise/dataPoints" in url for url,_ in calls) == 1
    assert any("/heart-rate/dataPoints" in url for url,_ in calls)
    assert not any("/heart_rate/dataPoints" in url for url,_ in calls)


def test_http_invalid_request_fails_before_cloud_clients(monkeypatch):
    class Request:
        method="POST"; mimetype="application/json"; headers={}
        def get_json(self, silent=False): return {"gcp":{"project_id":"p","secret_id":"s","bucket_name":"b","prefix":"bad"},"request":{}}
    def unexpected(*args, **kwargs): raise AssertionError("cloud client must not be created")
    monkeypatch.setattr(app.secretmanager, "SecretManagerServiceClient", unexpected)
    monkeypatch.setattr(app.storage, "Client", unexpected)
    response, status = app.ingest_health(Request())
    assert status == 400 and "prefix" in response["error"]


def test_heart_rate_only_request_fetches_exercise_dependency_and_queries_only_session_window():
    config = app.normalize_request({"gcp":{"project_id":"p","secret_id":"s","bucket_name":"b"},
      "request":{"start_date":"2026-02-01","end_date":"2026-02-02","timezone":"UTC","dry_run":True,"datasets":["heart_rate_exercise"]}})
    exercise = {"name":"users/me/dataTypes/exercise/dataPoints/321", "exercise":{"interval":{"startTime":"2026-02-01T08:00:00Z","endTime":"2026-02-01T08:10:00.123456Z"},"metricsSummary":{}}}
    samples = [
      {"heartRate":{"sampleTime":{"physicalTime":"2026-02-01T08:15:00Z"},"beatsPerMinute":"150"}},
      {"heartRate":{"sampleTime":{"physicalTime":"2026-02-01T08:20:00.123456Z"},"beatsPerMinute":"90"}},
      {"heartRate":{"sampleTime":{"physicalTime":"2026-02-01T08:20:00.123457Z"},"beatsPerMinute":"88"}},
    ]
    class Response:
        status_code=200
        def __init__(self, rows): self.rows=rows
        def raise_for_status(self): pass
        def json(self): return {"dataPoints":self.rows}
    sessions=[]
    class Session:
        def __init__(self, credentials): self.calls=[]; sessions.append(self)
        def get(self,url,**kwargs):
            self.calls.append((url,kwargs))
            return Response([exercise] if "/exercise/" in url else samples)
    secret=SimpleNamespace(access_secret_version=lambda request: SimpleNamespace(payload=SimpleNamespace(data=json.dumps({"client_id":"i","client_secret":"s","refresh_token":"r"}).encode())))
    bucket=FakeBucket()
    result=app.run_ingestion(config,secret,SimpleNamespace(bucket=lambda _:bucket),Session)
    assert result["counts"]["heart_rate_exercise"] == 2
    assert len(sessions[0].calls) == 2
    hr_call=next(call for call in sessions[0].calls if "/heart-rate/" in call[0])
    assert "2026-02-01T08:00:00Z" in hr_call[1]["params"]["filter"]
    assert "2026-02-01T08:20:00.123457Z" in hr_call[1]["params"]["filter"]
    assert bucket.objects == {}


def test_exercise_uuid_archive_only_in_requested_range():
    config=app.normalize_request({"gcp":{"project_id":"p","secret_id":"s","bucket_name":"b"},
      "request":{"start_date":"2026-02-01","end_date":"2026-02-02","timezone":"UTC","datasets":["exercise"]}})
    def point(eid,start): return {"name":f"users/me/dataTypes/exercise/dataPoints/{eid}", "exercise":{"interval":{"startTime":start,"endTime":"2026-02-01T09:00:00Z"},"metricsSummary":{}}}
    rows=[point("uuid-inside","2026-02-01T08:00:00Z"),point("uuid-outside","2026-01-31T23:00:00Z")]
    class Response:
        status_code=200
        def raise_for_status(self): pass
        def json(self): return {"dataPoints":rows}
    class Session:
        def __init__(self,credentials): pass
        def get(self,*args,**kwargs): return Response()
    secret=SimpleNamespace(access_secret_version=lambda request: SimpleNamespace(payload=SimpleNamespace(data=json.dumps({"client_id":"i","client_secret":"s","refresh_token":"r"}).encode())))
    bucket=FakeBucket()
    result=app.run_ingestion(config,secret,SimpleNamespace(bucket=lambda _:bucket),Session)
    assert result["skipped_incompatible_ids"]["exercise"] == 1
    assert len(bucket.objects) == 1
    path=next(iter(bucket.objects))
    assert path.endswith("/uuid-inside.ndjson") and "uuid-outside" not in path


def test_sleep_external_id_falls_back_to_numeric_resource_name():
    point={"name":"users/me/dataTypes/sleep/dataPoints/789","sleep":{"type":"CLASSIC","interval":{"startTime":"2026-02-01T00:00:00Z","endTime":"2026-02-01T01:00:00Z"},"metadata":{"externalId":"not-an-int"}}}
    assert app.map_sleep(point)["logId"] == 789


def test_write_precondition_conflict_reloads_concurrent_partition():
    name="daily_hrv/year=2026/month=01/daily_hrv_2026-01.ndjson"
    class RacingBucket(FakeBucket):
        def __init__(self, initial): super().__init__(initial); self.race=True
    class RacingBlob(StoredBlob):
        def upload_from_string(self, data, **kwargs):
            if self.name in self.bucket.objects and self.bucket.race:
                self.bucket.race=False
                old,generation=self.bucket.objects[self.name]
                self.bucket.objects[self.name]=(old.replace(b'"old":1',b'"old":1,"concurrent":2'),generation+1)
                exc=RuntimeError("concurrent write"); exc.code=412; raise exc
            super().upload_from_string(data, **kwargs)
    class RacingBucketHandle(RacingBucket):
        def list_blobs(self,prefix):
            return [RacingBlob(self,n,d,g) for n,(d,g) in self.objects.items() if n.startswith(prefix)]
        def blob(self,name): return RacingBlob(self,name,b"",None)
    bucket=RacingBucketHandle({name:(b'{"timestamp":"2026-01-01","old":1}\n',3)})
    app.GCSStore(bucket).merge_write("daily_hrv","2026","01",[{"timestamp":"2026-01-01","new":3}])
    assert json.loads(bucket.objects[name][0]) == {"old":1,"concurrent":2,"new":3,"timestamp":"2026-01-01"}


def activity_point(start, end, level="LIGHTLY_ACTIVE"):
    return {"activityLevel": {"interval": {"startTime": start, "endTime": end}, "activityLevelType": level}}


def test_activity_level_clips_boundaries_and_counts_duplicates_once():
    start = app.parse_dt("2026-10-15T08:00:30Z")
    end = app.parse_dt("2026-10-15T08:04:30Z")
    points = [
        activity_point("2026-10-15T08:00:00Z", "2026-10-15T08:02:00Z"),
        activity_point("2026-10-15T08:01:00Z", "2026-10-15T08:02:00Z"),
        activity_point("2026-10-15T08:02:00Z", "2026-10-15T08:03:00Z", "MODERATELY_ACTIVE"),
        activity_point("2026-10-15T08:03:00Z", "2026-10-15T08:05:00Z", "VERY_ACTIVE"),
    ]
    assert app.activity_level_summary(points + points, start, end) == [
        {"name": "sedentary", "minutes": 0}, {"name": "lightly", "minutes": 2},
        {"name": "fairly", "minutes": 1}, {"name": "very", "minutes": 2},
    ]


@pytest.mark.parametrize("points", [
    [],
    [activity_point("2026-10-15T08:01:00Z", "2026-10-15T08:02:00Z")],
    [activity_point("2026-10-15T08:00:00Z", "2026-10-15T08:02:00Z", "ACTIVITY_LEVEL_TYPE_UNSPECIFIED")],
    [activity_point("2026-10-15T08:00:00Z", "2026-10-15T08:02:00Z"),
     activity_point("2026-10-15T08:01:00Z", "2026-10-15T08:02:00Z", "VERY_ACTIVE")],
])
def test_activity_level_missing_gaps_unknown_or_conflicting_stay_missing(points):
    assert app.activity_level_summary(points, app.parse_dt("2026-10-15T08:00:00Z"), app.parse_dt("2026-10-15T08:02:00Z")) == []


def test_activity_level_sums_subminute_observations_before_rounding():
    start = app.parse_dt("2026-10-15T08:00:00Z")
    points = [activity_point(f"2026-10-15T08:00:{s:02d}Z", f"2026-10-15T08:00:{s+20:02d}Z") for s in (0, 20)]
    summary = app.activity_level_summary(points, start, app.parse_dt("2026-10-15T08:00:40Z"))
    assert next(r["minutes"] for r in summary if r["name"] == "lightly") == 1
    with pytest.raises(ValueError, match="positive"):
        app.activity_level_summary([activity_point("2026-10-15T08:00:10Z", "2026-10-15T08:00:00Z")], start, app.parse_dt("2026-10-15T08:01:00Z"))


def test_activity_level_queries_merge_windows_paginate_and_filter_requested_sessions():
    def exercise(eid, start, end):
        return {"name": f"users/me/dataTypes/exercise/dataPoints/{eid}", "exercise": {"interval": {"startTime": start, "endTime": end}}}
    exercises = [
        exercise("1", "2026-10-15T08:00:30Z", "2026-10-15T08:02:00Z"),
        exercise("2", "2026-10-15T09:00:00Z", "2026-10-15T09:01:00Z"),
        exercise("uuid", "2026-10-15T08:00:00Z", "2026-10-15T08:02:00Z"),
        exercise("3", "2026-10-14T08:00:00Z", "2026-10-14T08:02:00Z"),
    ]
    class Response:
        status_code = 200
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): pass
        def json(self): return self.payload
    class Session:
        def __init__(self): self.calls = []
        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            if len(self.calls) == 1:
                return Response({"dataPoints": [activity_point("2026-10-15T08:00:00Z", "2026-10-15T08:02:00Z")], "nextPageToken": "next"})
            return Response({"dataPoints": [activity_point("2026-10-15T09:00:00Z", "2026-10-15T09:01:00Z", "VERY_ACTIVE")]})
    req = {"start_date": date(2026, 10, 15), "end_date": date(2026, 10, 16), "timezone": "UTC"}
    session = Session()
    result = app.fetch_exercise_activity_levels(session, exercises, req)
    assert set(result) == {"1", "2"} and all(result.values())
    assert len(session.calls) == 2
    url, kwargs = session.calls[0]
    assert url.endswith("/activity-level/dataPoints")
    assert kwargs["params"]["pageSize"] == 10000
    assert kwargs["params"]["filter"] == 'activity_level.interval.start_time >= "2026-10-14T08:00:30Z" AND activity_level.interval.start_time < "2026-10-15T09:01:00Z"'
    assert session.calls[1][1]["params"]["pageToken"] == "next"
    assert app.fetch_exercise_activity_levels(session, [], req) == {}
    assert len(session.calls) == 2


def test_activity_level_merge_fills_legacy_empty_array_and_preserves_history():
    before = {"activityLevel": [], "calories": 42}
    after = {"activityLevel": [{"name": "lightly", "minutes": 2}, {"name": "fairly", "minutes": 5}, {"name": "very", "minutes": 0}]}
    merged = app._merge_value(before, after)
    assert merged["activityLevel"] == after["activityLevel"] and merged["calories"] == 42
    assert app._merge_value(merged, {"activityLevel": []}) == merged
    validate_bronze_row("exercise", merged)


def tcx_document(points, namespace=True):
    ns = ' xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2"' if namespace else ''
    return (f'<TrainingCenterDatabase{ns}><Activities><Activity><Lap><Track>{points}</Track></Lap></Activity></Activities></TrainingCenterDatabase>').encode()


def tcx_point(time, latitude="19.5", longitude="-99.1", altitude="2200"):
    height = f'<AltitudeMeters>{altitude}</AltitudeMeters>' if altitude is not None else ''
    return f'<Trackpoint><Time>{time}</Time><Position><LatitudeDegrees>{latitude}</LatitudeDegrees><LongitudeDegrees>{longitude}</LongitudeDegrees></Position>{height}</Trackpoint>'


@pytest.mark.parametrize('namespace', [True, False])
def test_tcx_gps_preserves_utc_precision_clips_and_skips_non_position_points(namespace):
    content = tcx_document(
        tcx_point('2026-02-01T07:59:59Z') +
        tcx_point('2026-02-01T02:00:00.123456-06:00', '0', '0', None) * 2 +
        '<Trackpoint><Time>2026-02-01T08:00:01Z</Time><HeartRateBpm><Value>150</Value></HeartRateBpm></Trackpoint>' +
        tcx_point('2026-02-01T08:01:00Z'), namespace)
    rows = app.parse_tcx_gps(content, '123', app.parse_dt('2026-02-01T08:00:00Z'), app.parse_dt('2026-02-01T08:01:00Z'))
    assert rows == [{'timestamp': '2026-02-01T08:00:00.123456Z', 'latitude': 0.0, 'longitude': 0.0,
                     'altitude': None, 'data_source': 'Google Health TCX:123'}]
    validate_bronze_row('gps_location', rows[0])


@pytest.mark.parametrize('content', [
    b'not XML', b'<unrelated/>', b'<!DOCTYPE x [<!ENTITY e "text">]><TrainingCenterDatabase/>',
    tcx_document(tcx_point('2026-02-01T08:00:00Z', latitude='91')),
    tcx_document(tcx_point('2026-02-01T08:00:00Z', longitude='-181')),
    tcx_document(tcx_point('2026-02-01T08:00:00Z', altitude='NaN')),
    tcx_document(tcx_point('bad-time')),
    tcx_document(tcx_point('2026-02-01T08:00:00Z', latitude='')),
])
def test_tcx_gps_rejects_invalid_documents_without_echoing_payload(content):
    with pytest.raises(app.IngestionError, match='invalid TCX GPS data'):
        app.parse_tcx_gps(content, '123', app.parse_dt('2026-02-01T08:00:00Z'), app.parse_dt('2026-02-01T08:01:00Z'))


def test_tcx_export_retries_transient_errors_and_never_retries_forbidden(monkeypatch):
    monkeypatch.setattr(app.time, 'sleep', lambda _: None)
    class Response:
        content = tcx_document('')
        def __init__(self, status): self.status_code = status
        def raise_for_status(self):
            if self.status_code >= 400: raise app.requests.HTTPError('private server body')
    class Session:
        def __init__(self, statuses): self.statuses = list(statuses); self.calls = []
        def get(self, url, **kwargs):
            self.calls.append((url, kwargs)); value = self.statuses.pop(0)
            if isinstance(value, Exception): raise value
            return Response(value)
    session = Session([app.requests.Timeout('private'), 429, 200])
    assert app.fetch_exercise_tcx(session, 'a/b') == tcx_document('')
    assert len(session.calls) == 3
    assert session.calls[0][0].endswith('/exercise/dataPoints/a%2Fb:exportExerciseTcx')
    assert session.calls[0][1]['params'] == {'alt': 'media'}
    for statuses, message, calls in [([403], 'location.readonly', 1), ([404], 'HTTP 404', 1),
                                     ([503, 503, 503], 'HTTP 503', 3),
                                     ([app.requests.Timeout()] * 3, 'after retries', 3)]:
        failed = Session(statuses)
        with pytest.raises(app.IngestionError, match=message): app.fetch_exercise_tcx(failed, '123')
        assert len(failed.calls) == calls


def test_gps_only_ingestion_fetches_exercise_dependency_clips_boundary_and_is_idempotent():
    config = app.normalize_request(body(start_date='2026-02-01', end_date='2026-02-02', timezone='UTC', datasets=['gps_location']))
    assert 'gps_location' not in app.UNSUPPORTED
    overnight = {'name': 'users/me/dataTypes/exercise/dataPoints/uuid', 'exercise': {
        'interval': {'startTime': '2026-01-31T23:59:00Z', 'endTime': '2026-02-01T00:01:00Z'},
        'exerciseMetadata': {'hasGps': True}}}
    indoor = {'name': 'users/me/dataTypes/exercise/dataPoints/2', 'exercise': {
        'interval': {'startTime': '2026-02-01T08:00:00Z', 'endTime': '2026-02-01T09:00:00Z'},
        'exerciseMetadata': {'hasGps': False}}}
    content = tcx_document(''.join(tcx_point(t) for t in [
        '2026-01-31T23:59:59Z', '2026-02-01T00:00:00Z', '2026-02-01T00:01:00Z', '2026-02-01T00:01:01Z']))
    class Response:
        status_code = 200
        def __init__(self, tcx=False): self.content = content
        def raise_for_status(self): pass
        def json(self): return {'dataPoints': [overnight, overnight, indoor]}
    instances = []
    class Session:
        def __init__(self, credentials): self.calls = []; instances.append(self)
        def get(self, url, **kwargs): self.calls.append((url, kwargs)); return Response()
    secret = SimpleNamespace(access_secret_version=lambda request: SimpleNamespace(payload=SimpleNamespace(data=json.dumps({'client_id':'i','client_secret':'s','refresh_token':'r'}).encode())))
    bucket = FakeBucket(); storage_client = SimpleNamespace(bucket=lambda _: bucket)
    for _ in range(2):
        result = app.run_ingestion(config, secret, storage_client, Session)
        assert result['counts']['gps_location'] == 2
        assert result['gps_location_exports'] == {'exported': 1, 'without_gps': 1, 'no_positions': 0}
        assert result['planned_partitions'] == 1 and result['unsupported'] == []
    assert len(bucket.objects) == 1
    path = 'gps_location/year=2026/month=02/gps_location_2026-02.ndjson'
    rows = [json.loads(line) for line in bucket.objects[path][0].splitlines()]
    assert len(rows) == 2 and all(row['timestamp'].startswith('2026-02-01') for row in rows)
    for row in rows: validate_bronze_row('gps_location', row)
    for session in instances:
        assert len(session.calls) == 2
        assert session.calls[0][0].endswith('/exercise/dataPoints')
        assert '2026-01-31' in session.calls[0][1]['params']['filter']
        assert session.calls[1][0].endswith('/uuid:exportExerciseTcx')
    config['request']['dry_run'] = True
    empty = FakeBucket()
    app.run_ingestion(config, secret, SimpleNamespace(bucket=lambda _: empty), Session)
    assert empty.objects == {}


def test_gps_permission_failure_prevents_any_batch_writes():
    config = app.normalize_request(body(start_date='2026-02-01', end_date='2026-02-02', timezone='UTC', datasets=['daily_hrv', 'gps_location']))
    exercise = {'name':'users/me/dataTypes/exercise/dataPoints/123', 'exercise': {
        'interval': {'startTime':'2026-02-01T08:00:00Z', 'endTime':'2026-02-01T09:00:00Z'}, 'exerciseMetadata':{'hasGps':True}}}
    class Response:
        def __init__(self, status=200, rows=None): self.status_code = status; self.rows = rows
        def raise_for_status(self):
            if self.status_code >= 400: raise app.requests.HTTPError('private')
        def json(self): return {'dataPoints': self.rows or []}
    class Session:
        def __init__(self, credentials): pass
        def get(self, url, **kwargs):
            if ':exportExerciseTcx' in url: return Response(403)
            if '/exercise/' in url: return Response(rows=[exercise])
            return Response(rows=[{'dailyHeartRateVariability': {'date': {'year':2026,'month':2,'day':1}, 'averageHeartRateVariabilityMilliseconds':25}}])
    secret = SimpleNamespace(access_secret_version=lambda request: SimpleNamespace(payload=SimpleNamespace(data=json.dumps({'client_id':'i','client_secret':'s','refresh_token':'r'}).encode())))
    bucket = FakeBucket()
    with pytest.raises(app.IngestionError, match='location.readonly'):
        app.run_ingestion(config, secret, SimpleNamespace(bucket=lambda _: bucket), Session)
    assert bucket.objects == {}


def test_gps_merge_retains_historical_sources_and_same_route_is_not_duplicated():
    path = 'gps_location/year=2026/month=02/gps_location_2026-02.ndjson'
    old = [{'timestamp': '2026-02-01T08:00:00Z', 'latitude': 19.5, 'longitude': -99.1, 'altitude': 2200, 'data_source': source}
           for source in ['Pixel Watch', 'Fitbit']]
    bucket = FakeBucket({path: (b''.join(json.dumps(r).encode()+b'\n' for r in old), 1)})
    new = dict(old[0], data_source='Google Health TCX:123')
    for _ in range(2): app.GCSStore(bucket).merge_write('gps_location', '2026', '02', [new])
    rows = [json.loads(line) for line in bucket.objects[path][0].splitlines()]
    assert len(rows) == 3 and {r['data_source'] for r in rows} == {'Pixel Watch', 'Fitbit', 'Google Health TCX:123'}
