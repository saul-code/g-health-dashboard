"""Figuras Plotly con un tema propio: marcas finas, grid recesivo, color por función.

- Énfasis: lo que importa (semana que cumple meta, viajes recientes) en azul; el contexto en gris.
- Categórico: la franja del día siempre tiene el mismo color, en todas las gráficas.
- Secuencial: el calendario usa una sola rampa azul (más claro = más km).
"""
import numpy as np
import pandas as pd
import plotly.graph_objects as go

from .metrics import enrich, weekly
from .preprocessing import TIME_ORDER

SURFACE = "#1a1a19"
INK = "#f0efec"
INK_2 = "#c3c2b7"
MUTED = "#898781"
GRID = "#2c2c2a"
BASELINE = "#383835"
ACCENT = "#3987e5"       # serie principal / énfasis
CONTEXT = "#55544f"      # de-énfasis (barras)
CONTEXT_DOT = "#77766f"  # de-énfasis (puntos, necesitan más contraste)
SECOND = "#d95926"       # segunda serie (promedio móvil, referencia)
EMPTY_DAY = "#242422"
COLORS = {"Mañana": "#3987e5", "Tarde": "#d95926", "Noche": "#199e70", "Madrugada": "#c98500", "Sin clasificar": MUTED}
SEQ = [[0, "#104281"], [0.35, "#256abf"], [0.7, "#5598e7"], [1, "#b7d3f6"]]
WEEKDAYS = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]
FONT = "system-ui, -apple-system, 'Segoe UI', sans-serif"


def _style(fig, height=320, legend=True):
    fig.update_layout(
        height=height, paper_bgcolor=SURFACE, plot_bgcolor=SURFACE,
        font={"family": FONT, "color": INK_2, "size": 12},
        margin={"l": 48, "r": 16, "t": 12, "b": 36},
        showlegend=legend, bargap=0.25,
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "xanchor": "left", "x": 0, "font": {"color": INK_2}, "bgcolor": "rgba(0,0,0,0)"},
        hoverlabel={"bgcolor": "#262624", "bordercolor": BASELINE, "font": {"color": INK, "family": FONT}},
        hovermode="closest",
    )
    fig.update_xaxes(showgrid=False, linecolor=BASELINE, tickfont={"color": MUTED}, zeroline=False, title_font={"color": MUTED, "size": 11})
    fig.update_yaxes(gridcolor=GRID, linecolor=BASELINE, tickfont={"color": MUTED}, zeroline=False, title_font={"color": MUTED, "size": 11})
    return fig


def _ordered_categories(values):
    observed = list(pd.Series(values).dropna().unique())
    return [c for c in TIME_ORDER if c in observed] + sorted(c for c in observed if c not in TIME_ORDER)


def _week_label(s):
    return pd.to_datetime(s).dt.strftime("%d %b")


def weekly_distance(w, target, end=None):
    met = w.ride_days >= target
    partial = (w.week_start + pd.Timedelta(days=6)) > pd.Timestamp(end) if end is not None else pd.Series(False, index=w.index)
    fig = go.Figure()
    for mask, name, color, pattern in [(met & ~partial, f"Semana con meta (≥{target} días)", ACCENT, ""),
                                       (~met & ~partial, "Semana sin meta", CONTEXT, ""),
                                       (partial, "Semana en curso", CONTEXT, "/")]:
        sub = w[mask]
        if mask.sum() == 0 and pattern:
            continue
        fill = ACCENT if pattern and len(sub) and (sub.ride_days >= target).all() else color
        fig.add_bar(x=sub.week_start, y=sub.distance_km.fillna(0), name=name,
                    marker={"color": fill, "cornerradius": 4, "pattern": {"shape": pattern, "fgcolor": INK_2, "fgopacity": 0.35, "size": 6}},
                    customdata=np.stack([_week_label(sub.week_start), sub.ride_days, sub.rides], axis=-1) if len(sub) else None,
                    hovertemplate="Semana del %{customdata[0]}<br><b>%{y:.1f} km</b> · %{customdata[1]} días · %{customdata[2]} viajes<extra></extra>")
    fig.add_scatter(x=w.week_start, y=w.rolling_4_week_km, name="Promedio 4 semanas", mode="lines",
                    line={"color": SECOND, "width": 2, "shape": "spline", "smoothing": 0.6},
                    hovertemplate="Promedio 4 semanas: %{y:.1f} km<extra></extra>")
    fig.update_layout(barmode="overlay")
    fig.update_yaxes(title_text="km", rangemode="tozero")
    return _style(fig, 320)


def calendar(d, lo, hi):
    days = pd.date_range(lo, hi, freq="D")
    daily = d.groupby("ride_day").agg(km=("distance_km", lambda s: s.sum(min_count=1)), rides=("ride_day", "size"))
    cal = pd.DataFrame({"day": days}).set_index("day").join(daily).reset_index()
    cal["rides"] = cal.rides.fillna(0).astype(int)
    cal["km_plot"] = np.where(cal.rides > 0, cal.km.fillna(0.1).clip(lower=0.1), 0)
    cal["week"] = cal.day.dt.to_period("W-SUN").dt.start_time
    cal["dow"] = cal.day.dt.weekday
    cal["label"] = cal.day.dt.strftime("%a %d %b %Y")
    cal["txt"] = np.where(cal.rides > 0, cal.km.fillna(0).round(1).astype(str) + " km · " + cal.rides.astype(str) + " viaje(s)", "Sin viaje")
    weeks = sorted(cal.week.unique())
    z = np.full((7, len(weeks)), np.nan)
    text = np.full((7, len(weeks)), "", dtype=object)
    widx = {wk: i for i, wk in enumerate(weeks)}
    for r in cal.itertuples():
        z[r.dow, widx[r.week]] = r.km_plot
        text[r.dow, widx[r.week]] = f"{r.label}<br><b>{r.txt}</b>"
    zmax = max(float(np.nanmax(z)) if np.isfinite(z).any() else 1, 1)
    # 0 km (sin viaje) toma un gris; >0 entra en la rampa azul.
    eps = 0.001
    scale = [[0, EMPTY_DAY], [eps, EMPTY_DAY]] + [[eps + (1 - eps) * p, c] for p, c in SEQ]
    fig = go.Figure(go.Heatmap(z=z, x=weeks, y=WEEKDAYS, text=text, hovertemplate="%{text}<extra></extra>",
                               colorscale=scale, zmin=0, zmax=zmax, xgap=3, ygap=3,
                               colorbar={"title": {"text": "km", "font": {"color": MUTED}}, "thickness": 10, "len": 0.9, "tickfont": {"color": MUTED}, "outlinewidth": 0}))
    fig.update_yaxes(autorange="reversed", showgrid=False)
    fig.update_xaxes(tickformat="%d %b", showline=False)
    return _style(fig, 230, legend=False)


def time_of_day_bars(d):
    cats = _ordered_categories(d.time_of_day)
    g = d.groupby("time_of_day").agg(km=("distance_km", "sum"), rides=("ride_day", "size")).reindex(cats).fillna(0)
    total = g.km.sum() or 1
    g = g.iloc[::-1]
    fig = go.Figure(go.Bar(y=g.index, x=g.km, orientation="h", marker={"color": [COLORS.get(c, MUTED) for c in g.index], "cornerradius": 4},
                           text=[f"{km:.0f} km · {km / total * 100:.0f}%" for km in g.km], textposition="outside", textfont={"color": INK_2},
                           customdata=g.rides, hovertemplate="%{y}<br><b>%{x:.1f} km</b> · %{customdata:.0f} viajes<extra></extra>", cliponaxis=False))
    fig.update_xaxes(showgrid=False, showticklabels=False, range=[0, g.km.max() * 1.35 if g.km.max() else 1])
    fig.update_yaxes(showgrid=False, tickfont={"color": INK_2})
    return _style(fig, 220, legend=False)


def weekday_bars(d):
    counts = d.ride_day.dt.weekday.value_counts().reindex(range(7), fill_value=0)
    km = d.groupby(d.ride_day.dt.weekday).distance_km.sum().reindex(range(7), fill_value=0)
    top = counts.max()
    colors = [ACCENT if c == top and c > 0 else CONTEXT for c in counts]
    fig = go.Figure(go.Bar(x=WEEKDAYS, y=counts, marker={"color": colors, "cornerradius": 4}, customdata=km,
                           text=counts.where(counts > 0, ""), textposition="outside", textfont={"color": INK_2}, cliponaxis=False,
                           hovertemplate="%{x}<br><b>%{y} viajes</b> · %{customdata:.1f} km<extra></extra>"))
    fig.update_yaxes(showgrid=False, showticklabels=False, range=[0, max(top, 1) * 1.25])
    return _style(fig, 220, legend=False)


def days_vs_goal(w, target):
    met = w.ride_days >= target
    fig = go.Figure(go.Bar(x=w.week_start, y=w.ride_days, marker={"color": np.where(met, ACCENT, CONTEXT).tolist(), "cornerradius": 4},
                           customdata=_week_label(w.week_start), hovertemplate="Semana del %{customdata}<br><b>%{y} días activos</b><extra></extra>", showlegend=False))
    fig.add_hline(y=target, line={"color": SECOND, "width": 2, "dash": "dash"}, annotation_text=f"Meta: {target} días",
                  annotation_position="top left", annotation_font={"color": INK_2})
    fig.update_yaxes(title_text="días", range=[0, 7.4], dtick=1)
    return _style(fig, 280, legend=False)


def speed_trend(w, global_speed):
    fig = go.Figure(go.Scatter(x=w.week_start, y=w.avg_speed_kmh, mode="lines+markers", name="Velocidad semanal", connectgaps=False,
                               line={"color": ACCENT, "width": 2}, marker={"size": 8, "line": {"color": SURFACE, "width": 2}},
                               customdata=_week_label(w.week_start), hovertemplate="Semana del %{customdata}<br><b>%{y:.1f} km/h</b><extra></extra>"))
    if pd.notna(global_speed):
        fig.add_hline(y=global_speed, line={"color": MUTED, "width": 1, "dash": "dot"}, annotation_text=f"Promedio del periodo {global_speed:.1f} km/h",
                      annotation_position="bottom right", annotation_font={"color": MUTED})
    fig.update_yaxes(title_text="km/h")
    return _style(fig, 280, legend=False)


def _ride_hover(sub):
    return np.stack([sub.ride_day.dt.strftime("%d %b %Y"), sub.time_of_day, sub.distance_km.round(1), sub.active_duration_min.round(0),
                     sub.speed_kmh.round(1), sub.avg_heart_rate.map(lambda x: f"{x:.0f}" if pd.notna(x) else "—")], axis=-1)


RIDE_HOVER = "%{customdata[0]} · %{customdata[1]}<br><b>%{customdata[2]} km</b> en %{customdata[3]} min<br>%{customdata[4]} km/h · FC %{customdata[5]} bpm<extra></extra>"


def speed_distance_scatter(d):
    v = d[d.speed_kmh.notna()]
    fig = go.Figure()
    for cat in _ordered_categories(v.time_of_day):
        sub = v[v.time_of_day == cat]
        fig.add_scatter(x=sub.distance_km, y=sub.speed_kmh, mode="markers", name=cat,
                        marker={"color": COLORS.get(cat, MUTED), "size": 10, "opacity": 0.9, "line": {"color": SURFACE, "width": 2}},
                        customdata=_ride_hover(sub), hovertemplate=RIDE_HOVER)
    fig.update_xaxes(title_text="Distancia (km)", title_font={"color": MUTED, "size": 11})
    fig.update_yaxes(title_text="km/h")
    return _style(fig, 300)


def hr_speed_scatter(d, hi, recent_days=28):
    v = d[d.speed_kmh.notna() & d.avg_heart_rate.notna()]
    cut = pd.Timestamp(hi) - pd.Timedelta(days=recent_days - 1)
    fig = go.Figure()
    for mask, name, color in [(v.ride_day < cut, "Antes", CONTEXT_DOT), (v.ride_day >= cut, f"Últimos {recent_days} días", ACCENT)]:
        sub = v[mask]
        fig.add_scatter(x=sub.speed_kmh, y=sub.avg_heart_rate, mode="markers", name=name,
                        marker={"color": color, "size": 10, "line": {"color": SURFACE, "width": 2}},
                        customdata=_ride_hover(sub), hovertemplate=RIDE_HOVER)
    fig.update_xaxes(title_text="Velocidad (km/h)", title_font={"color": MUTED, "size": 11})
    fig.update_yaxes(title_text="FC promedio (bpm)")
    return _style(fig, 300)


def histogram(series, unit, bin_size):
    s = series.dropna()
    s = s[s > 0]
    fig = go.Figure(go.Histogram(x=s, xbins={"size": bin_size}, marker={"color": ACCENT, "line": {"color": SURFACE, "width": 2}, "cornerradius": 4},
                                 hovertemplate=f"%{{x}} {unit}<br><b>%{{y}} viajes</b><extra></extra>"))
    if len(s):
        med = s.median()
        fig.add_vline(x=med, line={"color": SECOND, "width": 2, "dash": "dash"}, annotation_text=f"Mediana {med:.1f} {unit}",
                      annotation_position="top right", annotation_font={"color": INK_2})
    fig.update_xaxes(title_text=unit, title_font={"color": MUTED, "size": 11})
    fig.update_yaxes(title_text="viajes")
    return _style(fig, 260, legend=False)


def make_figures(frame, start=None, end=None, target=3, global_speed=np.nan):
    d = enrich(frame)
    w = weekly(frame, start, end)
    lo = pd.Timestamp(start) if start is not None else (d.ride_day.min() if len(d) else pd.Timestamp.today().normalize())
    hi = pd.Timestamp(end) if end is not None else (d.ride_day.max() if len(d) else lo)
    return {
        "weekly_distance": weekly_distance(w, target, hi),
        "calendar": calendar(d, lo, hi),
        "time_of_day": time_of_day_bars(d),
        "weekday": weekday_bars(d),
        "days_vs_goal": days_vs_goal(w, target),
        "speed_trend": speed_trend(w, global_speed),
        "speed_distance": speed_distance_scatter(d),
        "hr_speed": hr_speed_scatter(d, hi),
        "distance_hist": histogram(d.distance_km, "km", 2),
        "duration_hist": histogram(d.active_duration_min, "min", 10),
    }
