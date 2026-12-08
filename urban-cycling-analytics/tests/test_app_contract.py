import json
import pandas as pd
import pytest

FORBIDDEN = {"exercise_log_id", "tracking_mode", "loaded_at", "start_at_utc", "gps", "route"}
COLS = ["ride_day", "time_of_day", "distance_km", "active_duration_min", "duration_min", "avg_heart_rate"]


@pytest.fixture
def app_with(monkeypatch):
    import app
    def use(rows):
        frame = pd.DataFrame(rows, columns=COLS)
        monkeypatch.setattr(app, "get_data", lambda force=False: (frame.copy(), "unit", ""))
        return app
    return use


def test_render_returns_no_source_metadata(monkeypatch):
    monkeypatch.setenv("DASHBOARD_SOURCE", "demo")
    from src.data_loader import clear_cache
    clear_cache()
    import app
    for tab in ["overview", "consistency", "performance", "mobility"]:
        content, note, options = app.render("90 días", None, None, None, 3, tab)
        body = json.dumps(content.to_plotly_json(), default=str)
        assert not any(name in body for name in FORBIDDEN)
    assert len(options) == 3 and "demo" in note


def test_category_options_follow_observed_clock_order(app_with):
    app = app_with([["2025-01-06", c, 1, 10, 10, 100] for c in ["Noche", "Tarde", "Mañana", "Madrugada", "Otra"]])
    _, _, options = app.render("Todo", None, None, None, 3, "overview")
    assert [x["value"] for x in options] == ["Madrugada", "Mañana", "Tarde", "Noche", "Otra"]


def test_empty_range_renders_every_tab(app_with):
    app = app_with([])
    for tab in ["overview", "consistency", "performance", "mobility"]:
        content, _, _ = app.render("Personalizado", "2025-01-06", "2025-01-19", None, 3, tab)
        assert content is not None


def test_kpis_use_requested_aggregation(app_with):
    app = app_with([["2025-01-06", "Mañana", 10, 20, 30, 100], ["2025-01-07", "Mañana", 10, 40, 50, 110]])
    overview = str(app.render("Personalizado", "2025-01-06", "2025-01-19", None, 3, "overview")[0].to_plotly_json())
    mobility = str(app.render("Personalizado", "2025-01-06", "2025-01-19", None, 3, "mobility")[0].to_plotly_json())
    assert "Tiempo activo" in overview and "1.0" in overview      # 60 min = 1.0 h
    assert "Duración total media" in mobility and "40" in mobility


def test_previous_period_delta_is_shown(app_with):
    app = app_with([["2025-01-02", "Tarde", 10, 30, 30, 100], ["2025-01-12", "Tarde", 20, 30, 30, 100]])
    content, _, _ = app.render("Personalizado", "2025-01-08", "2025-01-14", None, 1, "overview")
    assert "vs periodo anterior" in str(content.to_plotly_json())


def test_synthetic_fixture_and_asset_contract():
    from pathlib import Path
    root = Path(__file__).parents[1]
    assert (root / "data" / "cycling_data.csv").is_file()
    assert (root / "assets" / "styles.css").is_file()
    assert "demo-" in (root / "data" / "cycling_data.csv").read_text()
