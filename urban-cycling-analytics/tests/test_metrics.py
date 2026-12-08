import pandas as pd
import pytest
from src.metrics import weekly,kpis,enrich

def frame():
 return pd.DataFrame([{"ride_day":"2025-01-06","time_of_day":"Mañana","distance_km":10,"active_duration_min":60,"duration_min":70,"avg_heart_rate":120},{"ride_day":"2025-01-06","time_of_day":"Tarde","distance_km":20,"active_duration_min":60,"duration_min":80,"avg_heart_rate":140},{"ride_day":"2025-01-19","time_of_day":"Noche","distance_km":None,"active_duration_min":0,"duration_min":0,"avg_heart_rate":None}])

def test_global_weighted_speed_and_multiple_rides_day():
 m=kpis(frame()); assert m['rides']==3 and m['days']==2 and m['speed']==15

def test_weekly_empty_slots_and_nan_speed():
 w=weekly(frame(),"2025-01-06","2025-01-19"); assert len(w)==2 and w.iloc[0].distance_km==30 and pd.isna(w.iloc[1].distance_km)
 assert pd.isna(enrich(frame()).iloc[2].speed_kmh)

def test_zero_duration_has_no_speed_and_week_has_missing_days_as_zero():
    x=pd.DataFrame([{"ride_day":"2025-01-06","time_of_day":"Mañana","distance_km":3,"active_duration_min":0,"duration_min":4,"avg_heart_rate":100}])
    assert pd.isna(enrich(x).iloc[0].speed_kmh)
    w=weekly(x,"2025-01-06","2025-01-19")
    assert len(w)==2 and w.iloc[1].ride_days==0 and w.iloc[1].distance_km==0

def test_heart_rate_without_positive_duration_uses_observed_mean():
    x=pd.DataFrame([
       {"ride_day":"2025-01-06","time_of_day":"Mañana","distance_km":3,"active_duration_min":0,"duration_min":4,"avg_heart_rate":100},
       {"ride_day":"2025-01-07","time_of_day":"Mañana","distance_km":3,"active_duration_min":0,"duration_min":4,"avg_heart_rate":120}])
    assert kpis(x)["avg_hr"]==110

def test_weekly_range_is_independent_of_category_rows_and_partial_weeks_excluded():
    x=pd.DataFrame([{"ride_day":"2025-01-07","time_of_day":"Mañana","distance_km":5,"active_duration_min":30,"duration_min":35,"avg_heart_rate":100}])
    w=weekly(x,"2025-01-06","2025-01-19")
    m=kpis(x,target=1,start="2025-01-06",end="2025-01-19")
    assert list(w.week_start.dt.strftime("%Y-%m-%d"))==["2025-01-06","2025-01-13"]
    assert m["complete_weeks"]==2 and m["compliance"]==50 and m["streak"]==1

def test_max_streak_and_empty_category_weeks():
    x=pd.DataFrame([{"ride_day":d,"time_of_day":"Mañana","distance_km":1,"active_duration_min":10,"duration_min":10,"avg_heart_rate":100} for d in ["2025-01-06","2025-01-13","2025-01-27"]])
    m=kpis(x,target=1,start="2025-01-06",end="2025-02-02")
    assert m["streak"]==2  # longest run, not only the trailing run
    empty=x.iloc[0:0]
    w=weekly(empty,"2025-01-06","2025-01-19")
    assert len(w)==2 and (w.ride_days==0).all()
    assert kpis(empty,target=1,start="2025-01-06",end="2025-01-19")["compliance"]==0

def test_kpi_p75_is_quantile_of_trips_not_mean_of_monthly_quantiles():
    x=pd.DataFrame([{"ride_day":"2025-01-01","time_of_day":"Mañana","distance_km":v,"active_duration_min":10,"duration_min":10,"avg_heart_rate":100} for v in [1,2,3,100]])
    assert kpis(x)["p75"]==27.25

def test_weekly_missing_distance_stays_missing_when_a_ride_has_no_distance():
    x=pd.DataFrame([{"ride_day":"2025-01-06","time_of_day":"Mañana","distance_km":None,"active_duration_min":30,"duration_min":30,"avg_heart_rate":100}])
    w=weekly(x,"2025-01-06","2025-01-12")
    assert pd.isna(w.iloc[0].distance_km)

def test_per_trip_average_durations_are_separate_from_total():
    x=pd.DataFrame([
      {"ride_day":"2025-01-06","time_of_day":"Mañana","distance_km":10,"active_duration_min":20,"duration_min":30,"avg_heart_rate":100},
      {"ride_day":"2025-01-07","time_of_day":"Mañana","distance_km":10,"active_duration_min":40,"duration_min":50,"avg_heart_rate":110}])
    m=kpis(x)
    assert m["active"]==60 and m["active_avg"]==30
    assert m["duration"]==80 and m["duration_avg"]==40

def test_week_averages_exclude_partial_weeks_in_range():
    x=pd.DataFrame([
      {"ride_day":d,"time_of_day":"Mañana","distance_km":10,"active_duration_min":20,"duration_min":30,"avg_heart_rate":100}
      for d in ["2025-01-07","2025-01-13","2025-01-20"]])
    m=kpis(x,start="2025-01-07",end="2025-02-02")
    assert m["complete_weeks"]==3
    assert m["weekly_rides_avg"]==pytest.approx(2/3)
    assert m["weekly_distance_avg"]==pytest.approx(20/3)
