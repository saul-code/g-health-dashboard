"""Frases cortas que explican qué pasó en el periodo, calculadas a partir de las métricas."""
import numpy as np
import pandas as pd

from .metrics import enrich, weekly

MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
PLURAL = {"Mañana": "mañanas", "Tarde": "tardes", "Noche": "noches", "Madrugada": "madrugadas"}
WHEN = {"Mañana": "por la mañana", "Tarde": "por la tarde", "Noche": "por la noche", "Madrugada": "de madrugada"}


def short_date(ts):
    ts = pd.Timestamp(ts)
    return f"{ts.day} {MONTHS[ts.month - 1]}"


def pct_change(cur, prev):
    if prev is None or cur is None or pd.isna(prev) or pd.isna(cur) or prev == 0:
        return None
    return (cur - prev) / prev * 100


def _fmt_pct(x):
    return f"{'+' if x >= 0 else '−'}{abs(x):.0f}%"


def build_insights(frame, lo, hi, target, kpi, prev_kpi=None, limit=3):
    """Devuelve una lista de (icono, texto) ordenada por relevancia."""
    d = enrich(frame)
    if d.empty:
        return [("○", "No hay viajes en este periodo. Prueba con un rango más amplio o quita el filtro de franja.")]
    out = []
    w = weekly(frame, lo, hi)

    # 1. Volumen vs periodo anterior
    if prev_kpi is not None:
        ch = pct_change(kpi["distance"], prev_kpi["distance"])
        if ch is not None:
            arrow = "▲" if ch >= 0 else "▼"
            out.append((arrow, f"Recorriste {kpi['distance']:.0f} km, {_fmt_pct(ch)} vs el periodo anterior ({prev_kpi['distance']:.0f} km)."))
        elif prev_kpi["rides"] == 0:
            out.append(("▲", f"Recorriste {kpi['distance']:.0f} km; en el periodo anterior no hubo viajes."))

    # 2. Tendencia reciente: últimas 4 semanas completas vs las 4 anteriores
    full = w[(w.week_start + pd.Timedelta(days=6)) <= hi]
    if len(full) >= 8:
        recent, before = full.distance_km.iloc[-4:].mean(), full.distance_km.iloc[-8:-4].mean()
        ch = pct_change(recent, before)
        if ch is not None and abs(ch) >= 10:
            verb = "subió" if ch > 0 else "bajó"
            out.append(("↗" if ch > 0 else "↘", f"Tu promedio semanal {verb} a {recent:.0f} km (antes {before:.0f} km) en las últimas 4 semanas."))

    # 3. Franja del día dominante y la más rápida
    by = d.groupby("time_of_day").agg(km=("distance_km", "sum"), act=("active_duration_min", lambda s: s[d.loc[s.index, "speed_kmh"].notna()].sum()),
                                      kmv=("distance_km", lambda s: s[d.loc[s.index, "speed_kmh"].notna()].sum()))
    if len(by) >= 2 and by.km.sum() > 0:
        top = by.km.idxmax()
        share = by.km.max() / by.km.sum() * 100
        by["speed"] = np.where(by.act > 0, by.kmv / (by.act / 60), np.nan)
        msg = f"Las {PLURAL.get(top, top.lower())} concentran el {share:.0f}% de tu distancia"
        if by.speed.notna().sum() >= 2:
            fast = by.speed.idxmax()
            msg += f"; ruedas más rápido {WHEN.get(fast, fast.lower())} ({by.speed.max():.1f} km/h)"
        out.append(("◐", msg + "."))

    # 4. Mejor semana
    if len(w) and w.distance_km.fillna(0).max() > 0:
        best = w.loc[w.distance_km.fillna(0).idxmax()]
        out.append(("★", f"Mejor semana: la del {short_date(best.week_start)}, con {best.distance_km:.0f} km en {int(best.ride_days)} días."))

    # 5. Pausa más larga (semanas consecutivas sin viajes)
    gap = run = 0
    gap_end = None
    for _, r in w.iterrows():
        run = run + 1 if r.rides == 0 else 0
        if run > gap:
            gap, gap_end = run, r.week_start
    if gap >= 2:
        gap_start = gap_end - pd.Timedelta(weeks=gap - 1)
        out.append(("‖", f"Pausa más larga: {gap} semanas sin rodar ({short_date(gap_start)} – {short_date(gap_end + pd.Timedelta(days=6))})."))

    # 6. Meta y racha (respaldo cuando faltan otros insights)
    if kpi["complete_weeks"]:
        streak_txt = f"racha actual de {kpi['current_streak']} semana{'s' if kpi['current_streak'] != 1 else ''}" if kpi["current_streak"] else "sin racha activa"
        out.append(("◎", f"Cumpliste la meta de {target} días en {kpi['goal_weeks']} de {kpi['complete_weeks']} semanas completas; {streak_txt}."))
    return out[:limit]
