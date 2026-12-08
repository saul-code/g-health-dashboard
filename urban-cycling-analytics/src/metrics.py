import numpy as np
import pandas as pd

def enrich(frame):
    d=frame.copy(); d["ride_day"]=pd.to_datetime(d.ride_day,errors="coerce").dt.normalize()
    for c in ["distance_km","active_duration_min","duration_min","avg_heart_rate"]:
        if c not in d: d[c]=np.nan
        d[c]=pd.to_numeric(d[c],errors="coerce")
    if "time_of_day" not in d: d["time_of_day"]=pd.Series(dtype="object")
    d["week_start"]=d.ride_day.dt.to_period("W-SUN").dt.start_time; d["month_start"]=d.ride_day.dt.to_period("M").dt.start_time
    d["speed_kmh"]=np.where((d.distance_km>0)&(d.active_duration_min>0),d.distance_km/(d.active_duration_min/60),np.nan)
    d["outlier"]=False; x=d.distance_km.dropna()
    if len(x):
        q1,q3=x.quantile([.25,.75]); d["outlier"]=(d.distance_km<q1-1.5*(q3-q1))|(d.distance_km>q3+1.5*(q3-q1))
    return d

def weekly(frame,start=None,end=None):
    d=enrich(frame)
    start=start if start is not None else (d.ride_day.min() if len(d) else None); end=end if end is not None else (d.ride_day.max() if len(d) else None)
    empty_cols=["week_start","distance_km","ride_days","rides","avg_speed_kmh","avg_hr","rolling_4_week_km"]
    if start is None or pd.isna(start) or end is None or pd.isna(end): return pd.DataFrame(columns=empty_cols)
    lo=pd.Timestamp(start).normalize(); hi=pd.Timestamp(end).normalize()
    if hi<lo:return pd.DataFrame(columns=empty_cols)
    starts=pd.date_range(lo.to_period("W-SUN").start_time,hi.to_period("W-SUN").start_time,freq="W-MON")
    if d.empty:
        return pd.DataFrame({"week_start":starts,"distance_km":0.0,"ride_days":0,"rides":0,"avg_speed_kmh":np.nan,"avg_hr":np.nan,"rolling_4_week_km":0.0})
    g=d.groupby("week_start").agg(distance_km=("distance_km",lambda s:s.sum(min_count=1)),ride_days=("ride_day","nunique"),rides=("ride_day","size"))
    speed=d.groupby("week_start").apply(lambda x:x.loc[x.speed_kmh.notna(),"distance_km"].sum()/(x.loc[x.speed_kmh.notna(),"active_duration_min"].sum()/60) if x.speed_kmh.notna().any() else np.nan,include_groups=False)
    def hrfn(x):
        v=x.avg_heart_rate.notna()&(x.active_duration_min>0)
        return np.average(x.loc[v,"avg_heart_rate"],weights=x.loc[v,"active_duration_min"]) if v.any() else x.avg_heart_rate.mean()
    hr=d.groupby("week_start").apply(hrfn,include_groups=False)
    g["avg_speed_kmh"]=speed;g["avg_hr"]=hr;g=g.reindex(starts);g.index.name="week_start"
    g["ride_days"]=g.ride_days.fillna(0).astype(int);g["rides"]=g.rides.fillna(0).astype(int)
    g.loc[g.rides==0,"distance_km"]=0
    g["rolling_4_week_km"]=g.distance_km.rolling(4,min_periods=1).mean()
    return g.reset_index()

def kpis(frame,target=3,start=None,end=None):
    d=enrich(frame);w=weekly(frame,start,end)
    if start is None: lo=d.ride_day.min() if len(d) else None
    else: lo=pd.Timestamp(start).normalize()
    if end is None: hi=d.ride_day.max() if len(d) else None
    else: hi=pd.Timestamp(end).normalize()
    if lo is None or hi is None or pd.isna(lo) or pd.isna(hi):
        full=w.iloc[0:0]
    else:
        full=w[(w.week_start>=lo)&((w.week_start+pd.Timedelta(days=6))<=hi)]
    good=(full.ride_days>=target).tolist(); streak=run=0
    for b in good:run=run+1 if b else 0;streak=max(streak,run)
    current=0
    for b in reversed(good):
        if not b: break
        current+=1
    full_rides=int(full.rides.sum()) if len(full) else 0
    full_dist=full.distance_km.sum(min_count=1) if len(full) else 0.0
    v=d[d.speed_kmh.notna()];h=d[d.avg_heart_rate.notna()&(d.active_duration_min>0)]
    return {"rides":len(d),"distance":0 if d.empty else d.distance_km.sum(min_count=1),"days":d.ride_day.nunique(),"complete_weeks":len(full),"weekly_rides_avg":full_rides/len(full) if len(full) else np.nan,"weekly_distance_avg":full_dist/len(full) if len(full) else np.nan,"compliance":float(np.mean(good)*100) if good else None,"streak":streak,"current_streak":current,"goal_weeks":int(sum(good)),"zero_weeks":int((full.rides==0).sum()) if len(full) else 0,"avg_hr":np.average(h.avg_heart_rate,weights=h.active_duration_min) if len(h) else d.avg_heart_rate.mean(),"max_ride":d.loc[d.distance_km>0,"distance_km"].max(),"p75":d.distance_km.quantile(.75),"speed":v.distance_km.sum()/(v.active_duration_min.sum()/60) if len(v) else np.nan,"active":0 if d.empty else d.active_duration_min.sum(min_count=1),"active_avg":d.active_duration_min.mean(),"duration":0 if d.empty else d.duration_min.sum(min_count=1),"duration_avg":d.duration_min.mean(),"mean_distance":d.loc[d.distance_km>0,"distance_km"].mean()}


def period_bounds(rng,start,end,today,data_min=None):
    """Rango inclusivo [lo, hi] para el selector de periodo."""
    today=pd.Timestamp(today).normalize()
    if rng=="30 días": return today-pd.Timedelta(days=29),today
    if rng=="90 días": return today-pd.Timedelta(days=89),today
    if rng=="12 meses": return today-pd.DateOffset(months=12),today
    if rng=="Personalizado":
        lo=pd.Timestamp(start).normalize() if start else today-pd.Timedelta(days=89)
        hi=pd.Timestamp(end).normalize() if end else today
        return lo,hi
    lo=pd.Timestamp(data_min).normalize() if data_min is not None and pd.notna(data_min) else today
    return lo,today

def previous_period(lo,hi):
    """Periodo inmediatamente anterior con la misma cantidad de días."""
    days=(hi-lo).days+1
    return lo-pd.Timedelta(days=days),lo-pd.Timedelta(days=1)

def in_range(frame,lo,hi):
    dates=pd.to_datetime(frame.ride_day)
    return frame[(dates>=lo)&(dates<=hi)]
