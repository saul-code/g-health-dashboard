import pandas as pd
from src.figures import ACCENT, CONTEXT_DOT, make_figures

def frame():
    return pd.DataFrame([
      {"ride_day":"2025-01-06","time_of_day":"Mañana","distance_km":10,"active_duration_min":20,"duration_min":25,"avg_heart_rate":120},
      {"ride_day":"2025-01-07","time_of_day":"Tarde","distance_km":0,"active_duration_min":0,"duration_min":10,"avg_heart_rate":100},
      {"ride_day":"2025-01-08","time_of_day":"Noche","distance_km":15,"active_duration_min":30,"duration_min":35,"avg_heart_rate":130}])

def test_overview_tab_builds_only_overview_figures_and_goal_emphasis():
    figs=make_figures(frame(),"2025-01-06","2025-01-19",target=3,tab="overview")
    assert set(figs)=={"weekly_distance","calendar"}
    met,not_met,rolling=figs["weekly_distance"].data
    assert list(met.y)==[25] and list(not_met.y)==[0]
    z=figs["calendar"].data[0].z
    assert len(z)==7 and len(z[0])==2

def test_performance_tab_builds_only_performance_figures_and_filters_valid_hr_speed():
    df=pd.concat([
        frame(),
        pd.DataFrame([{"ride_day":"2024-11-01","time_of_day":"Mañana","distance_km":20,"active_duration_min":60,"duration_min":65,"avg_heart_rate":115}]),
    ],ignore_index=True)
    figs=make_figures(df,"2024-11-01","2025-01-19",tab="performance")
    assert set(figs)=={"speed_trend","hr_speed"}
    pts=figs["hr_speed"].data
    assert len(pts)==2
    assert pts[0].marker.color==CONTEXT_DOT and list(pts[0].x)==[20.0]
    assert pts[1].marker.color==ACCENT and sorted(pts[1].x)==[30.0,30.0]

def test_no_dual_axis():
    figs=make_figures(frame(),"2025-01-06","2025-01-19")
    assert set(figs)=={"weekly_distance","calendar","speed_trend","hr_speed"}
    for fig in figs.values():
        assert "yaxis2" not in fig.to_plotly_json()["layout"]
