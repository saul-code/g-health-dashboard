import pandas as pd

def demo_frame():
    dates = pd.date_range(end=pd.Timestamp.now().normalize(), periods=180, freq="D")
    rows=[]
    for i,d in enumerate(dates):
        if i % 3 == 0:
            rows.append({"exercise_log_id":f"demo-{i}","tracking_mode":"manual","start_date_local":d,"time_of_day":["Mañana","Tarde","Noche"][(i//3)%3],"distance_km":round(8+(i%17)*.7,1),"active_duration_min":35+i%30,"duration_min":45+i%35,"avg_heart_rate":120+i%35,"loaded_at":d})
    return pd.DataFrame(rows)
