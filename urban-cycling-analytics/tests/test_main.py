import importlib

def _call(monkeypatch, host):
    monkeypatch.setenv("DASHBOARD_PUBLIC_URL", "https://urban-cycling-analytics-x-uc.a.run.app")
    import main; importlib.reload(main)
    from werkzeug.test import EnvironBuilder
    from werkzeug.wrappers import Request
    env = EnvironBuilder(path="/", headers={"Host": host}).get_environ()
    return main.dashboard(Request(env))

def test_cloudfunctions_url_redirects_to_run_app(monkeypatch):
    r = _call(monkeypatch, "us-central1-proyecto-personal-454101.cloudfunctions.net")
    assert r.status_code == 302 and r.headers["Location"] == "https://urban-cycling-analytics-x-uc.a.run.app/"

def test_run_app_url_serves_dashboard(monkeypatch):
    r = _call(monkeypatch, "urban-cycling-analytics-x-uc.a.run.app")
    assert r.status_code == 200
