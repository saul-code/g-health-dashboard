# Documentación del pipeline

![Arquitectura](img/arquitectura.png)

El flujo va de izquierda a derecha. Cada parte tiene su propio documento:

| # | Parte | Documento | Qué cubre |
|---|---|---|---|
| 1 | **Ingesta** | [01-ingesta.md](01-ingesta.md) | Cloud Function, Scheduler, contrato `params.json`, datasets, idempotencia, OAuth |
| 2 | **Bronze** | [02-bronze.md](02-bronze.md) | Layout en GCS, tablas externas, carga histórica de Takeout, zonas horarias |
| 3 | **Transformación** | [03-dataform.md](03-dataform.md) | Linaje, staging, silver, gold, aserciones y trabajo en curso |
| 4 | **Visualización** | [04-dashboard.md](04-dashboard.md) | Dashboard de ciclismo: arquitectura, módulos, métricas y privacidad |

## Resumen del flujo

| Etapa | Entrada | Salida | Frecuencia |
|---|---|---|---|
| Ingesta | Google Health API v4 | NDJSON en `gs://raw_fit_healt` | Diaria, 06:00 CDMX, ventana de 16 días |
| Bronze | NDJSON | Tablas externas `bronze.raw_*` | Inmediata, porque no hay copia |
| Staging | `bronze.raw_*` | `bronze.stg_*` | Con cada ejecución de Dataform |
| Silver | `stg_*` | `silver.*`: sesiones y resumen diario | Con cada ejecución de Dataform |
| Gold | `silver.*` | `gold.cycling_*` | Con cada ejecución de Dataform |
| Dashboard | `silver.exercise_cycling` | Web privada con IAP | Caché de 6 h por instancia |

## Otros documentos

- [README](../README.md): visión general, estado e inicio rápido.
- [RUNBOOK](../RUNBOOK.md): operación diaria, despliegues, reautorización OAuth y troubleshooting.
- Referencias técnicas por componente: [ingesta](../cloud_functions/g-heal-ingestion/README.md) · [dashboard](../urban-cycling-analytics/README.md) · [Dataform](https://github.com/saul-code/dataform-gcp).
