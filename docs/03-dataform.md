# 3. Transformación — Dataform (staging → silver → gold)

Las transformaciones viven en un repositorio aparte: [`saul-code/dataform-gcp`](https://github.com/saul-code/dataform-gcp), en la rama `wks-g-healt`. En GCP se ejecutan desde el repositorio Dataform `transformacion-datos` (us-central1), con la service account `dataform-runner@`. Cada tabla es un `.sqlx` con su descripción y sus aserciones en el bloque `config`.

| Parámetro | Valor |
|---|---|
| Dataform core | `3.0.52` |
| Proyecto | `proyecto-personal-454101` |
| Dataset de aserciones | `dataform_assertions` |
| Tags | `staging`, `silver`, `gold` (capa) + `health` + dominio: `recovery`, `exercise`, `sleep`, `cycling`, `daily` |

## Linaje

```mermaid
flowchart LR
    subgraph bronze [bronze · tablas externas]
        rex[raw_exercise]; rexd[raw_exercise_details]; rhr[raw_heart_rate_exercise]
        rgps[raw_gps_location]; rlp[raw_live_pace]; rz[raw_daily_heart_rate_zones]
        rsl[raw_sleep]; rss[raw_sleep_score]; rdaily[raw_daily_* · raw_cardio_*]
    end
    subgraph staging [staging · dataset bronze]
        sex[stg_exercise]; sexc[stg_exercise_cycling]; sexd[stg_exercise_details]
        shr[stg_heart_rate_exercise]; sgps[stg_gps_location]; slp[stg_live_pace]
        sz[stg_daily_heart_rate_zones]; ssl[stg_sleep]; sss[stg_sleep_score]; sdaily[stg_daily_* · stg_cardio_*]
    end
    subgraph silver
        es[exercise_sessions]; ec[exercise_cycling]; et[exercise_track]
        ss[sleep_sessions]; dh[daily_health]
    end
    subgraph gold
        cr[cycling_rides]; cs[cycling_splits]
    end
    rex-->sex-->sexc-->ec
    rexd-->sexd
    sex & sexd --> es
    rhr-->shr; rgps-->sgps; rlp-->slp; rz-->sz
    es & shr & sgps & slp & sz --> et
    rsl-->ssl; rss-->sss; ssl & sss --> ss
    rdaily-->sdaily
    es & ss & sdaily --> dh
    ec & et --> cr
    cr & et --> cs
    ec --> dash([Dashboard])
```

## Staging

**Las tablas de staging se materializan en el dataset `bronze`.** Hacen lo mínimo: castear tipos, pivotar o aplanar arrays, renombrar a `snake_case` con unidades y deduplicar por llave. No aplican reglas de negocio.

| Tabla | Grano (llave única) | Qué hace |
|---|---|---|
| `stg_exercise` | `exercise_log_id` | Tipos casteados y arrays pivotados |
| `stg_exercise_cycling` | `exercise_log_id`, `hr_zone_order` | Actividades cuyo nombre contiene "bicicleta" o "ciclismo", con las zonas de FC aplanadas |
| `stg_exercise_details` | `exercise_id` | Detalle por sesión |
| `stg_heart_rate_exercise` | `exercise_id`, `recorded_at` | FC por segundo |
| `stg_gps_location` | `recorded_at` | Una posición por segundo |
| `stg_live_pace` | `recorded_at` | Ritmo en vivo por segundo |
| `stg_daily_heart_rate_zones` | `zones_date` | Umbrales de zona del día, pivotados a columnas |
| `stg_daily_hrv` | `hrv_date` | |
| `stg_daily_resting_heart_rate` | `rhr_date` | |
| `stg_daily_respiratory_rate` | `respiratory_date` | |
| `stg_daily_spo2` | `spo2_date` | |
| `stg_daily_readiness` | `readiness_date` | Solo histórico |
| `stg_cardio_acwr` | `acwr_date` | Ratio de carga aguda/crónica. Solo histórico |
| `stg_cardio_load` | `measured_at` | Carga por minuto, con cobertura parcial: **no usar para totales diarios** |
| `stg_sleep` | `sleep_log_id` | `levels.summary` aplanado |
| `stg_sleep_score` | `sleep_log_entry_id` | Puntaje oficial por sesión. Solo histórico |

## Silver

Tablas limpias, listas para análisis, en **hora local**. Reglas comunes:

- Las métricas sin medición quedan en `NULL`, **no en 0**.
- Se descartan las sesiones de menos de 5 min.
- Se agregan columnas de calendario: `*_date_local`, `week`, `month`, `day_name_local`, `is_weekend`, `time_of_day`.
- Todas las tablas llevan `loaded_at`.

| Tabla | Grano | Contenido |
|---|---|---|
| `exercise_sessions` | `exercise_log_id` | Todas las actividades. Une `stg_exercise` con `stg_exercise_details`, corrige duraciones corruptas (`is_duration_corrected`) y quita las auto-detecciones duplicadas dentro de una sesión manual. Agrega `activity_group`, ritmo, pasos, zonas de FC, minutos por nivel de actividad y AZM |
| `exercise_cycling` | `exercise_log_id` | Solo ciclismo, con las zonas de FC pivoteadas a minutos y porcentaje. **Es la fuente del dashboard** |
| `exercise_track` | `exercise_id`, `recorded_at_utc` | Serie por segundo de cada sesión: FC + GPS + ritmo, recortada a la ventana real de la sesión. Incluye distancia acumulada, velocidad suavizada, desnivel y la zona de FC según los umbrales del día |
| `sleep_sessions` | `sleep_log_id` | Sueño principal y siestas: fases en minutos y en %, promedios de 30 días, hora de dormir en un eje continuo (`bedtime_hours_from_midnight`) y el puntaje oficial unido por ID |
| `daily_health` | `date_local` | Una fila por día **sin huecos**: recuperación (readiness, HRV, FC en reposo, respiración, SpO2, ACWR), sueño principal, siestas, totales de ejercicio y ciclismo, y promedios móviles de 7 días |

## Gold

Datamarts para visualización y análisis de ciclismo.

| Tabla | Grano | Contenido |
|---|---|---|
| `cycling_rides` | `exercise_log_id` | `exercise_cycling` enriquecida con `exercise_track`. Agrega velocidad máxima y en movimiento, tiempo detenido, desnivel real (ascenso y descenso), FC pico y deriva cardiaca (`hr_drift_*`), minutos por zona medidos en el track y la mejor distancia disponible (`distance_source`). También el inicio, el fin, el centro y la caja de la ruta para mapas, e `is_loop` |
| `cycling_splits` | `exercise_log_id`, `km_index` | Parciales por kilómetro: velocidad, ritmo, FC, zona dominante, pendiente, desnivel, comparación contra el promedio del recorrido y los kilómetros más rápido y más lento |

## Aserciones

Cada tabla declara `uniqueKey`, `nonNull` y `rowConditions` con rangos fisiológicos (por ejemplo, FC entre 40 y 230, o readiness entre 0 y 100). Las aserciones se materializan en `dataform_assertions`. Si una falla, se detienen las tablas que dependen de ella.

## En desarrollo

- **`silver.sleep_scores_estimated`:** un puntaje de sueño propio, de 0 a 100, versionado (v1). Es una heurística, no el puntaje oficial ni una medida clínica. Se calcula con el helper `includes/sleepScore.js`, con componentes de duración y eficiencia, más etapas. Las filas inválidas se conservan con `validation_error`. Está documentado en `dataform-gcp/docs/sleep_score_estimated.md` y tiene tests en `dataform-gcp/tests/`. Aún no está commiteado.
- **`silver.sleep_stages`:** existe en BigQuery, pero su definición se eliminó localmente y el cambio no está commiteado. Hay que decidir si se retira la tabla.

## Ejecución

Desde GCP, con el workflow config que corre como `dataform-runner@`. Localmente, con la CLI:

```bash
cd dataform-gcp
npx @dataform/cli compile
npx @dataform/cli run --credentials <df-creds.json> --tags cycling --include-deps
```

El detalle de credenciales y flags está en [RUNBOOK §5](../RUNBOOK.md#5-transformaciones-dataform). Después de un backfill de la ingesta hay que volver a ejecutar las tablas afectadas.
