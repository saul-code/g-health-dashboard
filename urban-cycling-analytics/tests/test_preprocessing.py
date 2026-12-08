import pandas as pd
import pytest
from src.preprocessing import clean_raw, clean_snapshot
from src.privacy import PUBLIC_FIELDS,SNAPSHOT_MARKER

def test_manual_filter_and_dedup_loaded_latest():
    x=pd.DataFrame([{"tracking_mode":" Manual ","exercise_log_id":"a","loaded_at":"2025-01-01","start_date_local":"2025-01-01","distance_km":2},{"tracking_mode":"manual","exercise_log_id":"a","loaded_at":"2025-02-01","start_date_local":"2025-01-02","distance_km":4},{"tracking_mode":"auto","exercise_log_id":"b","start_date_local":"2025-01-01"}])
    out=clean_raw(x); assert len(out)==1 and out.iloc[0].distance_km==4

def test_requires_tracking_mode():
    with pytest.raises(ValueError): clean_raw(pd.DataFrame({"distance_km":[2]}))

def test_snapshot_marker_and_whitelist():
    with pytest.raises(ValueError): clean_snapshot(pd.DataFrame(columns=PUBLIC_FIELDS),"bad")
    assert list(clean_snapshot(pd.DataFrame([["2025-01-01","Mañana",2,30,35,120]],columns=PUBLIC_FIELDS),SNAPSHOT_MARKER).columns)==PUBLIC_FIELDS

def test_null_ids_are_not_deduplicated_and_missing_numeric_stays_null():
    x=pd.DataFrame([
        {"tracking_mode":"manual","exercise_log_id":None,"start_date_local":"2025-01-01","distance_km":None},
        {"tracking_mode":"manual","exercise_log_id":None,"start_date_local":"2025-01-01","distance_km":0},
    ])
    out=clean_raw(x)
    assert len(out)==2 and pd.isna(out.iloc[0].distance_km) and out.iloc[1].distance_km==0
