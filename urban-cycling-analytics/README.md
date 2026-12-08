# Urban Cycling Analytics

Dashboard de viajes manuales de bicicleta con Dash, Plotly y Dash Bootstrap Components, desplegado como Cloud Function Gen2 **privada** en `us-central1`. Lee `proyecto-personal-454101.silver.exercise_cycling` con una cuenta de servicio dedicada de solo lectura y guarda el resultado en caché: BigQuery se consulta **una vez por instancia cada 6 h**, no en cada interacción.

## Arquitectura

- `src/data_loader.py`: `get_data()` devuelve el DataFrame desde un caché en memoria con TTL (`DASHBOARD_CACHE_TTL_SECONDS`, 21600 s por defecto) y un lock para que varias peticiones en frío no disparen varias consultas. Fuentes: `bigquery`, `demo`, `csv`, `snapshot`.
- Conexión a BigQuery: Application Default Credentials (nunca una llave en el código), tabla validada con regex (`DASHBOARD_BQ_TABLE`), proyección de solo seis columnas permitidas, `maximum_bytes_billed` de 100 MB y etiqueta `app=urban-cycling-analytics` en el job.
- `src/metrics.py`: KPIs, semanas, rachas, periodo anterior. `src/insights.py`: frases automáticas (“Lo que dicen tus datos”). `src/figures.py`: gráficas con tema propio.
- `app.py`: un solo callback que filtra en el servidor sobre el caché; las filas ya no viajan al navegador en un `dcc.Store`. `main.py`: adaptador de Functions Framework.

## Pestañas

| Pestaña | Pregunta que responde |
|---|---|
| Resumen | ¿Cuánto rodé y cómo voy vs el periodo anterior? KPIs con variación, insights, distancia semanal con meta y promedio móvil, franja y día de la semana. |
| Constancia | ¿Soy constante? Cumplimiento de meta por semana, calendario de actividad diario, rachas. |
| Rendimiento | ¿Voy más rápido? Velocidad semanal vs promedio, distancia vs velocidad, FC vs velocidad (últimos 28 días resaltados), récords. |
| Viajes | ¿Cómo son mis viajes? Distribución de distancia y duración con mediana, tabla filtrable. |

## Indicadores

Solo entran filas con `tracking_mode` igual a `manual` después de quitar espacios y normalizar mayúsculas. Los IDs repetidos se consolidan con el registro más reciente; IDs nulos no colapsan viajes distintos.

| Indicador | Definición |
|---|---|
| Viajes | Cantidad de viajes manuales únicos. |
| Días activos | Días locales distintos con al menos un viaje. |
| Distancia total / media / máxima | Suma, media y máximo de distancias positivas medidas, en km. Faltantes permanecen nulos. |
| Velocidad de viaje | `distance_km / (active_duration_min / 60)` cuando ambos valores son positivos; de otro modo, NaN. |
| Velocidad global o semanal | `SUM(distance_km) / (SUM(active_duration_min) / 60)` sobre pares válidos; no se promedian velocidades de viajes. |
| Tiempo activo | Suma en Overview y media por viaje en Performance/Mobility, en minutos. |
| FC promedio | Media ponderada por duración activa positiva cuando existen pesos; si no, media de las observaciones disponibles, en bpm. Es una tendencia exploratoria. |
| P75 de distancia | Percentil 75 de distancias por viaje; la serie mensual calcula el percentil por mes. |
| Cumplimiento | Semanas completas lunes–domingo con al menos la meta de días activos / semanas completas evaluadas. Las semanas vacías cuentan en el denominador. |
| Racha | Máximo de semanas completas consecutivas que cumplen la meta. |

Los rangos de 30 y 90 días incluyen hoy en `America/Mexico_City`; 12 meses empiezan en la misma fecha del año anterior; el rango personalizado es inclusivo. Los gráficos semanales incluyen semanas parciales, mientras que cumplimiento y promedios por semana usan solo semanas completas. Los valores atípicos se marcan con IQR y no se eliminan.

## Privacidad

La consulta proyecta únicamente `ride_day`, `time_of_day`, `distance_km`, `active_duration_min`, `duration_min` y `avg_heart_rate`. El navegador solo recibe las figuras y la tabla de viajes con día y franja; nunca ID, hora exacta, timestamps, coordenadas ni rutas. La función requiere autenticación; ninguna identidad pública tiene permiso de invocación.

## Ejecución local

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python3.12 -r requirements.txt
DASHBOARD_SOURCE=bigquery GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" .venv/bin/python3.12 app.py
```

Sin `DASHBOARD_SOURCE` usa datos `demo`. Si la fuente real falla, la app muestra el error y no cambia a datos de demostración.

## Cuenta de servicio de solo lectura

El runtime usa `cycling-dashboard-reader`, que solo puede ejecutar consultas en el proyecto y leer **esta tabla**. No se le crea llave JSON: Cloud Functions le entrega credenciales de corta duración automáticamente.

```bash
PROJECT=proyecto-personal-454101
SA=cycling-dashboard-reader@$PROJECT.iam.gserviceaccount.com

# 1. Crear la cuenta
gcloud iam service-accounts create cycling-dashboard-reader --project=$PROJECT \
  --display-name="Urban Cycling dashboard (solo lectura)"

# 2. Permiso para ejecutar jobs de consulta (no da acceso a datos)
gcloud projects add-iam-policy-binding $PROJECT \
  --member="serviceAccount:$SA" --role="roles/bigquery.jobUser" --condition=None

# 3. Lectura solo de la tabla (no del dataset ni del proyecto)
bq add-iam-policy-binding --member="serviceAccount:$SA" --role="roles/bigquery.dataViewer" \
  $PROJECT:silver.exercise_cycling

# 4. Permitir que la cuenta que despliega adjunte esta identidad a la función
gcloud iam service-accounts add-iam-policy-binding $SA --project=$PROJECT \
  --member="serviceAccount:asistente-ai@$PROJECT.iam.gserviceaccount.com" --role="roles/iam.serviceAccountUser"
```

Estos comandos se corren con una identidad que tenga permisos de administración IAM (tu usuario owner en Cloud Shell o la consola). Para restringir aún más las columnas, crea una vista autorizada con las seis columnas y da `dataViewer` sobre la vista en lugar de la tabla.

## Despliegue y acceso privado

`./deploy.sh` verifica que exista la cuenta, que el servicio no tenga invocadores públicos y despliega con `--no-allow-unauthenticated`, `--service-account=cycling-dashboard-reader` y `DASHBOARD_SOURCE=bigquery`. Para abrir la función privada:

```bash
GOOGLE_APPLICATION_CREDENTIALS="$SA_KEY" \
CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE="$SA_KEY" \
gcloud run services proxy urban-cycling-analytics --project=proyecto-personal-454101 --region=us-central1 --port=8765
```

Los datos se refrescan solos al expirar el TTL o cuando arranca una instancia nueva.

## Verificación

```bash
.venv/bin/python3.12 -m pytest -q tests
bash -n deploy.sh
```
