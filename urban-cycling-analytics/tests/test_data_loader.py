import pandas as pd
import pytest
from src import data_loader as dl

def test_get_data_queries_source_once_within_ttl(monkeypatch):
    calls=[]
    monkeypatch.setenv("DASHBOARD_SOURCE","bigquery")
    monkeypatch.setenv("DASHBOARD_CACHE_TTL_SECONDS","3600")
    monkeypatch.setattr(dl,"_query_bigquery",lambda: calls.append(1) or (pd.DataFrame({"ride_day":["2025-01-01"]}),"bigquery","x"))
    dl.clear_cache()
    for _ in range(5):
        frame,_,_=dl.get_data()
        frame["ride_day"]="mutated"   # una copia: no contamina el caché
    assert len(calls)==1 and dl.get_data()[0].ride_day.iloc[0]=="2025-01-01"
    dl.get_data(force=True); assert len(calls)==2
    dl.clear_cache()

def test_table_name_is_validated(monkeypatch):
    monkeypatch.setenv("DASHBOARD_BQ_TABLE","proj-123456.silver.t`; DROP TABLE x --")
    with pytest.raises(ValueError): dl.bq_table()
    monkeypatch.setenv("DASHBOARD_BQ_TABLE","proyecto-personal-454101.silver.exercise_cycling")
    assert dl.bq_table()=="proyecto-personal-454101.silver.exercise_cycling"

def test_sql_projects_only_allowlisted_columns():
    sql=dl.bq_sql(dl.DEFAULT_TABLE).split("FROM")[0]
    for col in ["exercise_log_id","start_at_utc","loaded_at","start_hour_local"]:
        assert col not in sql
