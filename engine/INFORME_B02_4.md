# Informe del Equipo A — B02.4 (motor integrado, DO-12)

**Base:** exportación sin git de `equipo-a/motor@80f649f` (igual a `main@8e284ae`). **Fecha:** 19-12-2026.
**Alcance de esta ronda:** A0 (entorno y lock), propuesta de contrato 1.1.0 (parte de A), A1-A6 y T02/T03 en CI.
**No certifica calidad:** ninguna cifra de este informe es una medida semántica. La calidad se mide en H1 (B).

## 1. A0 — Entorno y lock

- Entorno compartido con B: un venv de Python 3.13.5 del sistema fuera del repositorio (marcador `.listo` creado tras comprobar importaciones). Sin sudo; nada instalado fuera del venv. Tamaño: **1,6 GB** (con torch 2.15.0) (PyTorch CPU es la mayor parte).
- Se ejecuta siempre con `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 LANGEXTRACT_DISABLE_PLUGINS=1`. **El Equipo A no ha descargado ningún modelo ni recurso** de Stanza o Hugging Face.
- `engine/requirements.txt`: dependencias directas fijadas con `==` (primera línea `--extra-index-url https://download.pytorch.org/whl/cpu`; `torch==2.15.0+cpu`). `engine/requirements.lock`: `pip freeze --all` completo del entorno común (107 paquetes fijados, incluidos `pypdf==6.1.1` de B y `jsonschema==4.26.0` del contrato; sin el contrato, que el CI instala desde `./contracts`).
- **Python 3.11 (CI):** la primera resolución con lo último publicado no servía (`networkx 3.7` exige Python ≥ 3.12). Se fijaron las versiones que resuelve pip para 3.11 (`networkx 3.6.1`, `numpy 2.4.6`, `scipy 1.17.1`, `scikit-learn 1.9.1`, `filelock 4.7.0`, `markupsafe 3.0.4`, `setuptools 84.2.1`) y se instalaron también en el venv 3.13. Comprobado con `pip install --dry-run --only-binary=:all: --python-version {3.11,3.13} -r requirements.lock`: **rc=0 en ambas** (hay ruedas para las dos).
- `pydantic==2.13.4` y `jsonschema==4.26.0`, alineados con `contracts/requirements.txt` para no tener dos versiones en el CI.
- **Corrección de torch (bloqueante detectado por B):** con `torch 2.16.0` Stanza 1.15.1 no carga los recursos 1.15.0 oficiales: esos `.pt` están en el formato de serialización antiguo (no zip; cabecera `\x80\x02`) y Stanza los abre con `weights_only=True` (`models/tokenization/trainer.py:116` y otros). `torch 2.16.0` añade en `serialization._legacy_load` el rechazo explícito de ese formato con `weights_only=True`; comprobado en el código de las ruedas publicadas que **2.9.1, 2.12.1, 2.13.0, 2.14.1 y 2.15.0 no lo tienen**. Stanza solo exige `torch>=1.13.0` y su único mecanismo documentado para modelos antiguos es reconvertirlos (prohibido). Se fija **`torch==2.15.0+cpu`** (sin `weights_only=False` ni re-serializar pesos). Verificado: `Pipeline` es/fr/en carga sin red (§5).

| Biblioteca | Versión fijada | Licencia (metadatos del paquete) | Para qué |
|---|---|---|---|
| stanza | 1.15.1 | Apache-2.0 | Análisis lingüístico, NER y correferencia |
| langextract | 1.7.2 | Apache-2.0 | Extracción anclada, pasadas E y R |
| sentence-transformers | 6.3.0 | Apache-2.0 | La usa B en la búsqueda de candidatos (A no la importa) |
| torch | **2.15.0+cpu** | BSD-3 y otras permisivas | Motor de Stanza y Sentence Transformers |
| transformers | 5.27.1 | Apache-2.0 | Base transformer de la correferencia de Stanza |
| peft | 0.22.0 | Apache-2.0 | **Necesario**: la correferencia de Stanza carga adaptadores LoRA (`coref_processor.py:79`, `models/coref/model.py:43,665`) |

**Hallazgo de licencias que debe decidir el propietario:** `stanza` 1.12.2-1.15.1 declara como dependencia obligatoria `udtools` (**GPL-2.0-or-later**), que arrastra `udapi` (**GPL-3.0-or-later**). En Stanza solo se usa para puntuar evaluaciones (`stanza/models/common/utils.py:24-31`), no en el análisis. No se vendoriza ni se copia código, pero entra en el entorno de ejecución. También entran, sin uso por el motor, `google-genai` y `google-cloud-storage` (dependencias de LangExtract): el motor nunca crea su cliente (prueba T02-g). Licencias de los **pesos**: no evaluadas por A (los descarga B; véase §7).

### 1.1 Interfaces verificadas contra el código instalado (no contra commits de desarrollo)

| Especificación | Versión instalada | Resultado |
|---|---|---|
| `stanza.Pipeline(lang, processors, use_gpu, download_method=None, dir)` | 1.15.1 `pipeline/core.py:178-219` | Existe. `download_method=None` además pone `local_files_only=True` en la caché de transformers |
| `CorefChain(index, mentions, representative_text, representative_index)`, `CorefMention(sentence, start_word, end_word)` | `models/coref/coref_chain.py` | Existe; índices de palabra base 0, fin exclusivo; anáfora cero con tuplas |
| Correferencia en es/fr/en | `resources/default_packages.py:479-492` | Paquete opcional `udcoref_xlm-roberta-lora` (no está en el paquete por defecto: hay que pedirlo) |
| `langextract.core.base_model.BaseLanguageModel.infer(batch_prompts, **kwargs)`, `ScoredOutput(score, output)` | 1.7.2 `core/base_model.py`, `core/types.py` | Existe |
| `lx.extract(..., model=, additional_context=, max_char_buffer=, batch_length=, max_workers=, extraction_passes=, fetch_urls=, resolver_params=, show_progress=)` | `extraction.py:45-75` | Existe (`fetch_urls` y `show_progress` son solo por nombre). `model_id` por defecto `gemini-3.5-flash`: nunca se usa |
| `suppress_parse_errors` | `extraction.py:398`, `resolver.py:296-345` | **Por defecto True** en `extract`: se pasa `False` |
| `SentenceTransformer(local_files_only, trust_remote_code)`, `util.semantic_search`, `util.pairwise_cos_sim`, `CrossEncoder.predict` | 6.3.0 | Existen (comprobado por importación e introspección) |

### 1.2 Paquetes de Stanza para es/fr/en con los procesadores de §3.1

Según `resources.json` de los recursos 1.15.0 (el que corresponde a Stanza 1.15.1), con el paquete `default` más la correferencia opcional:

| Idioma | tokenize | mwt | pos | lemma | depparse | ner | coref |
|---|---|---|---|---|---|---|---|
| es | combined_nocharlm | combined | combined_charlm | combined_nocharlm | combined_charlm | conll02 | udcoref_xlm-roberta-lora |
| fr | combined_nocharlm | combined | combined_charlm | combined_nocharlm | combined_charlm | wikinergold_charlm | udcoref_xlm-roberta-lora |
| en | combined_nocharlm | combined | combined_charlm | combined_nocharlm | combined_charlm | ontonotes-ww-multi_charlm | udcoref_xlm-roberta-lora |

Más sus dependencias (`pretrain`, `forward_charlm`, `backward_charlm`). **Ojo:** la correferencia `udcoref_xlm-roberta-lora` es un adaptador LoRA; necesita además el modelo base de Hugging Face del que deriva (`xlm-roberta-large` según el nombre del paquete), cargado con `local_files_only`. Sin él la correferencia no carga. B debe incluirlo en el manifiesto si no lo ha hecho.

## 2. Contrato 1.1.0 — propuesta de A (MINOR, retrocompatible)

Solo en `contracts/s9k_contrato/motor.py` y `conocimiento.py` (no se ha tocado `proveedores.py`, `version.py`, los esquemas ni los ejemplos):

| Hueco (§7) | Propuesta |
|---|---|
| `find` solo recibe nombres | `EntityProfile` mínimo (nombre, tipo, alias, ≤5 frases literales de contexto, descripción, idioma, privacidad obligatoria) y `CandidateLookup.find_contextual(vault_id, profile, limit)`. `find` se conserva; el motor usa `find` si el lookup de B aún no tiene `find_contextual` |
| `EntityCandidate` sin evidencia comparable | `evidences: list[Evidence]` (≤20, la misma DTO publicada, con cita y posición), `retrieved_by: list[RetrievalRoute]` (`nombre_exacto`, `alias`, `semantica`) y `similarity` (documentada como orden, no probabilidad). Todo opcional |
| `EngineInfo` con una sola biblioteca | `LibraryRef(name, version, role_es)` y `EngineInfo.libraries`. Los modelos siguen en `EngineInfo.models` (`ModelRef` ya existía). `library`/`library_version` se conservan |

Pruebas T01 añadidas (2): candidato con evidencia y perfil contextual (sin campos libres, privacidad obligatoria); lote con varias bibliotecas sin violaciones y lote 1.0.0 intacto.

`cd contracts && python -m pytest -q` con el venv: **PYTEST_RC=1 — 51 passed, 1 failed**: el único fallo es `test_artefactos_sincronizados[exportar_esquemas]` (`knowledge_batch.schema.json` desincronizado), **esperado** porque regenerar esquemas corresponde al organizador. En una copia temporal fuera del repositorio, tras `python -m herramientas.exportar_esquemas`, la suite da **52 passed** (rc=0). Pendiente del organizador: regenerar esquemas, subir `CONTRACT_VERSION`/`pyproject` a 1.1.0, registro de versiones del README y la parte de B (`ProviderKind` local en proceso).

## 3. Motor (`engine/s9k_engine/`)

| Módulo | Qué aprovecha de la biblioteca | Qué es propio |
|---|---|---|
| `stanza_adapter.py` | `Pipeline`, `Document`, `doc.ents`, `CorefChain`/`CorefMention` | Conversión de índices de palabra a caracteres; token multipalabra → intervalo real del token (marcado); anáfora cero como inferencia interna sin mención; todas las menciones NER se conservan; categorías numéricas/temporales de NER no son entidades; carga perezosa una vez por idioma con `download_method=None` |
| `langextract_adapter.py` | `lx.extract`, resolver, alineador, formato de salida | `PuenteProveedor(BaseLanguageModel)` → `ProviderSet.generation`; `finish_reason` length/error, salida vacía, excepción del proveedor y contexto estimado excedido → `RespuestaNoValida` (nunca se parsea); pasadas E y R independientes con `extraction_passes=1`, `suppress_parse_errors=False`, `fetch_urls=False`, `batch_length=max_workers=1`, validación de ejemplos en nivel ERROR; instrucciones y ejemplos genéricos en castellano (versión `e1-r1`) |
| `anchoring.py` | — (el estado del alineador no se usa como verdad) | `texto[ini:fin] == cita`; apariciones repetidas: cada aparición física una vez por pasada, pista del alineador solo si apunta a una aparición exacta libre, si queda una libre por orden, si no `ambiguo` (#664); coordenadas del documento con `chunk.char_start`; página por `offset_map` |
| `identity.py` | — (B aporta candidatos con Sentence Transformers) | Grupos locales solo por cadenas de Stanza compatibles y alias documentados; una cadena que une nombres distintos sin alias o tipos NER distintos se descarta; decisión con veredictos misma/distinta/insuficiente con citas de ambos lados; candidata sin evidencia no se confirma; varias confirmadas → `ambigua`; homónimo sin resolver o candidata con mismo nombre sin verificar → entidad `incierto` (no publicable, evita duplicados); componentes con un «distinta», tipos incompatibles o bloqueo no se unen (sin transitividad) |
| `claims.py` | Atributos de `Extraction` | Predicado abierto con código estable; rechazo de genéricos y de etiquetas no castellanas; polaridad, modalidad y atribución obligatorias (lo omitido o un valor fuera del enum se descarta, no se completa con el valor por defecto); `TemporalValue` literal (cifras ausentes de la cita = `fecha_no_sustentada`, sin fechas; calendario conservado; relativa sin referencia → desconocida con su texto); extremos dentro de la cita o, si el sujeto está omitido, por sus apariciones en el fragmento sin fabricar mención; reglas con condición literal |
| `verification.py` | — | Petición agrupada por fragmento a `ProviderSet.verification` (≤12 elementos), respuesta individual por id; ausente, repetido o desconocido = `no_comprobado`; sin verificador o respuesta cortada = nada sustentado |
| `engine.py` | `s9k_contrato` (`derive_id`, `validar_lote`, `es_publicable`, `clave_logica_afirmacion`) | `MotorIntegrado.process`: fragmento procesado solo si sus dos pasadas terminan; plazo comprobado antes de cada fragmento y de cada verificación (lo restante, pendiente); métricas y estados por código; deduplicación por clave lógica uniendo evidencias; contradicciones solo con mismo sujeto/predicado/objeto, polaridad opuesta y mismo tiempo (fuentes distintas = `versiones_discrepantes`); autoaceptación solo con `sustenta` y extremos publicables; cita de solo nombres bloqueada; `validar_lote` al final con salvaguarda (si hubiera violaciones se retiran todas las aceptaciones y se registra la incidencia) |

No se ha copiado núcleo semántico de `legacy/`. No hay perfiles, glosarios ni vocabulario de ninguna obra; los textos de ejemplo y de prueba son inventados.

## 4. Pruebas T02/T03 (`engine/tests/`, 18 casos)

Sin modelos: `stanza.Document` construido con su API pública (incluido un token multipalabra) y `CorefChain` simulada; LangExtract real con proveedor generativo simulado; verificador y `CandidateLookup` simulados. Invariantes protegidas: offsets exactos con acentos y MWT; NER sin relaciones conservada; solapes E/R conservados y duplicado semántico unido; pronombre de una cadena vinculado sin mención inventada; cita repetida (#664), ambigua e inventada; respuesta truncada (también con JSON válido), JSON roto, vacía, error y excepción del proveedor → fragmento fallido y lote parcial; sin verificador nada publicable; cita de solo nombres bloqueada; id sin respuesta = no comprobado; no se crea el modelo por defecto de LangExtract y la privacidad llega a cada petición; plazo agotado → pendientes sin llamadas; homónimos no fusionados; alias documentado con su cita; bloqueo humano → ambigua; A~B~C con A≠C sin unión; acusación atribuida a un personaje y modalidad fuera de contrato descartada; fecha ficticia sin inventar; fuente francesa con etiquetas castellanas; regla condicional y evento con participantes, lugar y afirmaciones. Cada lote se comprueba con `validar_lote` sin violaciones.

`python -m pytest engine -q -p no:cacheprovider` (venv, Python 3.13.5): **18 passed, PYTEST_RC=0**.

### 4.1 Mutaciones manuales (en copias fuera de la copia de trabajo, repetidas sobre el código final con torch 2.15.0; la copia de trabajo no se tocó)

| Mutación | Resultado |
|---|---|
| m1: aceptar la pista del alineador aunque apunte a una aparición ya usada | rojo (`test_t02_d…`), rc=1 |
| m2: unir homónimos del lote sin veredicto «misma» (fusión por nombre) | rojo (`test_t03_a…`), rc=1 |
| m3: aceptar `finish_reason=length` | rojo (2 casos de `test_t02_e…`), rc=1. Con JSON válido cortado el fragmento salía **procesado** (falso completo) |
| m4: no bloquear la cita de solo nombres | rojo (`test_t02_f…`), rc=1 |
| m5: completar con `hecho` una modalidad fuera del contrato | rojo (`test_t03_f…`), rc=1 |
| m6: ignorar varias identidades confirmadas (bloqueo humano) | rojo (`test_t03_e…`), rc=1 |

## 5. Comprobación local de Stanza con modelos reales (no CI)

Recursos autorizados (SD-05) descargados por B en el directorio común de modelos; ejecución con `HF_HUB_OFFLINE=1`, `download_method=None`, `package=None` y procesadores `tokenize, mwt, pos, lemma, depparse, ner` (la correferencia se intenta y, al faltar `FacebookAI/xlm-roberta-large`, no autorizado, se degrada y se registra `correferencia_no_disponible`). Texto sintético neutro de 3 frases por idioma, 2 hilos, máquina compartida con carga alta (media de carga ≈ 15) durante la medición:

| Idioma | Carga (s) | Análisis (s) | Pico RSS (MiB) | Palabras | Entidades NER | Offsets exactos |
|---|---:|---:|---:|---:|---|---|
| es | 74,2 | 3,19 | 1602 | 27 | Clara Montes PER, Valdorria LOC, Pedro Lasa PER | sí |
| fr | 15,8 | 0,63 | 1261 | 28 | Claire Montel PER, Valdorre LOC, Pierre Lasalle PER (con elisión `L'`) | sí |
| en | 31,0 | 0,55 | 1428 | 27 | Clara Mont PERSON, Valdor GPE, Peter Lass PERSON | sí |

Los tiempos incluyen el intento fallido de cargar la correferencia y están afectados por la carga de la máquina: son orientativos, no una medida de rendimiento. Primer intento fallido (registrado): con `package="default"` Stanza añadía procesadores del paquete completo (`constituency`, `sentiment`) que no están descargados; se corrigió pidiendo solo los procesadores de §3.1 (`package=None`).

Además, el motor completo (`crear_motor`) con Stanza real (es) y proveedores simulados produjo un lote `completo` sin violaciones de `validar_lote` (4 entidades, 1 afirmación, incidencia de degradación por correferencia), 24,8 s y 1604 MiB de pico. No es una medida semántica: la generación es simulada.

**Correferencia:** sin `xlm-roberta-large` no se ha podido comprobar con el modelo real; el adaptador está probado en CI con `CorefChain` construidas. Pendiente de autorización.

## 6. Limitaciones conocidas y decisiones pendientes

1. **Sin inferencia real.** Ollama sigue bloqueado: nada de LangExtract se ha ejecutado con Qwen. Saldo B02 sin consumir por A (18,3 min).
2. **Contexto estimado**: la comprobación previa usa 3 caracteres por token (cota, no tokenizador). El consumo real lo da `Usage` del proveedor de B.
3. **Reglas con condición**: la condición se conserva literal en la cita y en la proposición verificada, pero `Claim` no tiene un campo estructurado para ella. Propuesta para una extensión puntual (p. ej. `Claim.conditions: list[ObjId]` o `TypedValue` de condición) si H1 lo necesita.
4. **Atribución anidada** («X acusa de que Y…»): se representa la proposición atribuida; el acto de afirmar solo existe si el modelo lo extrae aparte. No se fabrica.
5. **Fusión de entidades ya publicadas** (`fusionar`/`separar`): el motor no las propone en esta ronda; solo vincula menciones a una publicada verificada.
6. **Alias nuevos de entidades ya publicadas**: sin lugar en el lote para añadirlos a una entidad no incluida; se pierden hasta definir la operación (propuesta: `IdentityOperation corregir` con alias).
7. **Fragmentos visuales** (`text` vacío): se marcan fallidos con incidencia; la visión es de B.
8. **Repetición de nombres sin cadena**: sin verificador, dos apariciones del mismo nombre en un documento quedan como entidades `incierto` (no publicables) para no fusionar por nombre. Coste en recobrado que H1 medirá.
9. Licencias GPL transitivas de Stanza (§1) y licencias de pesos: decisión del propietario.
10. Dependencias del lock instaladas en el CI: PyTorch CPU (~200 MB) en cada ejecución del grupo 2.
11. Correferencia: el adaptador intenta cargarla y, si falla, sigue sin ella registrando la degradación en cada fragmento; la aceptación no puede darse por completa mientras falte (§3.3).

## 7. Qué falta para la comprobación conjunta (§11 paso 3)

- Organizador: integrar la PR común del contrato 1.1.0 (esquemas, versión) y la parte de B.
- Acuerdos con B ya resueltos en esta ronda: fábrica `s9k_engine:crear_motor(dir_modelos_stanza=None, **opciones)` (si no se pasa el directorio se lee `S9K_STANZA_DIR`; sin él, cada fragmento falla con `stanza_no_disponible`); `EntityProfile.description_es` (el `texto_de_perfil` de B ya lo lee); `EntityCandidate.evidences`.
- Suite de integración de B con el venv común tras el cambio de torch: `python -m pytest integration -q -p no:cacheprovider` → **21 passed, 1 skipped, rc=0**.
- B: `find_contextual` con Sentence Transformers dentro de la bóveda y `EntityCandidate.evidences`; `ProviderSet` real; modelo base `xlm-roberta-large` de la correferencia en el manifiesto; chunks de calibración.
- Desbloqueo de Ollama y autorización de la ventana de inferencia; entonces: medir llamadas, tokens, subllamadas de LangExtract por fragmento, tamaño de `max_char_buffer`, tiempos y RAM, con el saldo de 18,3 min.
