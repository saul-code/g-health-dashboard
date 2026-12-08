import pandas as pd
from src.figures import make_figures, COLORS

def frame():
    return pd.DataFrame([
      {"ride_day":"2025-01-06","time_of_day":"Mañana","distance_km":10,"active_duration_min":20,"duration_min":25,"avg_heart_rate":120},
      {"ride_day":"2025-01-07","time_of_day":"Tarde","distance_km":0,"active_duration_min":0,"duration_min":10,"avg_heart_rate":100},
      {"ride_day":"2025-01-08","time_of_day":"Noche","distance_km":15,"active_duration_min":30,"duration_min":35,"avg_heart_rate":130}])

def test_scatter_only_plots_valid_speeds_and_keeps_entity_colors():
    figs=make_figures(frame(),"2025-01-06","2025-01-19")
    pts=figs["speed_distance"].data
    assert sorted(x for t in pts for x in t.x)==[10,15]
    assert {t.name:t.marker.color for t in pts}=={"Mañana":COLORS["Mañana"],"Noche":COLORS["Noche"]}

def test_weekly_goal_emphasis_and_calendar_cover_range():
    figs=make_figures(frame(),"2025-01-06","2025-01-19",target=3)
    met,not_met,rolling=figs["weekly_distance"].data
    assert list(met.y)==[25] and list(not_met.y)==[0]
    z=figs["calendar"].data[0].z
    assert len(z)==7 and len(z[0])==2

def test_no_dual_axis():
    for fig in make_figures(frame(),"2025-01-06","2025-01-19").values():
        assert "yaxis2" not in fig.to_plotly_json()["layout"]
