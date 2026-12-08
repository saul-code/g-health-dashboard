import os

from werkzeug.wrappers import Response
from werkzeug.utils import redirect

from app import server

# Dash pide sus recursos a la raíz del dominio (/_dash-*). En la URL de Cloud Functions
# (…cloudfunctions.net/urban-cycling-analytics) esa raíz no es esta función y la app se queda
# en "Loading…". Por eso esa URL redirige a la URL run.app del servicio (protegida por IAP).
PUBLIC_URL = os.getenv("DASHBOARD_PUBLIC_URL", "").rstrip("/")


def _host(environ):
    return (environ.get("HTTP_X_FORWARDED_HOST") or environ.get("HTTP_HOST") or "").split(",")[0].strip().lower()


def dashboard(request):
    if PUBLIC_URL and _host(request.environ).endswith("cloudfunctions.net"):
        return redirect(PUBLIC_URL + "/", code=302)
    return Response.from_app(server, request.environ)
