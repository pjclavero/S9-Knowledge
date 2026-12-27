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

---

# Ronda 2 en VM110 (B02.4, orden del propietario §20)

**Base:** clon de `equipo-a/motor` en VM110 (máquina dedicada), `HEAD` de partida `1d21d5e`. Commits de esta ronda encima (el último figura en la entrega al organizador). Contrato 1.1.0 (PR #330) sin tocar. **Sin llamadas a Ollama/Qwen** (saldo B02 reservado para la comprobación conjunta); generación y verificación simuladas solo en pruebas.
Entorno: venv común (`engine/requirements.lock`), recursos de Stanza es/fr/en y `FacebookAI/xlm-roberta-large` (rev. `c23d21b0`) ya autorizados, siempre con `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1`. Toda ejecución con modelos, dentro de `flock` del cerrojo pesado común.

## R2.1 Qué se ha completado

| Orden §20 | Qué hace ahora el motor | Dónde |
|---|---|---|
| 1. Correferencia real | El adaptador pide `coref` (`udcoref_xlm-roberta-lora`) y convierte `CorefChain`/`CorefMention` a posiciones exactas del documento. **Hallazgo medido:** el modelo de castellano no crea nodos vacíos para el sujeto omitido: mete el **verbo** en la cadena («Fue», «procuraba», «formó»…). Antes eso se habría convertido en una mención de entidad con el texto de un verbo. Ahora un verbo de una sola palabra sin sujeto explícito (`nsubj`/`csubj` en `depparse`) de una cadena es una `CeroAnafora` (inferencia interna anclada a la palabra real, nunca `Mention`); con sujeto explícito se descarta; los nodos vacíos (tuplas) se tratan igual atándose a su palabra. Las menciones de cadena no nominales (p. ej. adverbios) se descartan y se cuentan | `stanza_adapter.py` |
| 1. Cadenas → identidad | Stanza da sintagmas completos («el valeroso Amadís») y NER/LangExtract el nombre («Amadís»). El nombre se une a la cadena **solo si contiene el núcleo sintáctico del sintagma o una palabra en aposición** (`appos`, `flat`, `compound`): «la capitana Irene Valdés» sí; «la hermana de Tomás Ruiz» no arrastra a Tomás (`nmod`). Se mantiene: cadena que une nombres propios distintos sin alias o tipos NER distintos = descartada (sin transitividad) | `engine.enlazar_nucleos`, `identity.construir_grupos` |
| 1. Sin aceptar agrupaciones | Pronombres y descripciones unidos solo por una cadena quedan **`no_resuelta` con la entidad como candidata**; pasan a `resuelta` solo si una afirmación que pasa por ellos queda `sustentado` por el verificador, que ve en la proposición «X se refiere a Y, según la correferencia» y la frase literal del antecedente. Los nombres iguales unidos por la cadena sí se agrupan (dos señales: superficie y modelo) | `engine.consolidar`, `engine.contexto_coref` |
| 1. Pro-drop sin citas inventadas | Un extremo que no está en la cita se resuelve solo si **dentro de la cita** hay un pronombre/descripción o un verbo con sujeto omitido de una cadena y esa cadena contiene un antecedente con el texto del extremo. La cita sigue siendo el texto real; la frase del antecedente se añade como **segunda `Evidence`** (anclada) y como cita para el verificador. Sin ese apoyo, el extremo se resuelve por sus apariciones pero la afirmación queda bloqueada (`extremo_omitido_sin_estructura`, candidato no publicable) | `claims.localizar_extremo`, `engine.referente_de` |
| 2. Contexto de Stanza en LangExtract | Pasada E: entidades NER con su tipo castellano y cadenas («A ~ B; sujeto omitido de: «compró»»), marcadas como pistas. Pasada R: entidades del fragmento y cadenas; nueva regla en la instrucción para dar el referente literal de un sujeto omitido o pronominal (instrucciones `e2-r2`). LangExtract no recibe posiciones: todo lo que devuelve se ancla por código contra el texto (lo que no aparece literalmente se descarta, `anclaje_ausente`) | `engine.pistas_e/pistas_r`, `langextract_adapter.py` |
| 3. Identidades | Sin cambios de política: alias solo documentados con cita; homónimos sin veredicto «misma» no se unen; candidatas solo semánticas (sin nombre/alias común) no bloquean ni fusionan, aunque su similitud sea 0,97; `blocked_merge_ids` → `ambigua`; sin transitividad. NER sin relaciones se conserva. Nueva prueba de no fusión por similitud | `identity.py` |
| 4. Pasada R | Igual que ronda 1 (relaciones dirigidas, atributos, eventos con participantes, fechas literales, negación, atribución obligatoria, contradicciones, reglas con condición literal en la cita y en la proposición verificada). Corregido un defecto que habría aparecido con la nueva regla: el bloqueo de un valor (`object_value`) pisaba un bloqueo previo del borrador | `engine.preparar_claim` |
| 5. Lote | Estados, ids, métricas y descartes por código; nuevos motivos de descarte en castellano (`correferencia_sin_confirmar`, `extremo_por_cadena_descartada`, `referente_ambiguo`, `nucleo_ambiguo`, `mencion_coref_no_nominal`, `verbo_con_sujeto_en_cadena`, `mencion_cruza_fragmentos`). `EngineInfo.models` incluye el manifiesto de Stanza (paquete por procesador e idioma con su MD5 de `resources.json`, y el modelo base de la correferencia) | `engine.lote`, `AnalizadorStanza.modelos` |
| 6. Memoria, plazos y reanudación | Un `Pipeline` por idioma, **cargado bajo demanda y reutilizado** en todos los fragmentos y lotes del proceso; como mucho `max_idiomas_residentes=1` a la vez (al pedir otro idioma se libera el anterior y se devuelve memoria con `gc` + `malloc_trim`); el motor **ordena el trabajo por idioma** para no alternar cargas. Ventana lingüística de fragmentos contiguos (mismo documento, revisión, hash e idioma, sin hueco: mapa explícito tramo→fragmento; menciones que cruzan un límite se descartan) con `max_caracteres_ventana=2000` fijado por medición (R2.4). **Reanudación mínima:** caché LRU del análisis de Stanza por fragmento (clave: bóveda, fragmento, documento, revisión, hash, fragmentación, posiciones, idioma y correferencia); un reintento o continuación no repite Stanza. El checkpoint persistente sigue siendo de B (§8). `motor.liberar_modelos()` para que B libere Stanza antes de cargar e5; el motor de A no carga e5. `motor.diagnostico`: ventanas, tiempos, cargas, liberaciones y pico de RSS | `stanza_adapter.py`, `engine.py` |

## R2.2 Pruebas

`PYTHONPATH=contracts python -m pytest engine -q -p no:cacheprovider` en VM110 (venv común, Python 3.13.5): **22 passed, 1 skipped, PYTEST_RC=0**. El omitido es la prueba con modelos reales (marca `modelos`, requiere `S9K_STANZA_DIR`); en CI no se carga ningún modelo.

Pruebas nuevas (4 sin modelos + 1 local; `test_t03_d` incluye además el orden relativo de candidatas semánticas), en `engine/tests/test_correferencia.py`:

| Prueba | Garantía |
|---|---|
| `test_t03_c_correferencia_aplicada_sujeto_omitido_y_sin_aceptacion_automatica` | Verbo de cadena ≠ mención; sujeto omitido con cadena → afirmación publicable con 2 evidencias (cita real + frase del antecedente); sin cadena → bloqueada; «la hermana de Tomás Ruiz» ~ «Ella» no arrastra a Tomás; clítico de la cadena sin confirmar → `no_resuelta` con candidata; pistas de Stanza en el prompt de la pasada E |
| `test_ventana_contigua_correferencia_entre_fragmentos_y_reutilizacion` | Una llamada de Stanza por ventana; pronombre del 2.º fragmento resuelto al nombre del 1.º con posiciones exactas en coordenadas del documento; la evidencia del antecedente queda en su fragmento; reprocesar no repite Stanza |
| `test_t03_d_similitud_semantica_no_fusiona` | Candidata solo semántica (similitud 0,97, otro nombre) con «insuficiente»: entidad nueva publicable y sin operación; solo «misma» con citas de ambos lados vincula |
| `test_un_pipeline_residente_y_carga_agrupada_por_idioma` | es→fr→es: nunca más de un Pipeline residente; el motor con documentos es, fr, es carga cada idioma una vez; sin modelo de coref se degrada con incidencia |
| `test_stanza_real_correferencia_con_offsets_exactos` (marca `modelos`) | Recursos reales: coref cargada, al menos una cadena, offsets exactos, lote válido |

Cambio en una prueba existente (`test_motor.py::caso_base`): se añade la cadena «Irene Valdés ~ la capitana» porque, con la regla nueva, un objeto que no está en la cita («Irene Valdés» frente a «la capitana») necesita apoyo estructural para publicarse. Sin esa cadena la afirmación queda candidata, que es el comportamiento buscado.

### R2.3 Mutaciones (copias fuera del clon; el árbol de trabajo no se tocó; commit previo)

| Mutación | Resultado |
|---|---|
| m7: el verbo de una cadena se trata como mención | rojo (`test_t03_c…`), rc=1 |
| m8: el sujeto omitido sin estructura no bloquea | rojo (`test_t03_c…`), rc=1 |
| m9: unir el nombre a la cadena por inclusión, sin núcleo | rojo (`test_t03_c…`), rc=1 |
| m10: aceptar la correferencia sin confirmación | rojo (`test_t03_c…`), rc=1 |
| m11: posiciones de ventana sin el mapa tramo→fragmento | rojo (`test_ventana…`), rc=1 |
| m12: fusionar con la candidata si la similitud ≥ 0,9 | rojo (`test_t03_d…` y `test_t03_a…`), rc=1 |
| m13: no agrupar el trabajo por idioma | rojo (`test_un_pipeline…`), rc=1 |
| m14: no reutilizar el análisis | rojo (`test_ventana…`), rc=1 |
| m15: llevar al verificador todas las candidatas semánticas, sin orden relativo | rojo (`test_t03_d…`), rc=1 |

Las mutaciones m1-m6 de la ronda 1 no se han repetido (su código no cambió salvo el bloqueo de `preparar_claim`, cubierto por m8).

Las 9 mutaciones se ejecutaron de nuevo sobre el código final (tras las correcciones de R2.5): todas rojas, rc=1.

## R2.4 Medición real de Stanza con correferencia (VM110, bajo el cerrojo pesado)

Fragmentos de calibración de B (carpeta de calibración de A, solo lectura; su texto no se copia al repositorio). 4 hilos, sin red. `AnalizadorStanza` del motor, un fragmento por ventana. RSS de `/proc/self/status` (VmHWM = pico).

| Fragmento | Idioma | Caracteres / palabras | Carga (s) | Análisis (s) | RSS pico / residente tras (MiB) | Menciones (NER) | Cadenas | Sujetos omitidos (verbo) | Offsets exactos |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| `cal-10` frag. 0 (narrativa clásica) | es | 1824 / 410 | 12,9 | 9,9 | 5851 / 5097 | 45 (14) | 7 | 18 | sí |
| `cal-13` frag. 0 (biografía histórica) | es | 1489 / 299 | (reutilizado) | 3,9 | 5851 / 5106 | 48 (28) | 9 | 5 | sí |
| `cal-05` frag. 0 (narrativa) | fr | 1984 / 461 | 10,4 | 10,0 | 5851 / 4936 | 108 (15) | 36 | 0 | sí |

(Análisis = total de la llamada menos la carga.) Cargas: es 1, fr 1; al pasar a francés se liberó el castellano (residente final solo `fr`, y el RSS bajó). Descartes medidos: `mencion_coref_clausula` 2 y 6, `mencion_coref_no_nominal` 1, 5 y 1, `verbo_con_sujeto_en_cadena` 1. Ejemplos de cadenas (texto abreviado): es, un personaje anónimo → [le, él, sí mismo, su, se…] + verbos con sujeto omitido [Fue, procuraba, estaba, formó, borró…]; «el valeroso Amadís» ~ [su, se, la suya, la] + [añadió, quiso]; «la Orden del Temple» ~ «la orden» ~ «la orden»; fr, un narrador ~ «Athos» ~ «le comte» ~ [il, son…]. Errores visibles del modelo: en `cal-13` une a «emperador Federico II» con «rey Federico II de Sicilia» (dos personas distintas) y a «Roger de Flor» con «Roger»; la regla de nombres distintos sin alias descarta ambas cadenas (no hay fusión, pero se pierden sus pronombres).

Motor completo sobre `cal-10` con Stanza real (análisis reutilizado de la caché) y generación/verificación simuladas vacías: lote `completo_sin_hechos`, **0 violaciones** de `validar_lote`, 45 menciones (14 resueltas = NER; 31 `no_resuelta`, de ellas 7 pronombres con candidata sin confirmar), 14 entidades. No es medida semántica.

Medición exploratoria previa (mismo día, script fuera del repo): una ventana de 2 fragmentos contiguos de `cal-10` (3547 caracteres) llevó el pico a **7229 MiB** (con 1824 caracteres, 5810). Con 8 GB, una ventana mayor que un fragmento de ~2000 caracteres no es segura: de ahí `max_caracteres_ventana=2000` (fragmentos pequeños contiguos sí se agrupan). El Equipo B mide, con su recorrido, primera carga ≈147 s (disco frío), residente 4,5-4,8 GiB y pico 5,9 GiB: coherente con lo anterior.

Prueba marcada con modelos reales: `S9K_STANZA_DIR=… pytest engine -m modelos` → **1 passed, PYTEST_RC=0** (22,4 s).

## R2.5 Hallazgos del Equipo B sobre el commit anterior y respuesta

| Hallazgo de B | Respuesta |
|---|---|
| Menciones de cadena no nominales («fue», «Ejerció», «también», cláusulas) llegaban a identidad | Corregido: verbo de una palabra → `CeroAnafora` (no mención); palabra única no nominal → descartada; tramo cuyo **núcleo** no es nominal → descartado; tramo de más de 8 palabras con verbo → cláusula, descartado. Además, las menciones solo de cadena nunca anclan una entidad ni consultan candidatos (solo los grupos con un nombre NER/LangExtract) |
| Similitudes de e5-small comprimidas (≈0,85-0,90) | La similitud nunca decide: ni fusiona ni bloquea. Ahora además solo ordena: se conservan las candidatas por nombre/alias y, de las solo semánticas, las 3 mejores **por orden relativo** (sin umbral absoluto); las demás se cuentan (`candidata_semantica_fuera_de_ranking`) y no llegan al verificador |
| Primera carga ≈147 s, residente 4,5-4,8 GiB | Una carga por idioma y proceso, reutilizada; un idioma residente; `liberar_modelos()` |
| Reintentos en una sola capa | El puente no reintenta (`PuenteProveedor.generar` llama una vez; un fallo marca el fragmento fallido con `retryable`). Los reintentos quedan en `params.max_retries` del proveedor de B |

## R2.6 Limitaciones y riesgos

1. **Nada semántico medido.** Sin Qwen; la comprobación conjunta la lanza el organizador con este commit.
2. **Cadenas con nombres parciales** («Roger de Flor» ~ «Roger») se descartan enteras por la regla anti-fusión: se pierden sus pronombres. Aceptarlas por inclusión de nombre fusionaría casos como los dos Federico II medidos. Decisión conservadora; H1 medirá el coste en recobrado.
3. **Correferencia confirmada solo vía afirmaciones**: un pronombre que no participa en ninguna afirmación sustentada queda `no_resuelta` con candidata. Reduce el recobrado de pares de identidad a cambio de no aceptar agrupaciones automáticas.
4. **Sujeto omitido en francés/inglés**: no aplica (no hay pro-drop); en castellano depende de que el modelo meta el verbo en la cadena (medido: 18 y 5 verbos en dos fragmentos).
5. **Ventana**: con fragmentos de ~2000 caracteres no hay correferencia entre fragmentos (memoria). Se registra; no se afirma correferencia global.
6. Eventos: sus participantes omitidos se resuelven igual, pero la frase del antecedente no se añade todavía a la evidencia del evento (sí a las afirmaciones).
7. La caché de análisis vive en el proceso del motor (B debe reutilizar la instancia); no hay checkpoint persistente en A.

## R2.7 Cambios de contrato propuestos (no aplicados)

- `Claim.condition_text` (o `conditions: list[ObjId]`): hoy la condición de una regla solo queda literal en la cita y en la proposición verificada.
- Un estado de resolución de mención «propuesta» (o `Mention.resolution_source`), para distinguir un vínculo de correferencia no confirmado de una mención sin hipótesis; hoy se usa `no_resuelta` + `candidate_entity_ids`.
- Operación de alias nuevo sobre entidad ya publicada (pendiente de la ronda 1, punto 6).

# Ronda 3 (defectos de la primera comprobación conjunta real)

Base: `82edf25` (integrada como `bf44507`). Sin inferencia: ninguna llamada a Ollama ni a Qwen; todo con pruebas sin modelo, mutaciones y, para el tipado, Stanza real sobre una frase inventada.

## R3.1 Defecto 1 — falso completo (criterio absoluto de H1)

- `verification.verificar` devuelve `no_ejecutados`: los elementos cuya petición lanzó excepción, se cortó (`finish_reason` ≠ `stop`) o devolvió JSON no válido. Las incidencias llevan ahora `(código, reintentable, detalle)`; la excepción del proveedor conserva su `codigo` (p. ej. `presupuesto_agotado`) y su `retryable` (por defecto reintentable: una verificación no hecha siempre se puede repetir).
- `engine.verificar` sabe qué fragmentos dependen de cada elemento (soporte: su fragmento; identidad con publicada: los fragmentos del grupo; identidad dentro del lote: los de ambos grupos). El plazo agotado antes de verificar cuenta igual.
- Si algún fragmento queda con verificación necesaria sin ejecutar: pasa de procesados a `chunk_ids_pending`, se emite `verificacion_no_ejecutada` (error, `retryable=True`) por fragmento, se retira todo lo que aportaba (menciones, borradores, alias, frases) y se **consolida otra vez solo con los veredictos ya obtenidos** (memoria por contenido del elemento; ninguna llamada nueva). Resultado: `outcome=parcial`; lo de los demás fragmentos se conserva.
- Se mantiene: **sin verificador configurado** el lote sigue `completo_sin_hechos` (lo exige `test_t02_f`: no hay nada que verificar con qué; nada se publica). Si el organizador quiere que también sea `parcial`, es un cambio de criterio y se pide.

## R3.2 Defectos 2, 5 y 7 — instrucciones, cópula y coste

- Instrucciones `e3-r3`, genéricas y en castellano, más cortas. R pide «TODOS los hechos; una frase puede tener varios», y la regla de cópula: con ser/estar/parecer `p` es el atributo (profesión, cargo, nacionalidad…) y `v` su valor. Salvaguarda en código: un predicado copulativo (`fue`, `es`, `era`, `ser`, `estar`…) se descarta (`predicado_copulativo`).
- E: cargos, títulos, profesiones, gentilicios y descripciones no son entidades; nombres enumerados, uno por extracción; nunca el tramo coordinado.
- Ejemplo R nuevo, inventado («Íñigo Sala, cartógrafo nacido en Puerto Ceniza hacia el año 312, sirvió a la Hermandad del Faro. Según la cronista Lía Brun, nunca visitó Valdeluz. Si un viajero…»): una frase con atributo de profesión, evento de nacimiento con lugar y fecha aproximada y relación; negación atribuida con sujeto omitido; regla.
- **Salida más corta** (prioridad indicada por B): claves de atributo cortas (`s`, `o`, `v`, `p`, `pol` `+`/`-`, `mod`, `atr`, `h`, `vh`, `t`, `tp`, `ti`, `tf`, `cond`, `tipo`, `part`, `ta`; el código acepta también las largas); no se pide `predicado_original` (se toma la cita); y el ejemplo se presenta en **JSON compacto, una extracción por línea, sin sangría** (`FormatoCompacto`, subclase del `FormatHandler` de LangExtract; mismo analizador), porque el modelo imita la sangría del ejemplo y eso eran tokens generados sin información. `extraction_text` se mantiene: el anclaje del código lo necesita para localizar el hecho.
- Sobre el parseo: con `suppress_parse_errors=False` un JSON roto ya hacía fallar la pasada (no se pierden extracciones en silencio). El recobrado bajo encaja con las instrucciones (una relación por frase de facto y `fue` como predicado, que además se descartaba o rechazaba); no puedo medirlo sin inferencia.

Coste estimado (sin inferencia; tokens ≈ caracteres/3, que sobrestima ≈8 % frente a lo medido por B; velocidades medidas por B: prellenado ≈28 tok/s, generación ≈5,7 tok/s). Texto inventado de 1000 caracteres; salida equivalente de 8 entidades y 8 afirmaciones:

| | Antes (`e2-r2`) | Ahora (`e3-r3`) |
|---|---|---|
| Entrada fija E / R (tokens) | 627 / 1254 | 557 / 919 |
| Entrada total E+R por 1000 caracteres | 2547 → ≈91 s | 2142 → ≈76 s |
| Salida E (8 entidades) | 210 | 191 |
| Salida R (8 afirmaciones) | 751 (≈94 por afirmación) | 490 (≈61 por afirmación) |
| Salida total → tiempo | 961 → ≈169 s | 681 → ≈119 s |
| **Extracción por 1000 caracteres** | **≈260 s** | **≈196 s** (−25 %) |

La verificación va aparte (≈1 petición por fragmento y tipo, en lotes de 12). Advertencia: al pedir todos los hechos, el número de extracciones por frase debe subir; el coste por hecho baja ≈35 %, el coste total por 1000 caracteres puede no bajar tanto. Es una estimación, no una medida.

## R3.3 Defecto 3 — alias

- En R, un predicado de alias (`conocido como`, `llamado`, `apodado`, `alias`, `apodo`, `sobrenombre`, `denominado`…) no crea afirmación: se convierte en alias del sujeto, con la cita como evidencia.
- Un valor coordinado («X y Y», «X, Y o Z») se separa: cada nombre se ancla literalmente en la cita y es un alias distinto. Una parte sin mayúscula («señor») no es alias.
- Los tramos coordinados de varios nombres no crean entidad (siguen como mención de tipo descripción); un nombre NER contenido en otro nombre válido («Barr» dentro de «Nikolai Barr») queda absorbido.
- El verificador ya no ve una relación `fue_conocido_como` (era la que rechazaba): el alias se publica con evidencia y la identidad sigue el camino normal.

## R3.4 Defecto 4 — tipado

Con sintaxis y morfología de Stanza (ninguna lista de palabras), una mención NER/LangExtract no ancla entidad si es: tramo coordinado de nombres; descripción (coma, verbo, más de 8 palabras, o posesivo sin nombre propio: «su madre»); predicado nominal (su palabra tiene cópula: «Era Principe y señor»); adjetivo suelto; sustantivo común con mayúscula («General»); o núcleo de un nombre propio contiguo que queda fuera del tramo («Príncipe» en «Príncipe Federico»: el dependiente «Federico» sí vale). Queda como mención de tipo descripción, se cuenta en `discarded_by_reason`.

Comprobado con Stanza real sobre una frase inventada que reproduce los patrones del informe: «General» → cargo; «Principe» (con cópula) → predicado nominal; «Príncipe» (de «Príncipe Federico») → nombre parcial; «su madre» y «Alemán, llamado … Federico» → descripción; «Ulrich von Brand y Ulrico Brande» → tramo coordinado; «Ulrico Brand», «Brindiz», «Federico» → válidas. **Residual conocido**: un gentilicio con mayúscula en aposición («Ulrico Brand, Alemán,») sale `PROPN`/`appos` en Stanza, igual que un nombre en aposición («la ciudad, Brindiz,»): sin lista de palabras no lo distingo; depende de la instrucción E.

## R3.5 Defecto 6 — identidad por variante gráfica

- Dos nombres normalizados con la misma inicial, longitud ≥ 4 y semejanza ≥ 0,8 («Brindiz»/«Brindisi») son candidata plausible: se verifica con citas de ambos lados; sin veredicto «misma», la entidad nueva queda retenida (no publicable) con la candidata, **nunca fusionada**. También entre grupos del mismo lote.
- Las candidatas solo semánticas no confirmadas se proponen en `candidate_entity_ids` sin retener la publicación.

## R3.6 Pruebas y mutaciones (VM110, rc real)

- `PYTHONPATH=contracts python -m pytest engine -q -p no:cacheprovider` → **28 passed, 1 skipped, PYTEST_RC=0** (6 pruebas nuevas en `tests/test_ronda3.py`).
- Con modelos reales (`-m modelos`, bajo el lock compartido) → **1 passed, PYTEST_RC=0**.
- Mutaciones (harness fuera del repo, copia aislada por mutante), todas en ROJO con rc=1, además de m7-m15 de la ronda 2 (siguen en ROJO):

| Mutante | Defecto | Prueba que lo detecta |
|---|---|---|
| m16 lote completo pese a verificación no ejecutada | 1 | `test_1_*` (3) |
| m17 la segunda consolidación vuelve a llamar | 1 | `test_1_sin_llamadas_nuevas_tras_retirar_fragmentos` |
| m23 error del proveedor no reintentable | 1 | `test_1_verificacion_no_ejecutada_no_es_completo[excepcion]` |
| m18 alias coordinado entero | 3 | `test_3_alias_explicitos_coordinados_y_copula` |
| m19 alias como relación | 3 | ídem |
| m21 tramo coordinado como entidad | 3 | ídem |
| m20 cargos y descripciones como entidad | 4 | `test_3_*`, `test_4_*` |
| m24 predicado nominal como entidad | 4 | `test_4_*` |
| m25 título núcleo como entidad | 4 | `test_4_*` |
| m22 variante gráfica no retiene | 6 | `test_6_variante_grafica_propuesta_sin_fusion` |

## R3.7 Riesgos y pendientes

1. Nada semántico medido: recobrado, tipado y alias con Qwen solo los mide B en la siguiente comprobación conjunta.
2. Un fallo de verificación retira el fragmento entero (también lo que sí se verificó en él). Es lo conservador para «nada completo sin verificar»; el reintento repite el fragmento completo.
3. Si la verificación de identidad falla, se retiran todos los fragmentos de los grupos implicados; con un nombre muy repetido puede ser casi el lote entero.
4. Gentilicio con mayúscula en aposición: residual (R3.4).
5. La regla «núcleo de nombre propio contiguo» descarta también un nombre de pila suelto si el apellido va pegado y fuera del tramo; la entidad queda en el tramo completo.

# Ronda 4: rendimiento (orden del propietario del 20-12-2026)

Base: `equipo-a/motor` local `01358fe` (integrado por el organizador como `4647021`). Dentro de la arquitectura aprobada (Stanza + LangExtract + verificación; sin bibliotecas, modelos ni dependencias nuevas; solo `engine/`). **Ninguna llamada a Ollama ni a Qwen**: todo lo que sigue son estimaciones con un contador y un proveedor simulado; la medida real la hará el organizador con B.

## R4.1 Método

- **Contador** (`s9k_engine/coste.py`, `ContadorProveedor`): envuelve el proveedor de generación o de verificación del contrato y anota por llamada la etapa (E, R, verificación de soporte, verificación de identidad), los caracteres de entrada (sistema + prompt), la parte fija de la etapa (instrucciones + ejemplos o sistema), el texto del documento, la salida y el **prefijo común con la llamada anterior** (lo que la caché de prompt de Ollama no vuelve a evaluar si las llamadas son consecutivas en la misma ranura; se simula una sola ranura). Tokens ≈ caracteres / 3 (sobrestima ≈8 % frente a lo medido por B); tiempo = prellenado no reutilizado / 28 tok/s + salida / 5,7 tok/s (velocidades medidas por B).
- **Carga simulada** (`engine/medicion/medir_coste.py`, fuera del CI): fragmentos de calibración analizados con **Stanza real** (bajo el cerrojo; los análisis quedan fuera del repositorio) en tres tamaños: ~300 caracteres (4 recortes por frase, es/fr), ~2000 (8 fragmentos, es/fr) y ~8000 (2 uniones de fragmentos contiguos, es y fr). El generador simulado responde con la **misma carga en las dos versiones**: entidades = NER de Stanza; hechos = verbos con sujeto y objeto nominales en el análisis de dependencias (3,4 hechos por 1000 caracteres); cada versión en su formato de salida. El verificador simulado responde «sustenta» (soporte) y «misma» (identidad; también se mide el peor caso «insuficiente»). En la versión anterior se supone una `nota` de 90 caracteres por veredicto (su prompt la pedía). No predice lo que extraerá Qwen: sirve para comparar formatos, número de llamadas y reutilización.
- Reproducible: `medir_coste.py stanza <calibración> <análisis.pkl>` (con `S9K_STANZA_DIR`, bajo el cerrojo) y `medir_coste.py medir <análisis.pkl>` con el motor de cada versión en `PYTHONPATH`.

## R4.2 Diagnóstico de la versión anterior (`e3-r3`), 8 fragmentos de ~2000 caracteres (14 012 car.)

| Etapa | Llamadas | Entrada tok | Prellenado tok | Salida tok | s | % |
|---|---:|---:|---:|---:|---:|---:|
| E | 8 | 11 752 | 11 733 | 2 293 | 821 | 15 % |
| R | 8 | 14 343 | 14 322 | 2 711 | 987 | 18 % |
| Verificación de identidad | 9 | 15 839 | 14 631 | 5 195 | 1 434 | 26 % |
| Verificación de soporte | 20 | 19 951 | 16 336 | 9 233 | 2 203 | 40 % |
| **Total** | 45 | 61 885 | 57 023 | 19 432 | 5 445 (**389 s / 1000 car.**) | |

A dónde iba el coste (el hardware no es la causa principal):
1. **Verificación = 66 %**. Cada veredicto generaba `{"id","veredicto","nota"}` con una explicación libre (≈65 tokens de salida por elemento a 5,7 tok/s); cada elemento repetía su cita completa.
2. **Identidad cuadrática**: cada par de grupos con el mismo nombre era un elemento (186 pares en 8 fragmentos); con un nombre repetido n veces sin cadena, n(n−1)/2 verificaciones.
3. **E regeneraba las entidades que Stanza ya había encontrado** (NER): 2 293 tokens de salida para re-escribir nombres conocidos.
4. **R copiaba la cita** («el fragmento literal más corto que sostiene el hecho») en cada hecho: ≈59 tokens por hecho.
5. **Prefijo no reutilizable**: LangExtract coloca el contexto variable (pistas de Stanza) entre las instrucciones y los ejemplos, y E/R se alternaban por fragmento: ninguna llamada compartía con la anterior más que unas líneas.

## R4.3 Cambios aplicados

| # | Cambio | Efecto medido (~2000) | Garantía conservada | Prueba / mutante |
|---|---|---|---|---|
| 1 | **Prefijo estable**: el puente inserta el contexto de Stanza tras los ejemplos (justo antes del texto); **pasadas agrupadas**: primero E de todos los fragmentos, después R. Un fragmento sigue contando solo si E y R terminan bien | Prellenado E 11 733→7 754 y R 14 322→7 686 tok (con caché de Ollama) | El contexto no se pierde; atomicidad por fragmento | `test_prefijo_estable_…`; m26, m27, m45 |
| 2 | **E no repite las entidades NER**: el contexto las lista como «ya detectadas (tipo provisional)» y E solo las repite para precisar el tipo; añade las que faltan y los alias | Salida E 2 293→296 tok (simulado: solo se precisan las «otra entidad») | La entidad NER se conserva y se publica con su tipo (NER o el precisado por E) | `test_entidad_ner_no_repetida_…`; m45 |
| 3 | **Salida mínima en R** (instrucciones `e4-r4`): `extraction_text` = solo el predicado literal (con su negación); el código ancla la **oración completa de Stanza** como cita (elige la que contiene más extremos literales; empate → pista del alineador; si no, ambiguo y se descarta); extremo repetido en la oración → aparición dentro del tramo o, si no, la más cercana y única; `p` omitible solo en castellano (en otra lengua es obligatorio: CA-01); `f` = «polaridad modalidad atribución» en una clave (exactamente tres partes o se descarta: la omisión nunca se completa); sufijo de atributos `_` | Salida R 2 711→1 648 tok (≈59→36 por hecho); mismas 46 afirmaciones y 42 aceptadas que antes | Anclaje exacto (la cita es texto real verificado); «solo nombres» se comprueba sobre el tramo que señaló el modelo; el verificador ve la oración entera (negación incluida) | `test_salida_minima_…`, `test_extremo_repetido_…`, `test_…otra_lengua…`, `test_cita_de_solo_nombres_…`; m28-m31, m44 |
| 4 | **Verificación compacta**: salida `{"id":"veredicto"}` sin nota (esquema con `enum`); cada cita una sola vez por petición, referida por número; hasta 24 elementos o 9000 caracteres por petición | Soporte: salida 9 233→1 077 tok; llamadas 20→11 | Veredicto individual por id; ausente, desconocido o **id duplicado (también clave JSON duplicada)** = no comprobado; respuesta rota = no ejecutada (falso completo prohibido, ronda 3) | `test_verificacion_compacta_…`; m32 |
| 5 | **Identidad por grupos del mismo nombre**: un elemento con una cita de cada grupo (hasta 6, con un ancla común si hay más); «misma» solo si TODAS designan la misma entidad; si no es «misma», se verifican sus pares como antes. Las variantes gráficas siguen por pares | Identidad: 186 pares → 45 grupos + 24 pares; salida 5 195→105 tok | Nada se une sin veredicto «misma» explícito; un «distinta» entre pares sigue bloqueando la unión | `test_identidad_mismo_nombre_…`, `test_identidad_grupo_grande_…`, `test_t03_e` (sin cambios de criterio); m42, m43 |
| 6 | **Verificación por regla sintáctica** (`regla_sintactica.py`, `SupportMethod.regla`): solo afirmaciones de narrador, afirmativas, de hecho, sin tiempo ni hablante, extremos literales únicos sin correferencia, cita = una oración, y Stanza da: verbo del predicado = raíz, finito, indicativo, no futuro, sin auxiliares ni otros dependientes; un único `nsubj` nominal dentro del sujeto; un único objeto nominal dentro del objeto; preposición del predicado = `case` de ese objeto; sin negación, comillas, rayas, interrogación ni discurso referido en la oración | 2 de 46 afirmaciones (≈4 %): ganancia pequeña en narrativa; se mantiene porque es segura y gratuita | Lo dudoso va siempre al verificador generativo | `test_regla_sintactica_…` (12 casos); m33-m39 |
| 7 | **Caché de respuestas** en el proceso del motor: clave = bóveda, instantánea de configuración, versión de instrucciones, privacidad, límite y SHA-256 de sistema + prompt + esquema; solo se guarda una respuesta **analizada con éxito** | Un reintento o continuación no repite E/R ni verificaciones ya hechas | Nunca entre bóvedas; una respuesta rota no se reutiliza | `test_cache_…` (2); m40, m41 |

`motor.diagnostico` registra ahora llamadas y respuestas reutilizadas por etapa y las afirmaciones verificadas por regla.

## R4.4 Evaluadas y no aplicadas

| Idea | Cifras | Decisión |
|---|---|---|
| (c) Ventanas del LLM mayores que el fragmento | ~8000 car.: 131 s/1000 con caché y 140 sin caché frente a 112 y 144 con ~2000: con el prefijo reutilizado no amortiza nada y la verificación crece; además más salida por llamada (riesgo de corte) y peor recobrado conocido de extracciones largas | No |
| (f) Preselección de frases con Sentence Transformers | Solo ahorraría prellenado de frases sin hechos (el texto pesa ≈24 s/1000 entre E y R; ≈7 s/1000 si un 30 % no tuviera hechos); riesgo directo de recobrado; A no carga e5 (es de B) | No |
| (b) Extremos por índice de entidad | ≈4-6 tokens por hecho (≈2 s/1000); pierde el autocontrol de copiar el literal (un índice equivocado ancla otra entidad presente) | No |
| Omitir `f` cuando es «+ hecho narrador» | ≈6 tokens por hecho; reabre la regla de la ronda 1 «la omisión no se completa con valores por defecto» | No |
| **Fundir E y R en una llamada** | −≈18 s/1000 (texto y contexto se envían una vez) | **Propuesta**: cambia la decisión de dos pasadas (especificación §4.4); requiere autorización y medida de calidad |
| **Entidades NER verificadas por concordancia** (tipo NER de Stanza + E, sin verificador generativo) | Las entidades son ≈75 % de los elementos de soporte: −≈20-25 s/1000 | **Propuesta**: no es una prueba determinista del significado; requiere autorización y medida de precisión en H1 |

## R4.5 Antes y después (estimación, misma carga)

| Tamaño | Versión | Llamadas E/R/VS/VI | Entrada tok | Prellenado con caché | Salida tok | s/1000 sin caché | **s/1000 con caché** | s/1000, identidad «insuficiente» |
|---|---|---|---:|---:|---:|---:|---:|---:|
| ~300 (1 123 car.) | antes | 4/4/5/1 | 10 997 | 10 212 | 2 520 | 743 | **718** | 709 |
| | después | 4/4/4/1 | 9 495 | 4 480 | 561 | 390 | **230** | 229 |
| ~2000 (14 012 car.) | antes | 8/8/20/9 | 61 885 | 57 023 | 19 432 | 401 | **389** | 376 |
| | después | 8/8/11/2 | 41 030 | 28 550 | 3 126 | 144 | **112** | 130 |
| ~8000 (14 016 car.) | antes | 2/2/19/7 | 55 789 | 51 448 | 20 087 | 394 | **383** | 360 |
| | después | 2/2/10/3 | 36 992 | 33 344 | 3 682 | 140 | **131** | 146 |

Por etapa con ~2000 (s por 14 012 car., con caché): E 821→329; R 987→564; identidad 1 434→142; soporte 2 203→534. **Factor ≈3,5** (389→112 s por 1000 caracteres, extracción + verificación); sin caché de prompt, ≈2,8 (401→144). Recobrado de la carga simulada intacto: las dos versiones producen las mismas 46 afirmaciones y 42 aceptadas (300: 7/7; 8000: 54/53).

**Muestra de H1** (~55 000 caracteres en fragmentos de ~2000):

| Supuesto | Antes | Después |
|---|---:|---:|
| Densidad simulada (3,4 hechos/1000), caché de prompt activa | 21 400 s ≈ 5 h 57 min | **6 200 s ≈ 1 h 43 min** |
| Ídem, sin caché de prompt | 22 000 s ≈ 6 h 7 min | 7 900 s ≈ 2 h 12 min |
| Identidad siempre «insuficiente» (peor caso), con caché | 20 700 s | 7 150 s ≈ 1 h 59 min |
| 8 hechos/1000 (coste marginal ≈25 s por hecho antes y ≈9 s después), con caché | ≈27 800 s ≈ 7 h 43 min | ≈8 500 s ≈ 2 h 21 min |

La ventana mayor de H1 (~18 000 caracteres) estaría en ≈34 min (CA-07 ≤ 2 h por trabajo). **Con la densidad simulada y la caché de prompt cabe en las 2 h; con más hechos por 1000 caracteres o sin caché, no**: lo decide la medida real. Las dos propuestas de R4.4 bajarían ≈40 s/1000 más (≈4 000 s → ≈1 h 6 min en H1).

## R4.6 Pruebas y mutaciones (rc real)

- `PYTHONPATH=contracts python -m pytest engine -q -p no:cacheprovider` → **53 passed, 1 skipped, PYTEST_RC=0** (25 casos nuevos en `tests/test_ronda4.py`; cambiadas dos aserciones de cita de rondas anteriores porque ahora la cita es la oración completa con su punto, y `test_t03_e` acepta elementos de grupo además de pares).
- Con modelos reales (`-m modelos`, Stanza real, bajo el cerrojo) → **1 passed, 53 deselected, PYTEST_RC=0**.
- Mutaciones (arnés fuera del repositorio, copia aislada por mutante, árbol de trabajo commiteado antes): **20 de 20 en ROJO (rc=1)**. m37 y m39 sobrevivían en la primera tanda (las protegía otra comprobación a la vez); se añadieron los casos «sujeto_equivocado» y «subordinada_sin_marca» y quedaron en ROJO.

| Mutante | Garantía |
|---|---|
| m26 contexto antes de los ejemplos · m27 E/R alternadas · m45 contexto de E sin NER | prefijo estable sin perder contexto |
| m28 cita = tramo extraído · m29 predicado por defecto en otra lengua · m30 factualidad incompleta completada · m31 «solo nombres» sobre la oración · m44 extremo repetido sin desempate | anclaje, CA-01, polaridad/modalidad/atribución explícitas |
| m32 id duplicado: gana el último | veredicto individual por id |
| m33 sin negación · m34 complementos adicionales (atribución «según») · m35 sin comillas · m36 sin modo · m37 sin dirección · m38 sin preposición · m39 subordinadas | regla solo donde la sintaxis prueba la proposición |
| m40 caché sin bóveda · m41 caché de respuestas rotas | aislamiento por bóveda, reintentos reales |
| m42 grupo sin «misma» no pasa a pares · m43 subgrupos sin ancla común | identidad sin uniones sin veredicto |

Las mutaciones m16-m25 (ronda 3) y m7-m15 (ronda 2) no se han repetido; sus pruebas siguen en verde sobre el código nuevo.

## R4.7 Riesgos de calidad (para medir en H1)

1. **E sin repetir NER**: si Qwen deja de extraer entidades nuevas creyendo que «ya están», baja el recobrado de entidades; si las sigue repitiendo, no se pierde nada pero tampoco se ahorra (≈25 s/1000 menos de lo estimado).
2. **Predicado literal como `extraction_text`**: un 7B puede devolver un predicado ambiguo (verbo repetido en frases con los mismos extremos → se descarta como ambiguo) o seguir copiando la frase (se acepta igual). Los hechos que cruzan oraciones sin cadena de correferencia quedan bloqueados por `extremo_omitido_sin_estructura` (antes podía citarlos un tramo de dos oraciones elegido por el modelo).
3. **Evidencia = oración completa**: más larga que antes (más contexto para el verificador, mejor para la precisión; menos precisa como cita en oraciones muy largas).
4. **Identidad por grupos**: un «misma» erróneo une todo el grupo; antes había un juicio por par. Mitigado: hasta 6 citas por elemento y, si no es «misma», pares.
5. **Caché de prompt de Ollama**: el ahorro de prellenado supone que el proveedor de B no altera el prefijo (sin marcas de tiempo ni sistema variable), concurrencia 1 y el modelo cargado entre llamadas. Sin ella, 144 s/1000 en lugar de 112.
6. **Regla sintáctica**: depende del análisis de Stanza; su alcance es tan estrecho (≈4 % de las afirmaciones) que su efecto en precisión y coste es pequeño. Se puede desactivar (`verificacion_por_regla=False`).
7. Ninguna cifra es una medida: la densidad de hechos, la longitud real de la salida de Qwen y la caché se miden en la comprobación conjunta.

## R4.8 Propuestas (no aplicadas)

- Contrato (MINOR): `Usage.prompt_cached_tokens` (o equivalente) para que el proveedor de B informe del prefijo reutilizado (`prompt_eval_count` de Ollama) y se pueda medir el efecto del punto 1.
- Organización: las dos propuestas de R4.4 (fundir E y R; entidades NER por concordancia) requieren autorización del propietario y medida en H1.
- Para la validación real: registrar por llamada tokens de entrada evaluados y de salida (B ya lo hace en `Usage`); con eso el contador da el desglose real por etapa.

## Ronda 4 bis: ubicación visual de fragmentos OCR

**Defecto (detectado por el organizador sobre los SourceChunk OCR del Equipo B):** en un lote de fragmento OCR, `Evidence.region_id`/`bbox` y `Mention.region_id` salían a `null` aunque el `offset_map` enlaza cada tramo del texto con su región (línea) y `visual_regions` da su página y su caja.

**Corrección** (`s9k_engine/anchoring.py`: `regiones_de`, `caja_que_engloba`, `ubicacion_visual`; usada en `engine.py` al construir evidencias y menciones):

- Regiones de una cita: las regiones OCR de los tramos del `offset_map` que solapan la cita, en orden de texto. Los separadores sin región y el texto nativo no aportan ninguna; una región de descripción por visión no es texto de la fuente y no se usa.
- `region_id`: la línea donde empieza la cita (el contrato admite una sola región por evidencia o mención).
- `bbox`: la caja que engloba todas las líneas de la cita **en la página donde empieza**. Una caja que cruzara páginas no localizaría nada. Es `None` si esas regiones no tienen caja.
- Sin regiones OCR, ambos campos quedan en `None`: no se inventa ubicación.
- El anclaje sigue siendo el de texto (`char_start`/`char_end`, `anchor_verified`); la región es información añadida.
- Sin cambios de contrato ni dependencias.

**Pruebas** (`tests/test_regiones_ocr.py`, 2 casos, sin modelos): fragmento OCR de tres líneas, con separadores sin región y la tercera línea en otra página. Se comprueba:
- una cita que cruza dos líneas de la misma página recibe la caja que engloba ambas;
- una cita que cruza de página recibe la región y la caja de la página de inicio;
- cada mención recibe su línea;
- un fragmento de texto nativo, o un separador, no recibe ubicación;
- el lote pasa `validar_lote`.

**Mutaciones** (arnés fuera del repositorio, copia aislada por mutante): 8/8 en rojo (rc=1). Cubren:
- evidencia sin región o sin caja;
- mención sin región;
- caja solo de la primera línea;
- caja entre páginas;
- región = última línea;
- solape calculado solo por el inicio;
- región tomada sin el `offset_map`.

## Ronda 5: fases separadas, salida generada y defectos de la comprobación real

Base: `5bfbcab` (rama integrada por el organizador). Cifras reales: informe de B (`integration/INFORME_B02_4.md` §R5.1-R5.4 en `equipo-b/integracion` `3e433f9`). No se ha llamado a Ollama. No se ha consultado material de evaluación reservado. No he tenido acceso a los JSON crudos de las respuestas de la parte C, que están en el almacén de B: la calibración por tarea se hace con los agregados publicados (sección R5.4).

### R5.1 Fase lingüística y fase generativa en procesos separados

Petición de B aprobada por el organizador: Stanza con correferencia (~4,9 GB) y Qwen no caben a la vez.

- **(a) `MotorIntegrado.analizar(chunks) -> dict`.** Analiza con Stanza y devuelve un documento JSON serializable. Usa las mismas ventanas que `process` (`MotorIntegrado.ventanas`: mismo orden y mismo `agrupar_ventanas`) y exige una sola bóveda (`AISLAMIENTO_BOVEDA`). El documento registra:
  - versión del esquema;
  - motor: nombre, versión, `version_conversion`, SHA-256 de su código y `commit` (variable `S9K_MOTOR_COMMIT`, opcional);
  - Stanza: versión, manifiesto de modelos y SHA-256 del manifiesto;
  - configuración lingüística: correferencia y ventana;
  - ventanas;
  - por fragmento, su identidad completa (bóveda, documento, revisión, hash, fragmentación, posiciones, idioma y SHA-256 del texto) y su `ResultadoStanza` completo (menciones, cadenas, ceros, frases, palabras con rasgos y lemas, degradaciones).
- **(b) `process(chunks, ctx, analisis_precalculado=...)`.** Acepta un dict, un JSON o un `AnalisisPrecalculado`. No carga Stanza ni llama al analizador (funciona también con `analizador=None`). Se valida el documento entero antes de usarlo. Un fragmento queda **pendiente** y reintentable, con la incidencia `stanza_no_disponible` y su motivo, nunca procesado, si:
  - no tiene análisis (`analisis_ausente`);
  - su identidad no coincide (`analisis_de_otro_fragmento`);
  - el análisis es de otra bóveda;
  - la configuración lingüística o la versión de conversión difieren;
  - el documento no cumple el esquema.
- **(c) Esquema versionado.** Está en `s9k_engine/esquemas/analisis_linguistico-1.0.0.schema.json` (JSON Schema 2020-12). La carga (`analisis.cargar`) es estricta y no usa dependencias: rechaza claves desconocidas o ausentes, tipos erróneos, otra versión del esquema y un manifiesto de modelos alterado.

Uso desde B:

```python
datos = motor_con_stanza.analizar(chunks)            # proceso 1, sin Qwen cargado
...                                                  # guardar json.dumps(datos)
lote = motor_sin_stanza.process(chunks, ctx, analisis_precalculado=texto_json)   # proceso 2
```

Los dos procesos deben usar la misma `ConfiguracionMotor` lingüística (`correferencia` y `max_caracteres_ventana`); si no, todo queda pendiente.

### R5.2 Dónde se va el tiempo (calibrado con la parte C real)

Parte C: unos 4200 caracteres y 1486 s. Descomposición por tarea con estos datos:

- velocidades medidas por B: prellenado en frío de 29,6 tok/s y generación de 5,5 tok/s;
- prefijo reutilizado medido: unos 550 tokens en E y unos 830 en R, lo que da unos 3,1 caracteres por token;
- prellenado total medido: 656 s; generación total: 1516 s.

La parte no reutilizada de cada E/R son el contexto y el texto. El prellenado restante se reparte entre las 14 verificaciones de A y C: unos 29 s por llamada.

| Tarea | s/1000 total | prellenado | generación | tokens de salida /1000 caracteres |
|---|---:|---:|---:|---:|
| E | 85,0 | 18,9 | 66,1 | ~364 |
| R | 159,5 | 22,1 | 137,4 | ~756 |
| Identidad | 69,5 | 34,4 | 35,1 | ~193 |
| Soporte | 39,8 | 34,4 | 5,3 | ~29 |
| **Total** | **353,8** | 109,8 | 243,9 (69 %) | ~1342 |

Lectura:

- R genera unos 750 tokens por cada 1000 caracteres: a ~45 tokens por hecho, unos 17 hechos por 1000 caracteres. Yo había supuesto 3,4.
- Los defectos de la sección R5.3 muestran que una parte son hechos condenados de antemano: partículas, nombres comunes, fragmentos de nombre.
- La identidad cuesta sobre todo prellenado: cada candidata lleva sus citas.

### R5.3 Cambios aplicados para bajar la salida y las llamadas

1. **Identidad: candidatas solo semánticas incompatibles fuera** (`semantica_incompatible`). No se verifican ni se proponen si:
   - los tipos conocidos son incompatibles (persona / lugar);
   - o son dos nombres completos (dos o más palabras en mayúscula) sin ninguna palabra en mayúscula común, ni en el nombre ni en los alias.

   Las candidatas por nombre o alias exacto se verifican siempre, aunque el tipo difiera, porque el tipo puede estar mal. Cada descarte cuenta en `candidata_semantica_incompatible`.
   **Riesgo de recobrado:** un seudónimo sin ninguna palabra común con el nombre publicado ya no se descubre por similitud. Se descubre si el texto documenta el alias (pasada E).
2. **Menos entidades basura**, y con ellas menos grupos de identidad, menos candidatas y menos elementos de soporte (R5.4). Es determinista, en el código.
3. **Instrucciones `e5-r5`:**
   - E: no extraer partículas, partes de un nombre, pronombres, posesivos ni sustantivos comunes sueltos;
   - R: `s` y `o` son entidades con nombre completo (o, en una regla, la clase a la que se aplica); nada de hechos entre partículas, partes de un nombre, cargos o sustantivos sueltos; el cargo es `p`/`v` de la entidad.

   Objetivo: que Qwen no genere los hechos y entidades que el código descarta después. **El efecto en tokens solo se puede medir con Qwen.** El prefijo crece unos 330 caracteres (≈105 tokens), que la caché reutiliza a partir de la segunda llamada de cada pasada.
4. **Verificación:** cada id pedido es propiedad obligatoria del esquema de salida (`required`, `additionalProperties: false`); ver el defecto 1.

**Descartado con motivo:**

- **Agrupar más fragmentos por llamada.** La caché de prefijo ya funciona (medido por B). Lo que se prellena en cada llamada es el contexto y el texto, que crecen con el texto, no con el número de llamadas, y la generación no cambia. El ahorro sería menor del 2 %, con riesgo de recobrado en contextos más largos.
- **Omitir `f` cuando es «+ hecho narrador».** Ahorraría ~7 de ~45 tokens por hecho, ≈ −20 s/1000. Choca con IMPLEMENTACION_MOTOR_INTEGRADO («la modalidad/polaridad por defecto de `Claim` no puede utilizarse para completar datos que el modelo omitió»). **Necesita decisión del propietario.** Ahora hay contraste sintáctico de negación y de discurso referido (R5.4, defectos 8 y 9) que la haría más segura.

### R5.4 Defectos de la comprobación real (todos con prueba en `tests/test_ronda5.py` salvo donde se indica)

| # | Defecto (B) | Corrección | Prueba / mutación |
|---|---|---|---|
| 1 | Parte A `completo_sin_hechos` con `verificacion_respuesta_incompleta` | Esquema de salida con cada id obligatorio y sin otros (Ollama lo hace cumplir). Un id ausente se pide una vez más, solo él. Si sigue ausente, es trabajo no ejecutado: el fragmento queda pendiente y reintentable, no un «completo sin hechos» silencioso. | `test_motor::test_t02_f`, `test_ronda4::test_verificacion_compacta…` / m62, m63, m64 |
| 2 | «von», «de» como entidades; «von —significa→ de»; «Blume» sustentada | Regla `palabra_funcional`: tramo sin palabra de contenido (ADP, DET, CCONJ, SCONJ, PART, AUX, PRON, PUNCT). Regla `nombre_parcial_anidado` ampliada a todo origen: un tramo dentro de otra mención cuyo resto es nombre propio o partículas. Un extremo escrito como parte del nombre («Blume») se resuelve a la entidad entera. Excepción: un nombre en aposición a un título («Aimar» en «Conde Aimar») sigue siendo nombre. | `test_particulas…` / m65, m67, m68 |
| 3 | «nuestros» como entidad sustentada | Cubierto por `palabra_funcional` (PRON/DET) | `test_pronombres…` / m65 |
| 4 | Evento con la frase entera como `preferred_label` | Etiqueta «tipo (participantes literales)», p. ej. «muerte (Ricardo)»; `predicate_original` de las participaciones = el tramo literal | `test_evento…` / m74 |
| 5 | «rey», «ricohombre», «caballero», «raud» como entidades | Regla `nombre_comun`: una sola palabra de contenido, en minúscula, que no es nombre propio ni NER. Exentos los extremos de una `regla` («Si un viajero…»). **«Carisma» con mayúscula no se corrige:** si Stanza la etiqueta como nombre propio, no hay criterio sintáctico. | `test_pronombres…`, `test_t03_i` / m66, m69 |
| 6 | «don Gomez de Luna» / «Gomez de Luna» duplicados | Los nombres también se comparan sin las palabras iniciales en minúscula (tratamientos). Solo **propone** el par al verificador de identidad (grupo del mismo nombre); con «distinta», no une. | `test_tratamiento…` ×2 / m73 |
| 7 | «honor —conferian→ rey» sustentada | Sus extremos son nombres comunes (defecto 5): no hay entidad, así que no hay hecho | `test_pronombres…` |
| 8 | «no irradie» con polaridad afirmativa | `factualidad_sintactica.negacion`: una palabra `Polarity=Neg`/`PronType=Neg` dentro del predicado literal, o `advmod` de su núcleo (o del núcleo del que es cópula o auxiliar), hace negativo el hecho aunque el modelo diga «+». La negación de otra oración no cuenta. | `test_negacion…` ×2 / m70, m71 |
| 9 | «Se dice que los elfos… son bellos» no captado | `factualidad_sintactica.discurso_referido`: si el núcleo del predicado (subiendo por coordinaciones) es `ccomp`/`csubj` de un verbo y el modelo dice «narrador», el hecho queda candidato (`atribucion_referida_no_narrador`) y no se verifica ni se publica. Si el modelo lo atribuye a fuente o personaje, decide el verificador. | `test_discurso_referido…`, `test_ronda4` subordinadas / m72 |

Nada de esto usa listas de palabras ni vocabulario de una obra: solo categorías UD de Stanza y mayúsculas. Los ejemplos de las instrucciones son inventados («Lía van Dorn»), no los de los documentos de B.

### R5.5 Salida estimada antes y después, por tarea

Base: la tabla de R5.2. Los efectos de las instrucciones y de los filtros dependen de cuánta basura genera Qwen en cada documento, así que **son rangos estimados, no medidas**.

| Tarea | Antes (real C), s/1000 | Salida antes, tok/1000 | Después (estimado), s/1000 | Supuesto |
|---|---:|---:|---:|---|
| E | 85,0 | ~364 | 72-78 | −10 a −20 % de salida (sin partículas, pronombres ni nombres comunes) |
| R | 159,5 | ~756 | 125-145 | −10 a −25 % de salida (sin hechos entre no entidades) |
| Identidad | 69,5 | ~193 | 28-42 | −40 a −60 % de elementos (semánticas incompatibles y entidades basura) |
| Soporte | 39,8 | ~29 | 28-32 | −20 a −30 % de elementos (entidades basura) |
| **Total** | **353,8** | ~1342 | **≈ 253-297** | |

Proyección para la muestra de H1 (55 000 caracteres): **≈ 3,9-4,5 h** (antes, 5,4 h). **No cabe en 2 h.**

Para 2 h hacen falta unos 131 s/1000. Solo la generación real de C ya suma 244 s/1000 a 5,5 tok/s. Ninguna reducción de salida dentro de las reglas aprobadas llega a 131. Palancas que exigen decisión del propietario:

| Palanca | Estimación | Por qué necesita decisión |
|---|---|---|
| (P1) Fundir E en R: R ya da los extremos y recibe las entidades NER como contexto; los tipos y alias irían en R | −60 a −70 s/1000 | Reabre la decisión de dos pasadas (§4.4) |
| (P2) Omitir `f` cuando es el caso normal, con el contraste sintáctico de R5.4 | ≈ −20 s/1000 | Regla de IMPLEMENTACION_MOTOR_INTEGRADO |
| (P3) Claves de clase cortas («afirmacion» → una letra) | ≈ −5 a −8 % de la salida de E y R | Posible pérdida de comprensión del modelo; hay que medirla |
| (P4) Ajustar el alcance o el plazo de H1 | — | Decisión del propietario |

Con P1-P3, unas 2,6-3 h. **Pido a B los JSON crudos de las respuestas de la parte C** para sustituir estos rangos por recuentos reales: tokens por hecho, proporción de hechos descartados por motivo, elementos de identidad por tipo de candidata.

`coste.py` queda calibrado con las cifras reales: 29,6 / 5,5 tok/s y 3,1 caracteres por token.

### R5.6 Pruebas y mutaciones

- **Suite sin modelos:** `PYTHONPATH=contracts python -m pytest engine -q -p no:cacheprovider` → **76 passed, 1 skipped, PYTEST_RC=0**.
- **Pruebas nuevas:** `tests/test_fases.py` (10 casos) y `tests/test_ronda5.py` (10 casos).
- **Pruebas ajustadas por los cambios de comportamiento, con motivo:**
  - `test_motor::test_t02_f`, `test_ronda4::test_verificacion_compacta…`: reintento y pendiente;
  - `test_ronda4::test_regla_sintactica_no_decide…`: subordinadas bloqueadas y caso nuevo `coordinada_no_raiz`;
  - `test_correferencia::test_t03_d`: los nombres comparten «Marta» para que la candidata semántica se siga verificando;
  - `test_ronda3::test_6`: la candidata de tipo incompatible ya no se propone.
- **`-m modelos`:** ampliada con el viaje de ida y vuelta del análisis real y la fase 2 sin Stanza. **No ejecutada en esta ronda:** el organizador informó de que Stanza y Qwen a la vez saturaron el hipervisor, y desde aquí no puedo comprobar si Qwen está cargado. Hay que lanzarla bajo el coordinador de recursos de B o con Qwen descargado.
- **Mutaciones (arnés fuera del repositorio, copia aislada por mutante):** m55-m76 de esta ronda, **22/22 en rojo**.
  - Al repetir las anteriores sobrevivían m32 (id duplicado) y m39 (regla en subordinadas): los cambios de esta ronda las enmascaraban.
  - Se reforzó la prueba de la verificación compacta y se añadió el caso `coordinada_no_raiz`; las dos quedan en rojo.
  - m26-m45 y m47-m54: todas en rojo.

## Ronda 6 — por qué no se aceptó ninguna afirmación (diagnóstico y correcciones)

Método: reprocesado *offline* de la comprobación real del 20-12 con las respuestas
grabadas de Qwen (pasadas E/R y verificaciones), el análisis de Stanza real hecho en
VM110 y los resultados de búsqueda grabados por B. Con el motor de la comprobación
(`5bfbcab`) el reprocesado reproduce **exactamente** los lotes reales (entidades,
afirmaciones, descartes, menciones, operaciones de identidad y número de elementos de
cada verificación), lo que valida el reproductor. Ningún modelo generativo llamado.

### Causas reales (con la respuesta de Qwen que las mostró)

| # | Causa | Ejemplo real | Categoría §7 | Corrección |
|---|---|---|---|---|
| 1 | El verificador renumeró los ids (`c1…` en vez de `e0…`); con el esquema antiguo (`additionalProperties`) no había claves obligatorias | 24 entidades de un fragmento OCR sin veredicto; en otra llamada los veredictos `c8…c13` se asignaron a elementos que Qwen había numerado de otra forma | perdidas en la consolidación / riesgo de aceptación incorrecta | ronda 5: esquema con claves obligatorias (B lo pasa a `format`); ronda 6: una respuesta con ids no pedidos no asigna **ningún** veredicto (`verificacion_ids_ajenos`) |
| 2 | Tramo con otra mayúscula | «ejerció como» / «Ejerció como»; «murió» / «Murió» | rechazada incorrectamente (anclaje) | anclaje sin distinguir mayúsculas, con desplazamientos del documento |
| 3 | Disparador no literal | nacimiento y muerte expresados en el paréntesis biográfico; «nacido» frente a «nació» | rechazada incorrectamente (anclaje) | acontecimientos anclados por argumentos: participante + lugar/tiempo literales en una única frase de Stanza (`por_argumentos`); sin tramo, factualidad no neutra = pendiente |
| 4 | Cópula descartada aunque el valor es literal | «X fue un caballero templario y caudillo mercenario…» | rechazada incorrectamente | cópula de «ser» + valor literal = predicado «ser»; con objeto-entidad sigue descartada; si el mismo valor ya tiene atributo con nombre, no se duplica |
| 5 | Alias en lista: solo el primero | «conocido como» con `o: [A, B]` | perdida en la resolución | todos los nombres de la lista |
| 6 | Tiempo no literal bloqueaba el acontecimiento | batalla con `t: "exacta"` | rechazada incorrectamente | el tiempo no literal se descarta; el hecho sin tiempo se verifica |
| 7 | Dos acontecimientos en la misma frase con el mismo id | muerte y batalla en «Murió … en la batalla …» | lote inválido | id con el tramo del disparador (o el tipo si se ancla por argumentos) |
| 8 | El verificador aceptó dirección invertida | «honor — conferian — los ricoshombres» (sustenta) | extraída incorrectamente, aceptada por el verificador | `direccion_contraria_a_sintaxis`: el `nsubj` del verbo está en el objeto |
| 9 | El verificador aceptó un objeto que no es argumento | «don Pedro — accedió — el do Monforte» (sustenta), de «accedió don Pedro, fiado en el amor que le manifestaba el de Monforte» | extraída incorrectamente | `objeto_sujeto_de_otra_oracion` |
| 10 | Negación del modelo sin marca | «Murió Ricardo…» con `-` | extraída incorrectamente | `negacion_sin_marca_sintactica`: ni negativa publicada ni convertida en afirmativa: pendiente |
| 11 | La negación de otra parte del tramo invertía el hecho | «pero no así en Aragón, donde las caballerías… constituyen nobleza» pasaba a negativa | (introducido en ronda 5, visible al corregir 4) | la negación debe depender del núcleo común de sujeto y objeto |

No se ha tocado ningún umbral ni el criterio de publicación (`sustentado` + verificación).
Las causas 8–11 añaden controles: rechazan lo que el verificador habría aceptado mal.

Pérdidas que no corrige el código (son de la extracción y requieren cambiar instrucciones,
no validables por reprocesado): sujeto/objeto invertidos por el modelo («los nuestros —
eligieron → General», en lugar de «X fue elegido General»); extremos con sintaxis de
participante (`"s": "Ricardo de Flor|padre"`, `"Roger de Flor|madre"`: no se puede saber
si es «X, que es padre» o «la madre de X», así que se descarta); «regla» sin condición;
reglas de juego atribuidas a «este personaje» (correcto no aceptarlas).

Pendiente de medir con el verificador real: los elementos que ahora llegan a la
verificación con una proposición nueva no tienen veredicto grabado; el reproductor les da
el veredicto conservador (`parcial`) y por eso siguen sin aceptarse *offline*.

Añadido: **12.** el modelo normaliza los espacios del OCR («engañáronle siempre , negándole»,
«Muret acompañado de   ochocientos») → rechazada incorrectamente (anclaje). Un único paso
de anclaje tolerante: mismas palabras y signos en el mismo orden, sin distinguir
mayúsculas ni cantidad de espacios (absorbe la causa 2). Una palabra o un signo distinto no
se ancla (las 4 paráfrasis reales —«tenéis»/«teneis», «cuesta»/«cuestan», «cautiva»/«puede
cautivar»— siguen rechazadas).

### Embudo por extracción de la pasada R (reprocesado con respuestas grabadas)

| Categoría §7 | A antes | A después | C antes | C después |
|---|---|---|---|---|
| extraídas incorrectamente | 10 | 10 | 15 | 18 |
| rechazadas incorrectamente | 6 | 0 | 8 | 0 |
| perdidas en la resolución de identidades | 2 | 1 (alias ahora completo) | 12 | 25 |
| rechazadas por evidencias insuficientes (verificador) | 0 | 0 | 3 | 0 |
| perdidas en la consolidación | 0 | 0 | 6 | 0 |
| llegan a la verificación sin veredicto grabado | 0 | 7 | 0 | 1 |
| correctamente sustentadas y aceptadas | 0 | 0 | 0 | 0 |
| **total** | 18 | 18 | 44 | 44 |

C «perdidas en la consolidación» antes: 5 afirmaciones `sustentado` no publicables porque sus
extremos no tenían veredicto (ids renumerados); 2 de ellas eran erróneas (causas 8 y 9) y 3
eran reglas genéricas de «este personaje». Las 6 anclas recuperadas de C caen después en
identidad («nuestro padre», «los naturales», «este personaje»): sin correferencia que las una,
no se inventa la identidad.

## Ronda 6b — defectos de la verificación real y variante de llamada única

Verificación real (Qwen solo como verificador, ejecutada por el organizador) sobre el
reprocesado: real-A tuvo por primera vez afirmaciones aceptadas, y mostró tres defectos más.

| Defecto real | Causa | Corrección |
|---|---|---|
| «Carlos de Anjou — participa como atacante» aceptada (el texto: «la batalla que Carlos de Anjou tuvo con Coradino») | el verificador no juzga los roles | un rol solo se publica si es una palabra de la cita; si no, «participante» (`rol_no_literal_generico`) |
| «Alemán» y «Brindiz → Reino de Sicilia» confirmados como «misma» con candidatas solo semánticas | el verificador de identidad acepta nombres incompatibles | con candidata solo semántica, «misma» exige además nombres compatibles por regla: variante gráfica, o las palabras de un nombre contenidas en las del otro (`identidad_semantica_sin_nombre_comun`) |
| «caballerías… — ser → nobleza» (el texto: «constituyen nobleza», y solo en Aragón) | el «es» del modelo parafraseaba otro verbo | «ser» solo si Stanza analiza el valor como predicado nominal con cópula |

El «sujeto sin entidad» de «padres → nobles» no era una referencia rota: es la entidad
publicada en el lote anterior, vinculada con una operación de identidad verificada
(`referenced_entity_ids`). Con el control nuevo de identidad, «Alemán» queda como entidad
propia y la participación de «Ricardo de Flor» en la muerte ya no apunta a Roger de Flor;
sigue en candidato (extremo fuera de la frase y negación del modelo sin marca).

Variante de comparación `ConfiguracionMotor.modalidad_extraccion = "ER"`: una sola llamada
devuelve entidades, alias y hechos; las entidades de Stanza llevan id en el contexto
(«m1=Roger de Flor») y los extremos pueden escribirse «@m1». Polaridad, modalidad y
atribución siguen siendo obligatorias (`f`): su omisión ahorraría ~5 tokens por hecho y no se
puede deducir por regla sin riesgo. Las instrucciones (`e6-r6-er6`) añaden: el sujeto es la
entidad de la que trata el hecho, nunca «nombre|rol» en `s`/`o`, rol solo si consta y un único
lugar. La comparación real la hace `medicion/comparar_variantes.py`; después se elige una
modalidad y se retira la otra.

## Ronda 6c — defectos de la comparación corta E+R / ER

Causas comprobadas reproduciendo sin Qwen las respuestas grabadas de la comparación (el motor
de la grabación reproduce los cinco lotes grabados de forma exacta):

| Síntoma | Causa | Corrección |
|---|---|---|
| ER «fallido» en un documento | Un elemento con `alias` como lista de objetos dentro de una entidad: LangExtract rechaza la respuesta entera (`json_invalido`) | Se quita solo ese elemento (`extraccion_malformada`) |
| `ID_DUPLICADO` (excepción, ejecutor abortado) | Dos acontecimientos con el mismo disparador en la misma frase tienen el mismo id | Se fusionan sus participantes; con otro tipo o factualidad, pendiente. Participante repetido: una afirmación |
| Ejecutor abortado | Sin captura por documento | Se registra `error.txt` y las llamadas grabadas y se sigue |
| «Alemán» entidad y alias | Venía como alias, y los alias estaban exentos de la comprobación de cópula | El predicado de una cópula nunca es entidad ni alias |
| «madre Italiana» entidad | La regla de sustantivo común era solo de una palabra | Sintagma sin nombre propio en minúscula: no es entidad |
| «Blume» entidad | Nombre suelto (uso metalingüístico, MISC) parte del nombre de una persona | No es otra entidad si el NER no lo da como persona |

«de» no era una entidad: era el valor de «Blume — significa → de» (rechazada).

## Ronda 6d/6e — modalidad elegida (ER) y defectos del paso 1

- **ER es la única modalidad** (decisión del organizador, orden §5): una llamada por fragmento
  con entidades, alias y hechos. Instrucciones `er8`, con un ejemplo de alias. E+R se retiró del
  motor; la comparación queda en el historial (`e247856e`).
- **Valor que describe al pariente** (`valor_modifica_al_predicado`, candidato): el valor es un
  adjetivo de la palabra del predicado («madre Italiana», `p` «madre») o, invertido, el valor es el
  sustantivo y su adjetivo está en el tramo del hecho («padres nobles», `p` «nobleza», `v`
  «padres»). No se aplica si el sustantivo es el propio sujeto en aposición o el predicado de una
  cópula («X, capitán mercenario»).
- **«llamado X»**: el verbo de denominación no forma parte del alias.
- **Cargo coordinado con un nombre común sin determinante** («General y suprema cabeza»): no es
  entidad (`cargo_coordinado_con_nombre_comun`).
- **Fallo de la Crónica en el paso 1**: no fue un elemento malformado, sino el presupuesto del
  ejecutor agotado antes de la llamada del segundo fragmento y de la verificación del primero. Ese
  fragmento se registró como fallido y el otro quedó pendiente sin publicar nada, como está
  previsto. La incidencia lleva ahora el detalle del fallo de la pasada.

## Ronda 6g — dónde se perdían los hechos de una biografía real (ER, un fragmento)

La respuesta grabada (1221 tokens, `stop`) traía 18 afirmaciones (3 repetidas), 1 acontecimiento
fechado, 1 alias y 7 entidades. Las entidades eran el 11 % de la salida; las repeticiones, el 12 %.
La salida no se gastaba en entidades: los hechos se perdían en el motor.

- **Cadena con nombre corto** («Roger de Flor … Roger … Roger»): se descartaba entera por unir dos
  nombres distintos sin alias y, con ella, nueve hechos con el sujeto omitido. Ahora el nombre corto
  se aparta (sigue sin publicarse, `posible_duplicado`) y la cadena sirve para el nombre completo.
  No se aparta si la cadena contiene un título con nombre propio en aposición («el emperador
  Federico II», «el rey Federico II de Sicilia»): es otra identidad posible y la cadena se descarta
  entera, como antes. Tampoco se aparta si quedan dos personas distintas.
- **Alias con el sujeto omitido** y dos menciones del mismo nombre en la cadena: se ata al
  antecedente más cercano.
- **Dos valores distintos del mismo atributo** («caballero templario», «caudillo mercenario
  italiano») se fundían en uno porque la clave lógica del contrato excluye `original_text`. El motor
  ya los separa; el contrato queda como propuesta.

### Instrucciones `er9` y etiqueta del acontecimiento (decisión del organizador)

- Cada hecho una sola vez; las entidades de la lista de contexto no se repiten (sin excepción).
- `p` siempre: el verbo o la expresión literal; con ser/estar/parecer, el nombre del atributo.
  Extremo de la lista: su id «@mN».
- Segundo ejemplo inventado: biografía con paréntesis (nacimiento y muerte con lugar y año) y un
  acontecimiento con año.
- La etiqueta del acontecimiento es el disparador literal si tiene de 2 a 6 palabras; si es una
  sola palabra («murió»), «tipo (participantes)» como antes.
- Sin medir con Qwen: el efecto en tokens y en hechos extraídos queda pendiente de una corrida real.

### Verificación con el antecedente como contexto (verificación real acotada: 4 «parcial» por correferencia)

- Causa: con el análisis precalculado (fase 2), la «frase» del antecedente era solo el nombre
  («Roger de Flor»): el fragmento en curso no estaba en la caché del motor. Ahora se toma de su
  propio análisis.
- La frase del antecedente va en la petición como `contexto` (no como cita): solo dice de quién se
  habla; el veredicto sigue siendo sobre el hecho completo y sus citas. Se prefiere el antecedente
  anterior a la cita.
- La misma proposición con las mismas citas se verifica una sola vez.
- Un valor que es un nombre de entidad, o un sustantivo con ese nombre en aposición («rey X de Y
  (hijo de Z)»), pasa a ser el objeto (la entidad), si hay exactamente una.

## Ronda 6e/6f — nombre corto de otra persona (`posible_duplicado`)

- Un nombre de una palabra que el NER (o LangExtract) da como persona y que es una palabra del
  nombre completo de otra persona del mismo fragmento («Ricardo» junto a «Ricardo de Flor») no se
  fusiona por regla: tiene su entidad, que no se publica (`posible_duplicado`). Si un alias documentado
  lo une al nombre completo, sí se publica. «Otra Irene» sigue siendo otra persona.

## Ronda 6h/6i — verificación real acotada y cierre de la ronda

Banco `verificar_acotado.py` (fuera del repositorio): generación grabada, análisis guardado (sin
Stanza), veredictos grabados y Qwen real solo para lo que no tiene veredicto. Dos ejecuciones del
organizador: 42,7 s y 35,7 + 3,7 + 5,2 s de inferencia.

Biografía real, fragmento 0, misma respuesta de Qwen (1221 tokens):

| | Motor de la corrida | Al cierre |
|---|---|---|
| Aceptadas | 1 | 7 |
| Perdidas en identidad (cadena descartada) | 10 + participante | 1 («hijo de…»: la frase dice «Roger») |
| Perdidas en consolidación (valores fundidos) | 1 | 0 |
| Rechazadas por falta del antecedente | — | 0 (antes 4 «parcial») |

- La entidad con sus alias («también llamada…») sale sustentada: el riesgo de los alias se descartó.
- **Atributo de una cópula como predicado** («Roger de Flor — Hermano sargento → Halcón», de «allí fue
  Hermano sargento al mando del navío Halcón»): candidata (`predicado_atributo_copulativo`). Con
  ser/estar el atributo es el valor (`p` cargo); el complemento («al mando de») sí es una relación.
- «expulsado de → orden» (`no_sustenta`): el hecho está en el texto («…le acusaron…, por lo que fue
  expulsado de la orden»), así que el rechazo es incorrecto en el fondo. Lo explican dos defectos de
  extracción: el valor «orden» es un sustantivo genérico (debía ser la entidad «Orden del Temple», a
  la que remite «la orden» por correferencia) y el enlace del sujeto es el «le» complemento de otro
  verbo, no el sujeto omitido de «fue expulsado». Queda como propuesta: resolver el objeto por la
  cadena de correferencia como ya se hace con el sujeto.
- Antecedente en otro fragmento de la misma ventana: se muestra y se verifica (decisión del organizador).
- Mutaciones: m141 (copia repetida sin veredicto propio) es equivalente: `deduplicar` conserva la
  copia mejor clasificada. m144 (contexto fuera de la memoria de verificación) tiene prueba: la
  misma frase en dos fragmentos con antecedentes distintos se verifica dos veces.
- Efecto colateral medido: un valor que es exactamente una entidad («servicio → Corona de Aragón»,
  «nacimiento → Brindiz») pasa a objeto entidad; la verificación real los mantiene sustentados.

### Parte B de la comprobación real: preparada, sin lanzar

Ocho fragmentos de calibración en castellano (`conjunto-parte-b/seleccion.json`): homónimos
(cal-13#1, cal-14#0), negación (cal-09#2, cal-16#2), atribución (cal-12#1, cal-15#0), cronología
(cal-13#1) y entidad sin relaciones (cal-09#0, cal-17#2). Análisis de Stanza ya hecho (fase 1).
Estimación con la longitud exacta de los prompts `er9` y las tasas medidas (prefill 29 tok/s sin
caché, generación 5,6 tok/s, salida 0,65–1,0 tokens por carácter): 18 690 tokens de entrada, de
7 500 a 11 600 de salida, de 48 a 60 min de inferencia (unos 6 min menos si el prefijo se reutiliza
en caché) y unos 55 s de carga. Hace falta `--max-salida 3072`: con 2048 se cortarían los fragmentos
de ~1950 caracteres.

## Ronda 6j — objeto por correferencia, sujeto omitido del propio verbo y tiempos por etapa

- **Objeto por correferencia** (`objeto_por_correferencia`): si el modelo da como valor el núcleo de una
  descripción de una cadena de Stanza («expulsado de» → «orden», de «la orden») y la cadena tiene un único
  nombre («Orden del Temple»), el objeto es esa entidad, con la frase del nombre como contexto de la
  verificación. Guardas: el valor debe ser el núcleo de la descripción y no el atributo de una cópula
  («fue la jefa» no es otra entidad); dos nombres distintos en la cadena → `objeto_correferencia_ambigua`
  (pendiente); cadena descartada en la identidad → vuelve al valor literal con
  `objeto_correferencia_no_resuelta` (pendiente, no se pierde).
- **Sujeto omitido**: de las vías de una misma cadena se prefiere la que no es complemento de otro verbo con
  sujeto propio. Un pronombre que depende de un verbo cuyo sujeto explícito no es de la cadena («los
  templarios **le** acusaron…») no sostiene por sí solo el sujeto de otro verbo: si es la única vía, el hecho
  queda `referente_por_complemento_de_otro_verbo` (pendiente). En Roger f0 el sujeto de «fue expulsado» sale
  ahora del sujeto omitido de «fue» (en la cadena de Roger), no del «le».
- Nota lingüística: el sujeto omitido de «fue expulsado» no es el sujeto de la oración principal («los
  templarios»): es el paciente de la pasiva, correferente con el «le». La regla genérica es la del sujeto
  omitido del propio verbo.
- **Tiempos**: el motor mide por etapa (extracción, anclaje con verificación de soporte, identidad con su
  verificación, verificación de soporte e identidad, total) en `MotorIntegrado.ultimos_tiempos` (no va en el
  lote). `comparar_variantes` añade a cada documento y a `resumen.json` el desglose: carga, prellenado y
  generación (de Ollama, extracción y verificación por separado), identidad, embeddings (0: ER no usa
  ningún proveedor de embeddings), verificación y total de pared. `--agrupar boveda` procesa todos los
  documentos de una bóveda en una sola llamada (identidades entre documentos).
- Pruebas: 5 nuevas en `tests/test_ronda6g.py`; mutaciones m148–m154, todas rojas.


## Tercera y cuarta revisión — respuestas de extracción incompletas (M6, V5)

Regla del organizador, tal como la aplica el motor:

| Respuesta de extracción | Qué hace el motor | Estado del fragmento | Incidencia |
|---|---|---|---|
| Íntegra | Normal | Procesado | — |
| Terminada (la lista o el bloque se cierran) con filas rotas | Publica las filas buenas, sin reintento | Procesado | `filas_perdidas` (aviso, con el número) |
| Cortada (`fin=length` o final sin cerrar) | Un reintento con el doble de `num_predict`, si hay margen de contexto y cabe en el plazo y en los tokens con la reserva de verificación de todo lo extraído | Procesado con lo recuperado (verificado igual que lo demás) | `respuesta_cortada` (**error**, reintentable; «INCOMPLETO… puede faltar conocimiento») |
| Sin ninguna fila recuperable | Un reintento real (la misma petición) | Fallido (reintentable) | `json_invalido` o `respuesta_truncada` |
| Íntegra y vacía | — | Procesado | lote `completo_sin_hechos` |

**Aviso para quien integra (V5):** un lote con `respuesta_cortada` puede tener `outcome = completo`, porque el
contrato solo admite `parcial` con fragmentos pendientes o fallidos, y el fragmento cortado está procesado (se publica
lo recuperado). Eso **no** significa que el fragmento se extrajera entero: la incidencia `respuesta_cortada`
(severidad `error`) es la señal. La medición (`comparar_variantes`) los cuenta en `cortados` /
`fragmentos_cortados`, no cuenta el documento como par completo y sale con `SALIDA_DOCUMENTOS_INCOMPLETOS` (9).

Grabaciones del ejecutor: las respuestas cortadas se conservan y se reproducen junto a su reintento (otra petición,
con más salida): relanzar con todo grabado no hace ninguna llamada y da el mismo resultado. La caché del motor no
guarda como buena ninguna respuesta cortada o sin filas.


## Quinta revisión — cifras y reserva de verificación medida

- **Cifras** (`claims._aparicion_dudosa`, `_previo_dudoso`): un valor numérico queda como texto si lo que rodea a
  ESA cifra en la cita la cambia, haya unidad o no. Delante: otra cifra o un número en palabras pegado («1 200»,
  «dos mil 300», «1.200»), o unido por o/u/y/a/hasta/- a un número («10 o 12», «de 10 a 12», «entre 10 y 12»).
  Detrás: otra cifra, «mil», «millones» y demás multiplicadores, una fracción («y medio», «1/2», «,5») o
  o/ó/u/y/a/al/hasta/- seguidos de número; un artículo entre la unión y el número se salta («entre los 10
  y los 12», «de los 10 a los 12», «del 10 al 12 %»). «De», «a» e «y» solos no bastan: «una flota de 12 naves», «a 12 leguas»,
  «en 1204 mandó 12 naves» y «300 infantes y 40 jinetes» se publican con su número. También quedan como texto la
  hora del día («a las 12 horas») y las aproximaciones sin comparador del contrato («casi», «prácticamente»,
  «como»). Un valor repetido en la cita vale si todas sus apariciones son claras y con la misma unidad.
- **Reserva**: 300 s por fragmento por defecto (motor y `comparar_variantes`), solo hasta la primera medida. El
  primer fragmento extraído se verifica nada más extraerlo, en una copia del estado; desde ahí manda lo medido:
  `max(150 s, 1,5 × la mayor verificación de un fragmento medida)` (en tokens, suelo de 2.000), y la reserva se
  cuenta solo para los fragmentos extraídos que faltan por verificar. Sexta revisión: una sonda fallida, sin
  peticiones (una portada) o servida de la caché no da medida; se mantienen los 300 s y se sondea el siguiente
  fragmento. El diagnóstico lleva cada intento (`sondas`) y su tiempo va aparte de la extracción
  (`sonda_verificacion_s`; en la medición, `sonda_verificacion_pared_s`). Sus veredictos quedan guardados y la consolidación final no los vuelve a pedir. Si
  su verificación no se pudo ejecutar, el fragmento queda pendiente en ese momento. El diagnóstico del motor
  lleva `sonda_verificacion` (lo medido y la reserva en uso).
- **Relanzar** (sexta revisión): los ids de cada petición de verificación van por posición en ella
  (`verification.id_en_peticion`), no por la numeración de la consolidación. La misma pregunta es la misma petición
  en la sonda, en la consolidación y al relanzar (caché del motor y grabaciones del ejecutor). Riesgo que queda: con
  la caché del motor en el mismo proceso, una sonda de un fragmento que en la primera pasada se verificó en la
  consolidación conjunta puede agrupar la identidad de otra forma y pedirla otra vez; las grabaciones del ejecutor
  (proceso nuevo) repiten la misma secuencia de sondas y no hacen ninguna llamada.

## Punto 2 y punto 3 de la orden del 24-12-2026

**Apoyos por fuente (punto 3).** `restriccion_propuesta` sale vacía (decisión del organizador). El nivel de cada apoyo lo pone su fuente y lo combina el escritor. La entidad lleva una evidencia por cada fragmento y región visual que la nombra, no solo la de su ancla: con una fuente secreta y otra general, el resultado no depende del orden. La verificación de la entidad sigue usando solo la cita del ancla. Los acontecimientos de documentos distintos no se unen, porque sería inferir su identidad: cada uno conserva su apoyo y su participación. Prueba: `test_restricciones_por_apoyo.py`.

**Punto 2: defectos anotados, con su caso contrario** (`test_punto2_motor.py`):

| Defecto | Arreglo | Caso contrario |
|---|---|---|
| R3.7.4: gentilicio con mayúscula en aposición («Ulrico Brand, Alemán,») | Una palabra PROPN en `appos`, separada por puntuación de otro nombre propio y sin NER de entidad, no ancla entidad (`aposicion_a_nombre_propio`). La mención se conserva | «la ciudad, Brindiz,» (núcleo común), «Conde Aimar» (sin puntuación) y una aposición con NER de lugar siguen siendo entidad |
| R3.7.5: nombre de pila suelto («Aldo», núcleo de «Aldo Ferro») | Si hay una mención válida que lo contiene, el extremo resuelve a ella. Antes el hecho perdía el extremo | «Príncipe» sin ninguna mención que lo contenga sigue sin entidad |
| Cronología con un solo extremo | «desde X» con inicio, o «hasta X» con fin, es un periodo y va a `vigencia`. Un «intervalo» de un solo extremo sin esa marca, o con la contraria, se queda como texto, sin fechas | «en 1302» exacta, «de 1302 a 1305», «desde 1302 hasta 1305» y «hacia 1302» no cambian. `open_end` sigue falso |

**Sin cambio, porque pendiente es mejor que inventado.**
- 6j (`objeto_correferencia_ambigua`): con dos nombres distintos en la cadena, elegir uno sería inferir. Las variantes que son parte de otro nombre ya se excluyen (`no_entidad`).
- R4.7.2 (`extremo_omitido_sin_estructura`): sin cadena de correferencia que una las oraciones, el extremo no está en el texto.
- Las dos cosas ya tienen prueba. Ahora también tienen mutación (P2_6j…, P2_R472…).
- Para resolverlas de verdad hace falta el modelo (correferencia o identidad), no una regla.

**Audiencias en la identidad** (24-12-2026; sustituye a `union_expone`, revisado NO apto con 8 hallazgos). Regla: para cualquier audiencia, las entidades que ve son las que saldrían con solo su evidencia; o más separadas, con una equivalencia que ve; o pendientes.
- *Átomos.* Cada grupo se parte en piezas de una sola audiencia: el nivel de la región citada y, en personaje, grupo o usuario, el documento (E1). Los enlaces de cadena o alias que cruzan audiencias pasan a aristas «misma» con las audiencias de sus citas (E3). Las entidades publicadas son un átomo más, con el nivel de la candidata (hallazgo 1). Un grupo de una sola audiencia no cambia (hallazgo 8).
- *Búsqueda (E2).* Cada pieza consulta con el alcance de su audiencia, nunca con el del lote. `AlcanceConsulta` no tiene destinatario: personaje y grupo consultan con `partida` y usuario con `general` (lo más cerrado común). El filtro de B cubre `equivalent_entity_ids`: `candidatas.py` filtra las equivalencias con la misma regla (`ve`, línea 133) y las limita a las ofrecidas (línea 165).
- *Preguntas (E4).* Si los grupos de un nombre son todos de un nivel, la pregunta y el texto son los de siempre. Si se mezclan, cada audiencia pregunta con los grupos que ve, y su anclaje y sus tandas son los suyos (hallazgo 3). La pregunta de la vista que lo ve todo es la de siempre. Las demás se cuentan aparte en `diagnostico["identidad_por_audiencia"]` (preguntas, llamadas, tokens). Sin presupuesto no hay veredicto, y queda pendiente.
- *Decisión.* Cada vista (cada audiencia y la que las ve todas) decide con `decidir` sobre lo que ve: es su propia ejecución. Un «distinta» solo cuenta para quien lo ve (hallazgo 6). `identity.combinar_vistas` une por capas, de la vista más amplia a la más restringida:
  - una clase se une entera si ninguna vista ve separado algo de lo unido;
  - hace falta además una audiencia mínima común, y una publicada solo recibe lo que ve quien la ve (hallazgos 4 y 7, E5);
  - si no, lo nuevo para esa vista se une a sus vecinos solo si no los puentea, y si no queda aparte, sin todo o nada (hallazgo 2).
- *Equivalencias.* Cada arista de una vista que acaba entre bloques distintos es una `equivalencia`. Su apoyo son las citas que la motivaron: las de la pregunta entera, no solo las de sus dos lados (hallazgo 5), y nunca el ancla de otra entidad.
- *Pendiente.* Cada pieza toma su pendiente de la ejecución de su propia audiencia: un motivo de otra no la delata.
- *Nombre, id y tipo.* Salen de las piezas de la audiencia mínima de la entidad, en orden de documento (hallazgo 7).
- *Ambigüedad.* Varias publicadas confirmadas y separadas para otra audiencia no dejan la mención ambigua: la pieza queda aparte con una equivalencia a cada una. Un bloqueo humano sigue dando ambigua.

Pruebas en `test_audiencias.py`:
- La propiedad: 8 escenarios generados, con varios órdenes, uno o dos lotes, ≥7 grupos del mismo nombre, partida + referencia + secreto + dos personajes y fragmentos sin clasificar. Cada audiencia, cada par de audiencias y la vista completa se comparan con su propia ejecución. Cuenta y muestra los casos «igual», «más separado» y «pendiente», y exige al menos un 60 % de «igual».
- Cinco escenarios dirigidos, porque las semillas no llegaban a «más separado» ni a «pendiente» (CI de 8da06921: 182 iguales, 0 y 0). Son tres en los que solo una audiencia une un nombre y un apodo (secreto sobre general, personaje sobre partida, cita restringida en medio), una publicada confirmada que otra audiencia ve separada (dos lotes) y uno sin presupuesto para la pregunta por audiencia. Cada uno debe llegar a su rama. En total se exige al menos un 60 % de «igual», 4 «más separado» y 1 «pendiente».
- La búsqueda simulada busca, como B, el nombre del perfil y sus alias.
- Un caso por hallazgo (más el caso contrario del 1: lo secreto sin puente se vincula a la publicada general).
- E2 y E4.
- La regresión de un solo nivel: el mismo lote entero y las mismas peticiones en general, secreto, partida y sin clasificar.

Mutaciones: `AUD1`…`AUD8`, una por hallazgo; se quitan las `EQX_*`. `herramientas/huella_lote.py` imprime la huella de peticiones y lote de cinco escenarios de un nivel; corrida sobre la versión anterior y esta, dice si las grabaciones siguen sirviendo.

Revisión de 070490f4 (altas 1 y media 4, corregidas; las demás, pendientes de decisión sobre el contrato):
- Cada pieza conserva su estado, motivo y candidatas. No se unen piezas que sus audiencias deciden distinto (pendiente o ambigua para una, publicable para otra). La mención lleva las candidatas de su pieza. Prueba: `test_r1_…` (dos órdenes). Mutación: `AUDR1_estado_de_otra_audiencia`.
- La equivalencia se acepta sola (`auto_accepted`) si la vista que la propone habría publicado la unión. Si no, `incierto` con `identidad_pendiente`. Prueba: `test_r1_…` (no aceptada) y `test_h4` (aceptada). Mutación: `AUDR4_equivalencia_siempre_aceptada`.

**Lectores reales y herencia** (decisiones A, C y D del organizador sobre 111db309):
- *Vistas = lectores reales* (`s9k_engine/lectores.py`). Se llama a `decidir_visibilidad` del contrato (`web.py`) con contextos sintéticos; no hay tabla propia en el motor. Los contextos:
  - miembro sin pertenencia (sin y con referencia) y bóveda pública;
  - jugador (sin y con referencia);
  - personaje activo, uno por documento de personaje o grupo, con una concesión sobre lo de su documento, sin permisos;
  - usuario: el jugador más su documento;
  - quien dirige, con las 8 combinaciones de referencia, secreto y futuro y concesiones sobre todo lo de grupo y personaje, nunca usuario;
  - quien clasifica.
- Cada átomo es (nivel, documento, ámbito). Las vistas son los conjuntos distintos y no vacíos que resultan. Como mucho hay 14 + P + 2·U lectores (P documentos de personaje o grupo, U de usuario); con pocos niveles quedan dos o tres vistas.
- *Herencia.* Cada vista hereda los veredictos de sus madres (las vistas contenidas en ella). Si dos madres discrepan, no se hereda: queda separado, y la madre que lo unía lo propone como equivalencia.
- *Preguntas.* Por nombre se hacen las tandas de siempre sobre lo que ve la vista, con el ancla en lo ya visto, y solo se pregunta la tanda que tiene una pieza nueva.
- *Cota.* Por vista y nombre se pregunta como mucho min(nuevas, ⌈visibles/5⌉) conjuntas, más los pares de las tandas sin «misma». Cada pieza es nueva solo en las vistas mínimas que la contienen. Lo que preguntan las vistas con madre se cuenta en `identidad_por_audiencia`.
- *Coste de CPU.* `decidir` se ejecuta una vez por vista: K·G con K vistas. `medir_lote.py --restringidos N` lo mide con muchos documentos de personaje.
- *Unión y nombre.* Admisible exige un átomo común a todos los lectores que ven alguno: sustituye a «audiencia mínima» y cubre los niveles incomparables y los dos personajes. El nombre y el id salen de esos átomos comunes.
- *Prueba.* El comparador recorre todos los lectores. Compara el lote filtrado con la ejecución de su evidencia sola por el camino de un nivel (los fragmentos se marcan como `general`). Antes la referencia también iba por el camino de varias audiencias y separaba igual, por eso no aparecían «más separado» ni «pendiente». En lo igual compara nombre, tipo, alias y motivo, y ninguna mención puede llevar una candidata que el lector no ve. Diferencias admitidas, contadas aparte:
  - más separado con equivalencia aceptada y visible;
  - fragmentos pendientes por presupuesto;
  - lo que publica un lector que ve menos y lo ve entero.
  «Separado entre lotes» ya no se admite (ver abajo). Además, nada que su ejecución separa puede acabar unido.
- El primer lote de las semillas impares mezcla niveles. La búsqueda simulada filtra citas y alias por nivel, como B.
- Seis escenarios dirigidos, con su resultado y lo que ve cada lector escritos a mano.
- Defecto conocido (decisión B): `test_diario_de_personaje_un_fragmento_por_lote_encuentra_lo_suyo`, marcado como xfail estricto.
- Mutación `AUDC_pregunta_tambien_lo_heredado`.

**Rendimiento (medida del organizador: 500 fragmentos, exponente ≈1,9).** El recorrido de todos los pares de grupos con `variante_grafica` (SequenceMatcher) era cuadrático. Ya estaba antes de las audiencias. Además, `grupos_nombre` comprobaba si un grupo ya estaba con `in` sobre una lista de dataclases, y el registro de pares deducidos se recorría entero en cada par. Ahora:
- se compara cada par de nombres distintos una vez (`pares_por_nombre`, mismo resultado y orden);
- se usan conjuntos de claves en `grupos_nombre` y en el registro.

Prueba: `test_identidad_compara_cada_par_de_nombres_una_vez` (cuenta llamadas, no segundos). Está en `tests/test_coste_identidad.py` porque la calibración de mutaciones excluye `test_herramientas.py`; allí `RND` sobrevivía. Mutación: `RND_pares_de_grupos_todos_contra_todos`. Los pares del mismo nombre siguen siendo O(pares) porque `decidir` los necesita.

**Huella.** `huella_lote.py` da una huella por campo de primer nivel del lote. Con `--contra ÁRBOL`, cada árbol corre en su propio proceso y se listan las rutas distintas.

**Orden de ingesta (decisión del organizador: «separado entre lotes» es fallo).** Cada pieza consulta además con el alcance de los otros lectores reales: referencia, secreto y futuro (los que su alcance no cubre) y, solo si aparece algo nuevo, director y partida para situarlo. Lo que solo encuentra uno de esos alcances es un enlace (`LNK`, átomo de ese nivel) que solo ve quien ve ese nivel. Solo la vista que lo ve usa esa candidata; la pieza general no la recibe (E2). La equivalencia que propone sale con `restriccion_propuesta` de ese nivel (`heredada_de_fuente`), porque su cita del lote puede ser general.
- *Cota por pieza:* una consulta propia, una por nivel máximo no cubierto (como mucho tres) y, si aparece algo nuevo, como mucho dos más. No se repite lo que devolvió la propia consulta. Sin ámbito en el contexto no hay consultas extra.
- *Las peticiones al modelo y el lote de un solo nivel no cambian* si las consultas extra no traen nada nuevo (la huella lo comprueba). Si traen algo, el lote pasa a varias audiencias, que es lo correcto.
- *Pruebas:* `primer_lote_mezclado_alias_secreto` y `primer_lote_general_alias_secreto_despues`, escritas a mano; `test_el_orden_de_ingesta_no_cambia_lo_que_ve_cada_lector` (mismo resultado por lector en los dos órdenes) y `test_consulta_de_otros_lectores_acotada`. Mutaciones `LNK1`–`LNK3`.
- *Límite:* si el nivel del enlace es incomparable con todas las citas de la equivalencia (referencia frente a una cita secreta), el contrato no tiene un nivel que exprese «secreto y referencia». Se propone `pendiente_clasificacion`, que solo ve quien clasifica.
- *Versión del contrato:* en `lectores.py`, quien dirige ve grupo y personaje por una concesión sintética a su usuario (DO-17), no por `_por_nivel`. En 1.2.0 esa concesión es válida (`_concesion_valida`). Si 1.2.1 la sigue aceptando, salen las mismas vistas y los resultados escritos a mano no dependen de la versión. La 1.2.1 no está en esta rama: lo dirá la prueba conjunta.

**CI de d748262e y 4432e864.**
- *Peticiones de `sin_clasificar_con_publicada_general`.* Con lectores reales salían dos vistas: la de quien no clasifica, que solo ve la publicada, y la de quien clasifica, que lo ve todo. La primera capa no tenía piezas, así que la pregunta por la publicada iba sola y las conjuntas en otra llamada. Ahora, si todo lector que ve alguna pieza ve todos los átomos (`decide_uno_solo`), decide un solo lector y el lote va por el camino de un nivel, con las mismas peticiones. Prueba: `test_regresion_un_solo_nivel_con_publicada_general`. Mutación: `UNO_…`. `huella_lote --contra` enseña la primera petición distinta.
- *XPASS del diario.* Los dos fragmentos de la prueba estaban en la posición 0 del mismo documento. El id de la entidad sale del ancla (documento y posición), así que coincidía sin que hubiera vínculo. La búsqueda simulada es ahora exactamente `en_alcance` de B, también en `get`.
- *Coste en IA con `--restringidos`.* Lo que se deduce de lo heredado no se pregunta: un par de piezas que están en un mismo componente de «misma» heredado, sin «distinta», lo une `decidir`. Ejemplo: dos diarios unidos cada uno a la misma pieza general. `medir_lote` da ahora lo extra frente al mismo lote todo general (elementos y peticiones de identidad, consultas). Prueba: `test_lo_que_se_deduce_de_lo_heredado_no_se_pregunta`. Mutación: `DED_…`.
- *Sin rastro.* Lo que solo trae la consulta de otro lector se verifica en llamadas que solo llevan preguntas de los mismos lectores (revisión de b0524464, punto 2) y no cuenta en descartes. Prueba: `test_lo_de_otro_lector_no_deja_rastro_fuera_de_su_vista`. Quedan fuera de la prueba, por diseño, la equivalencia restringida, la entidad referenciada y el uso agregado del verificador.
- *Documentos de personaje y grupo (CI de b8249f18, semilla 5).* Entre las consultas de otros lectores está la de quien dirige, con nivel `personaje` (DO-17). Lo que solo aparece ahí se enlaza por documento: son los documentos de las evidencias que no ve `partida` (lo dice una consulta con ese alcance por la misma vía; revisión de b0524464, punto 4). Cada uno es un enlace `personaje` de ese documento, que ven quien dirige y el lector de ese documento. Sin documento atribuible, el enlace es `director`. La publicada de un documento restringido la ve el lector de su documento; si es de varios, solo quien dirige.
  - Esto también resuelve el diario de un fragmento por lote, sin campo nuevo. Prueba: `test_diario_de_personaje_un_fragmento_por_lote_encuentra_lo_suyo`, que ya no es xfail. Contrario: `test_diario_ajeno_no_llega_a_otro_diario`. Mutación: `LNK4`.
  - *Límite del contrato:* la equivalencia que propone el lector de un diario lleva la restricción `personaje`, pero `RestriccionPropuesta` no dice de qué documento. Solo la ven quien dirige y quien tenga una concesión sobre ella. El comparador lo cuenta aparte (`restringida_a_documento_sin_concesion`).
  - *Notas de `usuario`:* `personaje` no las devuelve (son incomparables), y consultarlas mezclaría notas de personas distintas. Queda como límite declarado.
- *Varias publicadas:* con dos o más publicadas no decide un solo lector (`UNO2`), porque quien no ve las piezas las ve separadas.
- *Diagnóstico.* Un «más separado sin equivalencia» de la propiedad dice ahora los niveles del lector, el lote y los niveles de cada parte y las equivalencias entre ellas. También dice si la ejecución del lector sin sus documentos de personaje, grupo o usuario las une (si no, depende de ellos: decisión B).

**Revisión independiente de b0524464 (no a integración; todo en un solo SHA).**
1. *El enlace de un documento llevaba citas de otros documentos (ALTA).* La candidata y la pregunta van ahora POR ENLACE, con la versión que ve su lector: la del nivel (lo que devuelve B con ese alcance), o, para un documento de personaje o grupo, lo que ve `partida` más lo de ESE documento (citas, y alias con alguna cita entre ellas). El enlace solo existe si con esa versión el nombre de la pieza sigue coincidiendo. Los veredictos se guardan por enlace (`mapa_lnk`), y cada vista usa los de los enlaces que ve. Desaparece la elección alfabética entre niveles incomparables (`min(ns, key=str)`). Pruebas: `test_el_enlace_de_un_diario_no_lleva_lo_de_otro_diario` (Brann/el Cuervo, con «misma» y con «insuficiente») y `test_alias_en_referencia_y_en_un_diario_cada_enlace_con_lo_suyo`. En la propiedad, las semillas impares llevan un diario con varios fragmentos en los dos lotes, así que el segundo encuentra citas suyas ya publicadas. Mutaciones: `LNK4` (rehecha), `LNK5`, `LNK6` y `LNK7`.
2. *Peticiones con preguntas de vistas distintas.* En el camino de varias audiencias, `verificar` se llama una vez por grupo de elementos que ven exactamente los mismos lectores. El camino de un nivel no cambia: la huella tiene que seguir idéntica. Lo que trae la consulta de otro lector sigue contando como pregunta por audiencia. La prueba de «sin rastro» mira ahora todas las peticiones. Mutación: `VER1`. Las peticiones de más con 100 fragmentos y 20 diarios las da `medir_lote --restringidos` en GitHub; aquí no se ejecuta nada.
3. *Comparador.* La clase `restringida_a_documento_sin_concesion` exige que el lector vea el documento del enlace, es decir, una cita de las entidades de la equivalencia en un documento de personaje o grupo que ve. Si no, es fallo. Prueba escrita a mano, con su contrario: `test_comparador_cuenta_aparte_solo_al_lector_del_documento`. Mutación: `CMP`.
4. *Privacidad.* Lo que ve `partida` se pide por la misma vía que la consulta de la pieza (`find_contextual`, con la privacidad del perfil y con los nombres de la pieza más los que ve `personaje`), y no con `get`, que filtra siempre como `publico`. La búsqueda simulada imita las dos privacidades, el tope de 20 citas y el nombre por alcance (alias con alguna cita visible; sin nombre visible no se ofrece). La prueba del diario lleva la cita general como privada. Mutación: `PRIV`.
   - *Límites declarados:* (a) más de 20 citas (`MAX_EVIDENCIAS` de B): lo que no llega no se usa, y una cita de `partida` que quede fuera de esa lista se tomaría por restringida; (b) el nombre preferido lo elige B por ámbito: si con `partida` no queda ningún nombre visible, B no ofrece la entidad y sus citas de `partida`, si las hubiera, se tratarían como restringidas; (c) el contrato no da el nivel de cada cita (`Evidence` no lo tiene), así que se decide comparando las dos listas.
5. *Dos equivalencias del mismo par.* El escritor guarda una por par. El comparador las agrupa por par como él: el par vale para un lector solo si las ve todas. Los pares repetidos se cuentan aparte (`equivalencias_del_mismo_par`, en la línea del resumen). Prueba: `test_comparador_agrupa_las_equivalencias_por_par_como_el_escritor`. Mutación: `PAR`.

**Revisión de 6794b5bc (un SHA encima).**
- *Prueba roja (`KeyError: 'nivel:personaje'`).* `diagnostico` pedía el nivel de las marcas `NIVEL` de las restricciones, que no son fragmentos. Ahora usa solo los fragmentos y lista aparte las restricciones que ve el lector. La propiedad aleatoria habría chocado igual al informar de un fallo real con un lector que ve alguna restricción: es el mismo código.
- *A. Nombre preferido en la versión `personaje|D`.* Se guarda la candidata completa que devuelve `partida`. El nombre de `personaje` solo se conserva si `partida` lo ve o aparece en una de las citas de la versión. Si no, se usa el de `partida` o el primer alias que quede; sin ninguno, no hay enlace (`version_de_documento`). La búsqueda simulada sabe ahora qué citas prueban el nombre preferido (`citas_nombre`). Prueba: variante `nombre` de `test_el_enlace_de_un_diario_no_lleva_lo_de_otro_diario`. Mutación: `NOM`.
- *B. Solo semántica en un documento.* Para `personaje|D`, una candidata solo semántica exige además `nombres_compatibles` con esa versión. La búsqueda simulada tiene una vía semántica (`semanticas`: una palabra en común con lo que ve el alcance). Prueba: variante `semantica`. Mutación: `SEM`.
- *C. Privacidad.* Si B devuelve la candidata vacía, no se consulta `partida` con su nombre (iría a los embeddings) y no hay enlace. La búsqueda simulada vacía la entidad que la privacidad de la consulta no admite, como B. Prueba: `test_candidata_vaciada_por_privacidad_no_se_consulta_con_su_nombre`. Mutación: `VAC`.
- *Coste.* La consulta de `partida` es una por entidad que solo aparece con `personaje`, como mucho `limite_candidatos` por pieza. `medir_lote --ambito [--restringidos N]` publica la primera mitad y procesa la segunda con ámbito y la búsqueda que aplica el alcance. Da las consultas (por nivel), los elementos y las peticiones de identidad, y lo extra frente a la misma mitad sin ámbito.

**Revisión de 3047f27f.**
1. *Nombre y alias de la versión `personaje|D`: una sola regla.* Se conservan solo si `partida` los ofrece como nombre o alias, o si los respalda una cita PROPIA de D (de D y no vista por `partida`). El alias se respalda por sus `evidence_ids`; el nombre, por palabra completa, como `_nombrar` de B (`(?<!\w)…(?!\w)` sobre el texto normalizado). Una cita general ya no respalda un nombre: alguien pudo restringirlo, y B lo guarda en el nombre, no en la cita. Pruebas (sobre `version_de_documento`): nombre y alias restringidos a personaje con cita general; «Ana» frente a «mañana», con su contrario. Mutaciones: `NOM` (al día), `NOM2`, `NOM3` y `ALI`.
2. *Resto de C.* Una candidata de `partida` que B vacía por privacidad y a la que deja el nombre no ofrece nada: la regla está en un solo sitio, al principio de `version_de_documento`. Es lo único que usa esa candidata; sus citas, vacías, no cambian `vis_p`. Prueba: `test_partida_vaciada_por_privacidad_no_ofrece_su_nombre`, con su contrario. Mutación: `VAC2`.

Límites:
- Las vistas de varias audiencias que no son ni una sola ni todas no tienen pregunta propia. La propiedad se comprueba en ellas con un verificador coherente.
- Un lote de personaje (un documento por personaje) es ya de varias audiencias.

**Tamaño del lote**: `herramientas/medir_lote.py` (10, 100 y 500 fragmentos inventados), para lanzar en GitHub.
