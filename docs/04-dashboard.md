# 4. Visualización — Urban Cycling Analytics

Dashboard interactivo de los viajes en bicicleta registrados **manualmente** en el reloj. Está hecho con Dash, Plotly y Dash Bootstrap Components, y se despliega como Cloud Function Gen2 privada detrás de **IAP**.

- **Código:** [`urban-cycling-analytics/`](../urban-cycling-analytics/)
- **Referencia completa** (definición de cada indicador, service account, despliegue): [README del dashboard](../urban-cycling-analytics/README.md)
- **Operación:** [RUNBOOK §7](../RUNBOOK.md#7-dashboard)

## Arquitectura

```mermaid
flowchart LR
    U[Usuario] -->|cuenta de Google| IAP[Identity-Aware Proxy]
    IAP --> CR[Cloud Run / Function Gen2<br/>urban-cycling-analytics]
    CR -->|1 consulta cada 6 h por instancia<br/>6 columnas, máx. 100 MB| BQ[(silver.exercise_cycling)]
```

| Pieza | Detalle |
|---|---|
| Fuente | `silver.exercise_cycling`, configurable con `DASHBOARD_BQ_TABLE` |
| Identidad | `cycling-dashboard-reader@`: `bigquery.jobUser` en el proyecto y `dataViewer` **solo sobre esa tabla**. No tiene llave JSON: usa ADC |
| Acceso | `--no-allow-unauthenticated` + IAP, con `roles/iap.httpsResourceAccessor` para tu cuenta. Alternativa: `gcloud run services proxy` |
| Recursos | 512 MiB, máximo 2 instancias |
| Entrada HTTP | `main.py`. La URL `cloudfunctions.net` redirige a la URL `run.app`, porque Dash necesita servir sus recursos desde la raíz del dominio |

## Módulos

| Archivo | Responsabilidad |
|---|---|
| `src/data_loader.py` | `get_data()`: caché en memoria con TTL (`DASHBOARD_CACHE_TTL_SECONDS`, 6 h) y un lock, para que varias peticiones en frío no lancen varias consultas. Valida el nombre de la tabla con regex. Fuentes: `demo`, `bigquery`, `csv` y `snapshot` |
| `src/privacy.py` | Proyecta solo `PUBLIC_FIELDS` (`ride_day`, `time_of_day`, `distance_km`, `active_duration_min`, `duration_min`, `avg_heart_rate`) y rechaza columnas sensibles |
| `src/preprocessing.py` | Filtra `tracking_mode = 'manual'` (normalizado), consolida IDs y ordena las franjas del día |
| `src/metrics.py` | KPIs, agregación semanal, rachas, rangos de periodo y el periodo anterior para comparar |
| `src/insights.py` | Frases automáticas de la sección "Lo que dicen tus datos" |
| `src/figures.py` | Gráficas con un tema oscuro propio y una paleta por franja del día |
| `src/demo.py` | Datos sintéticos para correr sin GCP |
| `app.py` | Layout y un único callback que filtra en el servidor sobre el caché |

## Controles y pestañas

**Controles:** periodo (30 días, 90 días, 12 meses o personalizado), rango de fechas, franja del día y meta semanal (1–7 días por semana).

| Pestaña | Pregunta | Contenido |
|---|---|---|
| Resumen | ¿Cuánto rodé y cómo voy contra el periodo anterior? | KPIs con su variación, insights, distancia semanal contra la meta con promedio móvil, franja del día y día de la semana |
| Constancia | ¿Soy constante? | Cumplimiento de la meta por semana, calendario diario y rachas |
| Rendimiento | ¿Voy más rápido? | Velocidad semanal contra el promedio, distancia contra velocidad, FC contra velocidad (últimos 28 días resaltados) y récords |
| Viajes | ¿Cómo son mis viajes? | Distribución de distancia y duración con su mediana, y tabla filtrable |

## Reglas de cálculo clave

- **Velocidad agregada** = `Σ distancia / Σ tiempo activo`. Nunca se promedian velocidades de viajes distintos.
- **FC promedio:** se pondera por el tiempo activo cuando ese dato existe.
- **Cumplimiento y rachas:** solo cuentan semanas completas, de lunes a domingo. Las semanas vacías también entran en el denominador.
- Los valores atípicos se marcan con IQR, pero **no se eliminan**.
- Las fechas se manejan en `America/Mexico_City`. La conversión desde UTC ya viene hecha en silver.

## Privacidad

Al navegador solo llegan las figuras y una tabla con día, franja y métricas agregables. Nunca llegan IDs, horas exactas, timestamps, coordenadas ni rutas. Aunque `gold.cycling_rides` tiene datos de ruta, el dashboard lee a propósito la tabla silver con 6 columnas.

## Ejecución local y tests

```bash
cd urban-cycling-analytics
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python3.12 -r requirements.txt
.venv/bin/python3.12 app.py                                                         # datos demo
DASHBOARD_SOURCE=bigquery GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" .venv/bin/python3.12 app.py   # datos reales
.venv/bin/python3.12 -m pytest -q tests
```

Si la fuente real falla, la app muestra el error y **no** cambia en silencio a los datos de demostración.

## Próximos pasos posibles

- Usar `gold.cycling_rides` y `gold.cycling_splits` para mostrar velocidad en movimiento, deriva cardiaca y parciales por km, sin exponer coordenadas.
- Agregar una vista de recuperación y sueño basada en `silver.daily_health`.
