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

TABS = [("overview", "Resumen"), ("performance", "Rendimiento y viajes")]
RANGE_OPTIONS = [
    {"label": "30d", "value": "30 días"},
    {"label": "90d", "value": "90 días"},
    {"label": "12m", "value": "12 meses"},
    {"label": "Todo", "value": "Todo"},
    {"label": "Personalizado", "value": "Personalizado"},
]
GRAPH_CONFIG = {"displayModeBar": False, "responsive": True}


def local_today():
    return pd.Timestamp.now(tz="America/Mexico_City").tz_localize(None).normalize()


app = Dash(__name__, external_stylesheets=[dbc.themes.DARKLY], suppress_callback_exceptions=True, title="Urban Cycling Analytics",
           meta_tags=[{"name": "viewport", "content": "width=device-width, initial-scale=1"}])
server = app.server


def _control(label, component, md=None, **col_kwargs):
    if md is not None:
        col_kwargs.setdefault("md", md)
    return dbc.Col(html.Div([html.Label(label, className="ctl-label"), component], className="ctl"), **col_kwargs)


def layout():
    today = local_today().date()
    return dbc.Container([
        html.Header([
            html.Div([html.H1("Urban Cycling Analytics"), html.Div(id="source-note", className="source-note")]),
        ], className="page-head"),
        dbc.Row([
            _control("Periodo", dbc.RadioItems(id="range", options=RANGE_OPTIONS, value="90 días", className="range-pills",
                                               inputClassName="range-pill-input", labelClassName="range-pill",
                                               labelCheckedClassName="range-pill--active"), xs=12, lg="auto"),
            _control("Fechas", dcc.DatePickerRange(id="custom", start_date=today - timedelta(days=89), end_date=today,
                                                   display_format="DD MMM YYYY", first_day_of_week=1),
                     id="custom-wrap", style={"display": "none"}, xs=12, sm=6, lg="auto"),
            _control("Franja del día", dcc.Dropdown(id="category", options=[], placeholder="Todas", clearable=True, searchable=False),
                     xs=12, sm=6, md=4, lg=3),
            _control("Meta semanal", dcc.Dropdown(id="target", options=[{"label": f"{n} día{'s' if n > 1 else ''} / semana", "value": n} for n in range(1, 8)],
                                                  value=3, clearable=False, searchable=False),
                     xs=12, sm=6, md=4, lg=2),
        ], className="toolbar g-3 align-items-end"),
        dcc.Tabs(id="tabs", value="overview", className="tabs", children=[dcc.Tab(label=l, value=v, className="tab", selected_className="tab--selected") for v, l in TABS]),
        dcc.Loading(html.Div(id="content"), type="dot", color=F.ACCENT, delay_show=300),
    ], fluid=True)


app.layout = layout


@app.callback(Output("custom", "start_date"), Output("custom", "end_date"), Output("custom-wrap", "style"), Input("range", "value"))
def sync_dates(rng):
    """Muestra el selector de fechas solo cuando se elige 'Personalizado'."""
    if rng == "Personalizado":
        today = local_today()
        return (today - pd.Timedelta(days=89)).date(), today.date(), {}
    df, _, _ = get_data()
    lo, hi = period_bounds(rng, None, None, local_today(), pd.to_datetime(df.ride_day).min() if len(df) else None)
    return lo.date(), hi.date(), {"display": "none"}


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
    return html.Div([
        html.Div(label, className="stat-label"),
        html.Div([html.Span(value, className="stat-value"), html.Span(f" {unit}" if unit else "", className="stat-unit")]),
        html.Div(foot, className="stat-foot"),
    ], className="stat")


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
    if d.dropna(subset=["distance_km"]).empty and d.dropna(subset=["speed_kmh"]).empty:
        return html.Div([
            html.Div([html.H3("Récords del periodo"), html.P("Tus tres mejores viajes por distancia y por velocidad.")], className="card-head"),
            html.P("Sin viajes suficientes en este periodo.", className="empty-note"),
        ], className="panel")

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
                             page_size=10, sort_action="native", filter_action="native", style_as_list_view=True,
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
    active_tab = tab if tab in ("overview", "performance") else "overview"
    figs = F.make_figures(cur, lo, hi, goal, k["speed"], tab=active_tab)
    dl = (lambda key: pct_change(k[key], prev_k[key]) if prev_k else None)
    label = "BigQuery" if source in ("bigquery", "snapshot") else source
    note = f"Viajes manuales · {lo:%d %b %Y} – {hi:%d %b %Y} · Fuente: {label}" + (f" · Actualizado {updated}" if updated else "")

    if active_tab == "performance":
        body = [
            html.Div([
                stat("Velocidad global", _fmt(k["speed"]), "km/h", delta=dl("speed"),
                     hint=f"Máx: {_fmt(d.speed_kmh.max())} km/h" if d.speed_kmh.notna().any() else None),
                stat("Distancia media", _fmt(k["mean_distance"]), "km", delta=dl("mean_distance")),
                stat("Tiempo activo medio", _fmt(k["active_avg"], 0), "min",
                     hint=f"Total medio: {_fmt(k['duration_avg'], 0)} min (con pausas)" if pd.notna(k["duration_avg"]) else "por viaje"),
                stat("FC promedio", _fmt(k["avg_hr"], 0), "bpm", hint="ponderada por duración"),
                stat("Viaje más largo", _fmt(k["max_ride"]), "km",
                     hint=f"P75: {_fmt(k['p75'])} km" if pd.notna(k["p75"]) else None),
            ], className="stats-grid"),
            dbc.Row([
                chart("¿Vas más rápido?", "Velocidad semanal = km totales / horas activas. La línea punteada es el promedio del periodo.", figs["speed_trend"], 6),
                chart("Esfuerzo: FC vs velocidad", "Cada punto es un viaje; azul = últimos 28 días. Más a la derecha y abajo = más velocidad con menor esfuerzo.", figs["hr_speed"], 6),
            ], className="g-3"),
            dbc.Row([dbc.Col(records_table(d), xs=12)], className="g-3"),
            dbc.Row([dbc.Col(rides_table(d), xs=12)], className="g-3"),
        ]
    else:
        hours = k["active"] / 60 if k["active"] else 0
        comp = f"{k['compliance']:.0f}" if k["compliance"] is not None else "—"
        body = [
            html.Div([
                stat("Distancia total", _fmt(k["distance"]), "km", delta=dl("distance"),
                     hint=f"{_fmt(k['weekly_distance_avg'])} km/sem" if pd.notna(k["weekly_distance_avg"]) else None),
                stat("Viajes", _fmt(k["rides"]), delta=dl("rides"), hint=f"{k['days']} días activos"),
                stat("Tiempo activo", _fmt(hours), "h", delta=dl("active")),
                stat("Semanas con meta", comp, "%", hint=f"{k['goal_weeks']} de {k['complete_weeks']} semanas completas"),
                stat("Racha actual", _fmt(k["current_streak"]), "sem", hint=f"Máxima: {k['streak']} sem · {k['days']} días activos"),
            ], className="stats-grid"),
            insights_panel(build_insights(cur, lo, hi, goal, k, prev_k, limit=3)),
            dbc.Row([chart("Distancia por semana", f"Azul = semanas en que rodaste al menos {goal} días. La línea naranja suaviza la tendencia (promedio de 4 semanas).", figs["weekly_distance"])], className="g-3"),
            dbc.Row([chart("Calendario de actividad", "Cada cuadro es un día; más claro = más kilómetros. Gris = sin viaje.", figs["calendar"])], className="g-3"),
        ]
    return html.Div(body), note, options


if __name__ == "__main__":
    app.run(debug=os.getenv("DEBUG", "false").lower() == "true", host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
