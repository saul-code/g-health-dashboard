import os
from datetime import timedelta

import dash_bootstrap_components as dbc
import numpy as np
import pandas as pd
from dash import Dash, Input, Output, dash_table, dcc, html

from src import figures as F
from src.data_loader import get_data
from src.insights import build_insights, pct_change
from src.metrics import enrich, in_range, kpis, period_bounds, previous_period
from src.preprocessing import TIME_ORDER

TABS = [("overview", "Resumen"), ("consistency", "Constancia"), ("performance", "Rendimiento"), ("mobility", "Viajes")]
RANGES = ["30 días", "90 días", "12 meses", "Todo", "Personalizado"]
GRAPH_CONFIG = {"displayModeBar": False, "responsive": True}


def local_today():
    return pd.Timestamp.now(tz="America/Mexico_City").tz_localize(None).normalize()


app = Dash(__name__, external_stylesheets=[dbc.themes.DARKLY], suppress_callback_exceptions=True, title="Urban Cycling Analytics",
           meta_tags=[{"name": "viewport", "content": "width=device-width, initial-scale=1"}])
server = app.server


def _control(label, component, md):
    return dbc.Col(html.Div([html.Label(label, className="ctl-label"), component], className="ctl"), xs=12, sm=6, md=md)


def layout():
    today = local_today().date()
    return dbc.Container([
        html.Header([
            html.Div([html.H1("Urban Cycling Analytics"), html.Div(id="source-note", className="source-note")]),
        ], className="page-head"),
        dbc.Row([
            _control("Periodo", dcc.Dropdown(id="range", options=RANGES, value="90 días", clearable=False, searchable=False), 3),
            _control("Fechas", dcc.DatePickerRange(id="custom", start_date=today - timedelta(days=89), end_date=today,
                                                   display_format="DD MMM YYYY", disabled=True, first_day_of_week=1), 4),
            _control("Franja del día", dcc.Dropdown(id="category", options=[], placeholder="Todas", clearable=True, searchable=False), 3),
            _control("Meta semanal", dcc.Dropdown(id="target", options=[{"label": f"{n} día{'s' if n > 1 else ''} / semana", "value": n} for n in range(1, 8)],
                                                  value=3, clearable=False, searchable=False), 2),
        ], className="toolbar g-3"),
        dcc.Tabs(id="tabs", value="overview", className="tabs", children=[dcc.Tab(label=l, value=v, className="tab", selected_className="tab--selected") for v, l in TABS]),
        dcc.Loading(html.Div(id="content"), type="dot", color=F.ACCENT, delay_show=300),
    ], fluid=True)


app.layout = layout


@app.callback(Output("custom", "start_date"), Output("custom", "end_date"), Output("custom", "disabled"), Input("range", "value"))
def sync_dates(rng):
    """Muestra las fechas reales del preset; solo 'Personalizado' habilita el selector."""
    if rng == "Personalizado":
        today = local_today()
        return (today - pd.Timedelta(days=89)).date(), today.date(), False
    df, _, _ = get_data()
    lo, hi = period_bounds(rng, None, None, local_today(), pd.to_datetime(df.ride_day).min() if len(df) else None)
    return lo.date(), hi.date(), True


# ---------- componentes ----------

def _fmt(v, dec=1, suffix=""):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "—"
    if isinstance(v, (int, np.integer)) or (dec == 0):
        return f"{v:,.0f}{suffix}"
    return f"{v:,.{dec}f}{suffix}"


def stat(label, value, unit="", delta=None, hint=None):
    """Tile de KPI. delta: % vs periodo anterior (subir = mejor)."""
    foot = []
    if delta is not None:
        up = delta >= 0
        foot.append(html.Span([html.Span("▲ " if up else "▼ "), f"{abs(delta):.0f}%"], className=f"delta {'up' if up else 'down'}"))
        foot.append(html.Span(" vs periodo anterior", className="delta-ctx"))
    elif hint:
        foot.append(html.Span(hint, className="delta-ctx"))
    return dbc.Col(html.Div([
        html.Div(label, className="stat-label"),
        html.Div([html.Span(value, className="stat-value"), html.Span(f" {unit}" if unit else "", className="stat-unit")]),
        html.Div(foot, className="stat-foot"),
    ], className="stat"), xs=6, md=4, xl=2)


def chart(title, subtitle, fig, md=12):
    return dbc.Col(html.Div([
        html.Div([html.H3(title), html.P(subtitle)], className="card-head"),
        dcc.Graph(figure=fig, config=GRAPH_CONFIG),
    ], className="panel"), xs=12, lg=md)


def insights_panel(items):
    return html.Div([
        html.H3("Lo que dicen tus datos"),
        html.Ul([html.Li([html.Span(icon, className="ins-icon"), html.Span(text)]) for icon, text in items], className="insights"),
    ], className="panel insights-panel")


def records_table(d):
    def rows(frame, col, unit):
        top = frame.dropna(subset=[col]).nlargest(3, col)
        return [html.Tr([html.Td(f"{r[col]:.1f} {unit}", className="num"), html.Td(r.ride_day.strftime("%d %b %Y")), html.Td(r.time_of_day)]) for _, r in top.iterrows()]
    return html.Div([
        html.Div([html.H3("Récords del periodo"), html.P("Tus tres mejores viajes por distancia y por velocidad.")], className="card-head"),
        dbc.Row([
            dbc.Col([html.H4("Más largos"), html.Table(html.Tbody(rows(d, "distance_km", "km")), className="rec")], md=6),
            dbc.Col([html.H4("Más rápidos"), html.Table(html.Tbody(rows(d, "speed_kmh", "km/h")), className="rec")], md=6),
        ]),
    ], className="panel")


def rides_table(d):
    t = d.sort_values("ride_day", ascending=False).copy()
    t["ride_day"] = t.ride_day.dt.strftime("%Y-%m-%d")
    names = {"ride_day": "Día", "time_of_day": "Franja", "distance_km": "Distancia · km", "active_duration_min": "Tiempo activo · min",
             "speed_kmh": "Velocidad · km/h", "avg_heart_rate": "FC promedio · bpm"}
    return html.Div([
        html.Div([html.H3("Todos los viajes"), html.P("Ordena o filtra cualquier columna.")], className="card-head"),
        dash_table.DataTable(data=t[list(names)].round(1).to_dict("records"), columns=[{"name": v, "id": k, "type": "numeric" if k not in ("ride_day", "time_of_day") else "text"} for k, v in names.items()],
                             page_size=12, sort_action="native", filter_action="native", style_as_list_view=True,
                             style_table={"overflowX": "auto"},
                             style_header={"backgroundColor": F.SURFACE, "color": F.MUTED, "fontWeight": 600, "borderBottom": f"1px solid {F.BASELINE}"},
                             style_cell={"backgroundColor": F.SURFACE, "color": F.INK, "border": "none", "borderBottom": f"1px solid {F.GRID}",
                                         "fontFamily": F.FONT, "fontSize": 13, "padding": "8px 10px", "fontVariantNumeric": "tabular-nums"},
                             style_filter={"backgroundColor": "#222220", "color": F.INK}),
    ], className="panel")


# ---------- callback principal ----------

@app.callback(Output("content", "children"), Output("source-note", "children"), Output("category", "options"),
              Input("range", "value"), Input("custom", "start_date"), Input("custom", "end_date"),
              Input("category", "value"), Input("target", "value"), Input("tabs", "value"))
def render(rng, start, end, category, target, tab):
    df, source, updated = get_data()  # caché: BigQuery se consulta una vez por TTL, no por interacción
    goal = int(target or 3)
    data_min = pd.to_datetime(df.ride_day).min() if len(df) else None
    lo, hi = period_bounds(rng, start, end, local_today(), data_min)

    in_period = in_range(df, lo, hi)
    observed = list(in_period.time_of_day.dropna().unique())
    options = [{"label": c, "value": c} for c in [c for c in TIME_ORDER if c in observed] + sorted(c for c in observed if c not in TIME_ORDER)]
    cur = in_period[in_period.time_of_day == category] if category else in_period

    prev_k = None
    if rng != "Todo":
        plo, phi = previous_period(lo, hi)
        prev = in_range(df, plo, phi)
        prev = prev[prev.time_of_day == category] if category else prev
        prev_k = kpis(prev, goal, plo, phi)

    k = kpis(cur, goal, lo, hi)
    d = enrich(cur)
    d["speed_kmh"] = d.speed_kmh.astype(float)
    figs = F.make_figures(cur, lo, hi, goal, k["speed"])
    dl = (lambda key: pct_change(k[key], prev_k[key]) if prev_k else None)
    label = "BigQuery" if source in ("bigquery", "snapshot") else source
    note = f"Viajes manuales · {lo:%d %b %Y} – {hi:%d %b %Y} · Fuente: {label}" + (f" · Actualizado {updated}" if updated else "")

    if tab == "consistency":
        comp = f"{k['compliance']:.0f}" if k["compliance"] is not None else "—"
        body = [
            dbc.Row([
                stat("Semanas con meta", comp, "%", hint=f"{k['goal_weeks']} de {k['complete_weeks']} semanas completas"),
                stat("Racha actual", _fmt(k["current_streak"]), "sem", hint=f"Máxima: {k['streak']} sem"),
                stat("Días activos", _fmt(k["days"]), delta=dl("days")),
                stat("Viajes / semana", _fmt(k["weekly_rides_avg"]), hint="semanas completas"),
                stat("km / semana", _fmt(k["weekly_distance_avg"]), hint="semanas completas"),
                stat("Semanas sin viaje", _fmt(k["zero_weeks"]), hint="dentro del periodo"),
            ], className="g-3 stats"),
            dbc.Row([chart("¿Cumpliste la meta cada semana?", f"Días con al menos un viaje. Azul = alcanzaste {goal} días.", figs["days_vs_goal"])], className="g-3"),
            dbc.Row([chart("Calendario de actividad", "Cada cuadro es un día; más claro = más kilómetros. Gris = sin viaje.", figs["calendar"])], className="g-3"),
        ]
    elif tab == "performance":
        body = [
            dbc.Row([
                stat("Velocidad global", _fmt(k["speed"]), "km/h", delta=dl("speed")),
                stat("Viaje más rápido", _fmt(d.speed_kmh.max()), "km/h"),
                stat("Viaje más largo", _fmt(k["max_ride"]), "km"),
                stat("P75 distancia", _fmt(k["p75"]), "km", hint="3 de cada 4 viajes miden menos"),
                stat("FC promedio", _fmt(k["avg_hr"], 0), "bpm", hint="ponderada por duración"),
                stat("Duración media", _fmt(k["active_avg"], 0), "min", hint="tiempo activo por viaje"),
            ], className="g-3 stats"),
            dbc.Row([chart("¿Vas más rápido?", "Velocidad semanal = km totales / horas activas. La línea punteada es el promedio del periodo.", figs["speed_trend"])], className="g-3"),
            dbc.Row([
                chart("Distancia vs velocidad", "Cada punto es un viaje, coloreado por franja del día.", figs["speed_distance"], 6),
                chart("Esfuerzo: FC vs velocidad", "Si los puntos azules quedan más a la derecha y abajo, vas más rápido con menos esfuerzo. Tendencia exploratoria.", figs["hr_speed"], 6),
            ], className="g-3"),
            dbc.Row([dbc.Col(records_table(d), xs=12)], className="g-3"),
        ]
    elif tab == "mobility":
        body = [
            dbc.Row([
                stat("Distancia media", _fmt(k["mean_distance"]), "km", delta=dl("mean_distance")),
                stat("Tiempo activo medio", _fmt(k["active_avg"], 0), "min"),
                stat("Duración total media", _fmt(k["duration_avg"], 0), "min", hint="incluye pausas"),
                stat("Viaje más largo", _fmt(k["max_ride"]), "km"),
            ], className="g-3 stats"),
            dbc.Row([
                chart("¿Qué tan largos son tus viajes?", "Distribución de distancia por viaje.", figs["distance_hist"], 6),
                chart("¿Cuánto duran?", "Distribución del tiempo activo por viaje.", figs["duration_hist"], 6),
            ], className="g-3"),
            dbc.Row([dbc.Col(rides_table(d), xs=12)], className="g-3"),
        ]
    else:
        hours = k["active"] / 60 if k["active"] else 0
        body = [
            dbc.Row([
                stat("Distancia total", _fmt(k["distance"]), "km", delta=dl("distance")),
                stat("Viajes", _fmt(k["rides"]), delta=dl("rides")),
                stat("Días activos", _fmt(k["days"]), delta=dl("days")),
                stat("Tiempo activo", _fmt(hours), "h", delta=dl("active")),
                stat("Velocidad global", _fmt(k["speed"]), "km/h", delta=dl("speed")),
                stat("Racha actual", _fmt(k["current_streak"]), "sem", hint=f"meta de {goal} días/semana"),
            ], className="g-3 stats"),
            insights_panel(build_insights(cur, lo, hi, goal, k, prev_k)),
            dbc.Row([chart("Distancia por semana", f"Azul = semanas en que rodaste al menos {goal} días. La línea naranja suaviza la tendencia (promedio de 4 semanas).", figs["weekly_distance"])], className="g-3"),
            dbc.Row([
                chart("¿Cuándo ruedas?", "Kilómetros por franja del día y su porcentaje del total.", figs["time_of_day"], 6),
                chart("¿Qué días ruedas?", "Viajes por día de la semana; resaltado tu día más frecuente.", figs["weekday"], 6),
            ], className="g-3"),
        ]
    return html.Div(body), note, options


if __name__ == "__main__":
    app.run(debug=os.getenv("DEBUG", "false").lower() == "true", host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
