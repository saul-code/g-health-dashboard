from src.privacy import PUBLIC_FIELDS

def test_allowlist_has_no_sensitive_fields():
 assert PUBLIC_FIELDS==["ride_day","time_of_day","distance_km","active_duration_min","duration_min","avg_heart_rate"]
 assert not ({"exercise_log_id","start_at_utc","gps_coordinates","route"} & set(PUBLIC_FIELDS))

def test_dash_browser_payload_and_plotly_figures_omit_source_metadata():
    import json
    from src.demo import demo_frame
    from src.preprocessing import clean_raw
    from src.figures import make_figures
    safe=clean_raw(demo_frame())
    browser_payload=safe.to_dict("records")
    encoded=json.dumps(browser_payload,ensure_ascii=False)
    for forbidden in ["exercise_log_id","tracking_mode","loaded_at","start_at_utc","gps","route"]:
        assert forbidden not in encoded
    figures=make_figures(safe,"2026-09-01","2026-11-06",3)
    serialized=json.dumps({name:fig.to_plotly_json() for name,fig in figures.items()},default=str)
    for forbidden in ["exercise_log_id","tracking_mode","loaded_at","start_at_utc","gps","route"]:
        assert forbidden not in serialized
