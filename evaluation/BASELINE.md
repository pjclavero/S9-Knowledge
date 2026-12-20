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

## 4. Rendimiento de referencia (CA-09) y mediciones históricas de V3

La validación de diciembre no midió tokens/s ni fragmentos/h con el método de `docs/PLAN_DE_PRUEBAS.md` §5. Las mediciones anteriores de V3 se recuperaron de `legacy/v3/` (solo lectura) y se clasificaron según puedan servir de línea base para CA-09 y para la calidad del OCR. Las rutas son relativas a `legacy/v3/`. Se citan solo cifras verificadas en la fuente el 20-12-2026; **no hay ninguna estimación propia**.

Clases:
- **A (directamente comparable)**: mismo modelo, mismo servidor y mismas magnitudes del método de PLAN §5.
- **B (comparable con ajuste)**: el modelo y el servidor son los de H1, pero falta alguna magnitud o el corpus es otro. Sirve de orden de magnitud y de control de cordura, no para el veredicto.
- **C (no comparable)**: otro motor, otro corpus, otro hardware o `num_ctx`, un proveedor externo, caché o contención. No se usa.

| Id | Qué mide | Cifra | Fuente | Clase | Motivo |
|---|---|---|---|---|---|
| R9 | `qwen2.5:7b` en Ollama 0.31.1, en caliente, `temperature=0`, prompt fijo | 33 856 / 29 699 / 30 407 ms; 124 tokens de entrada y 183 de salida por llamada | `tests/fixtures/benchmark/ollama-verification.md` §«Reproducibilidad» | B | Misma versión de Ollama y mismo modelo. Da los tokens de salida, pero no `eval_duration`: tokens/s solo aproximado (≈ 6 tokens/s sobre la duración total, inferencia más carga del prompt). Es la mejor ancla: se repite tal cual en la medición nueva |
| R1 | `chat_json` en frío y en caliente | frío 88,86 s, de ellos `load_duration` ≈ 42 s; caliente 8,6-10,6 s para 43-46 tokens | `docs/v3/07-providers.md` (tabla de verificación del proveedor) | B | Mismo modelo; prompt y `num_ctx` no fijados en la fuente |
| R2 | Arranque en frío del proveedor Ollama | 87 844 ms | `artifacts/v3-final-validation/perf-notes.md` | B | Solo la carga en frío |
| R3 | Extractor semántico, split dev | media 129 325,8 ms por episodio; total 2 069 213 ms | `docs/v3/measurements/2026-07-28-semantic-extractor-dev.report.json` | B | Otro corpus (dev de V3) y sin tokens: no da tokens/s |
| R4 | Ídem, prompt r2 | media 224 293,2 ms por episodio | `docs/v3/measurements/2026-07-28-semantic-prompt-r2-dev.report.json` | B | Ídem |
| R6 | Cadena por etapas local + externa | 2 907 796 ms | `docs/v3/measurements/runs/etapas-local_plus_external.json` | B | Solo si se separan las llamadas locales: incluye un proveedor externo. Sin esa separación, C |
| R7 | Ejecución nominal dev | 1 238 141 ms | `docs/v3/measurements/dev-nominal.json` | B | Otro corpus y sin tokens |
| R20 | Transcripción de audio (faster-whisper) | RTF 0,56 | `docs/v3/00-audit-current-system.md` (tabla de transcripción) | B | No es inferencia del motor; referencia para audio |
| Q13 | OCR (Tesseract) sobre una imagen sintética escaneada | CER 0,015015 (5 ediciones / 333 caracteres); WER 0 | `docs/v3/26-multimodalidad-real.md` (medición multimodal) | A, con matiz | Mismo método (CER y WER) y mismo motor de OCR, pero n = 1 imagen sintética |
| Q12 | OCR en VM105, recuperación literal | 6 de 11 (0,545) | `artifacts/gate4-program/b1-ocr-vm105.json` | B | Otro conjunto y otra métrica (recuperación literal, no CER) |
| Q18 | Validación de diciembre (calidad) | ver §2 | `RESULTADOS.md` de la validación (§3) | B/C | Gold anotado por modelo y sin exhaustividad: solo orden de magnitud |
| Resto (R5, R8, R10-R19, R21-R24; Q1-Q11, Q14-Q17) | Benchmarks de V3 de extracción, relaciones, factividad y proveedores | — | Programas de calibración y puertas de V3 en `docs/v3/` y `artifacts/` | C | Otro motor o modelo, otro `num_ctx` o vCPU, proveedor externo (NVIDIA), caché, contención con otras cargas o gold anotado por modelo sobre otro corpus |

Conclusiones:
- **Ninguna medición histórica es de clase A para el rendimiento.** Ninguna registra `eval_count`/`eval_duration` ni usa el corpus de calibración de diciembre, y la validación del 17-18 de diciembre no dejó cifras de rendimiento.
- **CA-09 exige una medición nueva**, con el mismo método que la campaña de H1. Hasta tenerla, CA-09 es «no evaluable»; no se sustituye por una cifra histórica.
- **OCR**: Q13 es comparable en método, pero con n = 1 no sirve de línea base del producto. La línea base de OCR se mide con el gold OCR nuevo (`OCR_GOLD.md`).

### 4.1 Medición mínima para CA-09 (diseñada, NO ejecutada)

Órdenes del propietario del 20-12-2026: §11 (solo la medición imprescindible; no se reinstala V3, no se recupera como arquitectura activa y no se repiten las evaluaciones históricas) y §6 (unidad principal: **caracteres de texto fuente procesados correctamente por hora**, con el **mismo conjunto de documentos** para V3 y para el motor nuevo). Para ejecutarla hace falta que el organizador la autorice como ampliación del presupuesto de inferencia.

**Conjunto de documentos (el mismo para los dos motores).** Los 7 fragmentos de texto del gold `reservado-3` (6 documentos de los 4 ámbitos), cada uno entregado como un documento independiente: **72 038 caracteres** (novela 25 148, rol 22 214, mundo 12 540, historia 12 136). El conjunto se fija por el SHA-256 de cada texto, y `comparar_ca09` declara CA-09 «no evaluable» si los dos motores no se midieron sobre el mismo conjunto. El motor nuevo procesa exactamente estos textos; si la campaña de H1 no los procesa tal cual, se hace una pasada propia sobre ellos con las mismas condiciones. Los documentos OCR no entran en este conjunto: V3 no tenía la misma cadena OCR y su tiempo no mediría lo mismo. Añadirlos lo decidiría el organizador.

**Condiciones.**

- Las mismas que el motor nuevo: el mismo servidor de Ollama y el mismo modelo `qwen2.5:7b` (digest del §1.1); `num_ctx` 8192 fijado en cada petición; `temperature` 0; sin caché ni otras cargas; fuera de la ventana de copias.
- V3 subía `num_ctx` a 16384 porque su prompt es largo. Si con 8192 alguna petición llega truncada (`prompt_eval_count` ≥ 8192), ese episodio se recorta con el parámetro `max_chars` del extractor hasta que quepa, y se registra. Así la condición sigue siendo comparable y nada queda truncado en silencio.

**Ejecución.** Solo mide; ni instalación ni servicio.

1. `git archive` de `legacy/v3/data-engine/app`, `legacy/v3/contracts` y `legacy/v3/shared` (unos 17 MB) a un directorio temporal de la máquina única, que se borra al terminar. Comprobado el 20-12-2026: el extractor semántico de V3, su cadena de proveedores y su `pipeline.runner` **importan con el venv del motor**, sin instalar nada y sin hacer ninguna llamada de inferencia.
2. Un guion de medición (Equipo B, fuera del repositorio) segmenta cada documento con el segmentador de V3 (episodios de hasta 6000 caracteres, `DEFAULT_MAX_CHARS`) y llama al extractor semántico de V3 con el cliente de Ollama de V3. No construye escritor ni driver de Neo4j. Por cada llamada guarda la respuesta cruda de Ollama: `load_duration`, `prompt_eval_count`, `prompt_eval_duration`, `eval_count`, `eval_duration` y `total_duration`.
3. Orden de las llamadas:
   - (a) una llamada en frío, medida aparte;
   - (b) el prompt fijo de R9, tres veces en caliente, como control de que la instalación rinde como entonces;
   - (c) todos los episodios de los 7 documentos en caliente.
4. Un documento de V3 cuenta como **procesado correctamente** solo si todos sus episodios terminan sin error ni truncado silencioso. Si no, cuenta 0 caracteres.
5. Por VM se registran CPU, RAM, disco y swap.

**Métricas** (`rendimiento.py`: `ca09_documentos` y `comparar_ca09`; el mismo cálculo para los dos motores):

- **Principal, la que decide CA-09:** caracteres de los documentos procesados correctamente / (tiempo total − carga en frío) × 3600. Se da también con la carga incluida.
- Informativas: palabras por hora (mismo criterio), documentos correctos e incompletos o fallidos, tiempo por documento, tokens de entrada y salida, carga en frío, inferencia, tiempo total, tokens/s, s/1000 tokens de entrada y fragmentos (episodios) por hora.
- Conocimiento correctamente extraído y aceptado: del informe del comparador sobre el gold de esos 7 fragmentos (predicciones correctas y aceptadas en E4). Para V3 se obtiene convirtiendo su salida al `KnowledgeBatch` sin escritura en Neo4j. Si esa conversión no es fiel, se informa «no medido» para V3 y CA-09 se decide igual por la unidad principal (CA-09 es de rendimiento).

Con esto desaparece la limitación anterior: un episodio de V3 y un fragmento del motor nuevo no tienen el mismo tamaño, pero los caracteres de texto fuente sí son la misma unidad en los dos.

**Coste estimado de inferencia.**

| Componente | Estimación | Base |
|---|---|---|
| Carga en frío | ≈ 1,5 min | R1 y R2: 88 s |
| Control R9 | ≈ 1,5 min | 3 × ≈ 30 s |
| ≈ 17 episodios (7 documentos; 13 como mínimo con 6000 caracteres) | ≈ 37 min (≈ 29-69 min) | R3: media de 129 s por episodio, rango 101-242 s, con `num_ctx` 16384 |
| **Total V3** | **≈ 40 min (máximo ≈ 72 min)** | |

Es más que el diseño anterior (4 episodios, ≈ 12 min) porque la orden pide el mismo conjunto de documentos y no admite una muestra de un tercio. La pasada del motor nuevo sobre el mismo conjunto, si la campaña de H1 no la cubre, cuesta lo que tarde ese motor en 72 038 caracteres.

## 5. Comparador y línea base (B02.4)

El comparador independiente (`COMPARADOR.md`, versión 1.0.0) no recalcula las cifras de diciembre del §2: aquel gold no declara fragmentos exhaustivos ni menciones con posición, así que con las reglas de `PLAN_DE_PRUEBAS.md` §5 solo admitiría una precisión aproximada y ningún recobrado ni identidad. La comparación con la línea base se hará en H1, con el mismo comparador, sobre el corpus congelado y tras la adjudicación humana pendiente.
