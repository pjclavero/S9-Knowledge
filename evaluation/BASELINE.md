# Línea base (B01)

Datos preservados **en solo lectura** antes de desarrollar el motor nuevo (v1 §6.2 B01). No se ha modificado ninguna máquina ni servicio. Responsable a partir de B01: Equipo B.

## 1. Versión instalada y medida

| Aspecto | Valor | Cómo se obtuvo |
|---|---|---|
| Commit instalado en VM105 | `abea27e` (etiqueta `v3-archivada`), release `abea27e-20261218-001555` | Informe final de la validación de diciembre (DP-10), verificado el 19-12-2026 |
| Código | `legacy/v3/` en `main` | Archivo de B00 |
| Servidor de IA | Ollama 0.31.1 con un único modelo instalado: `qwen2.5:7b` (7,6 B parámetros, 4,68 GB) | Consulta de solo lectura `GET /api/version` y `GET /api/tags` el 19-12-2026 |
| Modelo de embeddings | **Ninguno instalado** | Misma consulta (ver DP-11) |
| Recursos del servidor de IA | 8 vCPU (configuración aprobada, DO-09) | Orden del propietario |
| Plazo por trabajo | 7200 s | DO-09 |

### 1.1 Completado por el Equipo B (19-12-2026, solo lectura)

| Aspecto | Valor | Cómo se obtuvo |
|---|---|---|
| Versión del servidor de IA | Ollama 0.31.1 | `GET /api/version` (19-12-2026, 05:28 CET) |
| Modelo | `qwen2.5:7b`: Qwen2.5 7B Instruct, 7 615 616 512 parámetros, GGUF Q4_K_M, familia qwen2, capacidades `completion` y `tools`, licencia Apache-2.0 | `GET /api/tags` y `POST /api/show` (consulta de lectura) |
| Hash del modelo | Manifiesto `845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e`; pesos (blob GGUF) `sha256:2bada8a7450677000f678be90653b85d364de7db25eb5ea54136ada5f3933730`; modificado el 2026-07-08 | `/api/tags` (`digest`) y `/api/show` (`FROM` del modelfile) |
| Contexto máximo del modelo | 32 768 tokens (`qwen2.context_length`) | `/api/show` (`model_info`) |
| Contexto **efectivo** | **Pendiente.** El modelfile no fija `num_ctx` (sin `parameters`), así que el efectivo lo decide la configuración del servicio (`OLLAMA_CONTEXT_LENGTH`) o el `num_ctx` de cada petición. No se puede leer con las tres consultas autorizadas; hace falta leer la configuración del servicio o `/api/ps` con el modelo cargado, con autorización | — |
| Prompt de sistema por defecto | El de Qwen («You are Qwen, created by Alibaba Cloud…»); el motor debe fijar el suyo | `/api/show` |
| VM105: Python, Neo4j (versión y edición), CPU, RAM, swap, disco y commit instalado | **Pendiente.** El Equipo B no tiene acceso autorizado a VM105 en esta sesión; el commit sigue siendo el de la tabla anterior (fuente documental, no comprobado de nuevo) | — |

## 2. Resultados de la última evaluación real

Validación integral del 17-18 de diciembre de 2026: 7 bóvedas, 25 documentos, 263 entidades y 98 relaciones persistidas. Recorrido real web → worker → Qwen 2.5 7B → Neo4j → web, con la web igual a Neo4j.

| Categoría | P | R | F1 |
|---|---:|---:|---:|
| Entidades | 85,5 % | 50,1 % | 63,2 % |
| Relaciones | 21,7 % | 4,4 % | 7,3 % |

Se aceptaron automáticamente 6 relaciones inventadas y 29 erróneas. Veredicto: NO CONFORME.

**Advertencia de comparabilidad** (auditoría de B01, `docs/PLAN_DE_PRUEBAS.md` §4): ese gold lo anotó un modelo y no se declaró exhaustivo, y los juicios los emitió otro modelo. Las cifras sirven de referencia de orden de magnitud, no como medida exacta. El recobrado está especialmente afectado.

## 3. Material preservado

`manifiestos/linea-base-2026-12-17.sha256` sella con SHA-256 los 25 documentos, los 7 `esperado.json`, las transcripciones auxiliares, el gold de `eval-mosqueteros` y `RESULTADOS.md`. Los ficheros siguen fuera del repositorio (DT-08), bajo custodia de B (DP-10). Al publicarse sus nombres, ese material queda expuesto y no puede usarse como reservado (`docs/PLAN_DE_PRUEBAS.md` §3.2). Para comprobar que no han cambiado, desde la carpeta de la validación:

```
grep -v '^#' <repo>/evaluation/manifiestos/linea-base-2026-12-17.sha256 | sha256sum -c
```

## 4. Rendimiento de referencia (CA-09)

La validación de diciembre no midió tokens/s ni fragmentos por hora con el método de `docs/PLAN_DE_PRUEBAS.md` §5. B lo mide con el motor V3 sobre el corpus de calibración, en la misma campaña de H1 y con el mismo método, antes de comparar. Si no se puede medir sin tocar la instalación, se declara y CA-09 se evalúa contra la estimación de H1.

## 5. Comparador y línea base (B02.4)

El comparador independiente (`COMPARADOR.md`, versión 1.0.0) no recalcula las cifras de diciembre del §2: aquel gold no declara fragmentos exhaustivos ni menciones con posición, así que con las reglas de `PLAN_DE_PRUEBAS.md` §5 solo admitiría una precisión aproximada y ningún recobrado ni identidad. La comparación con la línea base se hará en H1, con el mismo comparador, sobre el corpus congelado y tras la adjudicación humana pendiente.
