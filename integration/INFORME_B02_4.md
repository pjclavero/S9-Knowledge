# Informe del Equipo B (integración) — B02.4

**Base:** `equipo-b/integracion@0245bd1` (copia de trabajo sin git; el organizador commitea). **Fecha:** 19-12-2026. **Arquitectura:** DO-12 (Stanza + LangExtract + Sentence Transformers); no se comparan tecnologías.
**Alcance de este informe:** B0, B1 (parte B), B2, B3, B5. B4 (corpus y comparador) lo lleva otro agente de B en `evaluation/`.

## 1. Qué se entrega

| Tarea | Entregable | Estado |
|---|---|---|
| B0 | [`SOLICITUD_MODELOS.md`](SOLICITUD_MODELOS.md) y, tras la autorización del propietario, [`MANIFIESTO_MODELOS.md`](MANIFIESTO_MODELOS.md) | Descargado. E5 verificado sin red. **Stanza no carga con el lock de A** (torch 2.16 ↔ recursos 1.15.0) y coref necesita un modelo base no autorizado |
| B1 | `contracts/s9k_contrato/proveedores.py` (MINOR 1.1.0) + `contracts/tests/test_proveedores_en_proceso.py` | Hecho; esquemas no regenerados (organizador) |
| B2 | `s9k_integracion/embeddings.py`, `busqueda.py` | Hecho; `find_contextual` contra la firma orientativa de §7 |
| B3 | `documentos.py`, `fragmentacion.py`, `bovedas.py`, `http_seguro.py`, `generacion.py`, `proveedores.py` | Hecho para texto y PDF con capa de texto; OCR y visión: interfaz, sin motor instalado (**OCR: hecho en la Ronda 3**) |
| B5 | `comprobacion.py` (`python -m s9k_integracion.comprobacion`) | Hecho; importa el motor real de A, no lo sustituye. Sin ejecución real (motor de A sin punto de entrada todavía; inferencia congelada) |

## 2. Contrato (B1, MINOR 1.1.0, retrocompatible)

En `proveedores.py`:
- `ProviderKind.local_en_proceso`: biblioteca cargada en el mismo proceso. Un validador de `ProviderConfig` exige `local=True`, sin `secret_ref`, sin `base_url`/`url`/`endpoint` en `params` y solo capacidades de `CAPACIDADES_EN_PROCESO` (`embeddings`, `reranking`). Los valores anteriores siguen siendo válidos.
- `ModelResource`: manifiesto reproducible de un recurso cargado (biblioteca y versión, modelo, revisión, idioma, `files_sha256`, dimensión, entrada máxima, licencia y dispositivo). Sin rutas del servidor.

No toqué `motor.py` ni `conocimiento.py` (son de A). Pendiente del organizador: subir `CONTRACT_VERSION` y `pyproject` a 1.1.0, añadir el registro de versiones de `contracts/README.md` y regenerar esquemas si se decide exportar `ModelResource`. `ProviderConfig` no forma parte de los esquemas exportados, así que la comprobación de sincronía sigue en verde.

## 3. Componentes recuperados de la V3 (copiados y adaptados, solo lo necesario)

| Destino | Origen | Qué se conserva | Qué cambia |
|---|---|---|---|
| `http_seguro.py` | `legacy/v3/data-engine/app/external_processing/http_safe.py@v3-archivada` | Rechazo de toda redirección, plazo de pared con `read1`, lectura con tope de bytes | Errores propios; sin `Retry-After` (sin reintentos en el proveedor) |
| `generacion.py` | `legacy/v3/data-engine/app/external_processing/providers/ollama.py@v3-archivada` | API nativa `/api/chat`, sin endpoint por defecto, transporte seguro, contenido del modelo tratado como dato | Implementa `GenerativeModel`; `num_ctx` obligatorio; `finish_reason` honesto; `puede_enviar`; semáforo global por servidor; sin reintentos anidados |
| `proveedores.py` | Idea de `knowledge_v3/extraction/provider_port.py@v3-archivada` | Un único puerto | `ProviderSet` del contrato; externos no implementados y sin caída a ellos |
| `documentos.py` | `knowledge_v3/multimodal/textutil.py@v3-archivada` (`normalize_newlines`, `decode_text`, `strip_span`, `split_paragraphs`, `split_bounded`, `join_wrapped_lines`) y `multimodal/adapters/pdf.py@v3-archivada` (`_open_reader`, `_fallo_de_cifrado`, bucle por página) | UTF-8 estricto, rechazo de binarios, cifrado vacío/contraseña/cifrado no soportado, página rota que no tumba el documento, unión de líneas visuales sin cambiar longitudes | Salida `DocumentoLeido` (texto del documento + tramos por página); sin episodios ni glosario; sin detección de escaneos por cobertura de imagen |
| `fragmentacion.py` | `multimodal/adapters/text.py@v3-archivada` (párrafos y troceado acotado) e ids por SHA-256 de `multimodal/ids.py@v3-archivada` | Offsets absolutos exactos | Agrupa párrafos hasta `max_caracteres`; produce `SourceChunk` con `offset_map` contiguo y `s9k_contrato.ids.derive_id` |
| `bovedas.py` | `legacy/v3/viewer/app/boveda_juegos.py@v3-archivada` (`es_carpeta_de_juego`, `carpetas_de_juego`) | Carpeta de primer nivel, no `_`/`.`, no enlace; nombre sin normalizar | Sin perfil de juego; `vault_id` debe cumplir el patrón del contrato; las descartadas se declaran con motivo |

Desarrollo nuevo: `embeddings.py`, `busqueda.py`, `comprobacion.py`, `errores.py`.

## 4. Interfaces

- `ConjuntoProveedores` (`ProviderSet`): `construir_proveedores(configs, endpoints=, embeddings=)`. `endpoints` (provider_id → URL) viene de la configuración del despliegue, nunca del repositorio. Generación y verificación: `OllamaGenerativo` (Ollama local, `num_ctx` explícito, concurrencia 1 por servidor). Embeddings: `EmbeddingsLocales` (`local_en_proceso`). Visión y reranking: `None`; `notas` explica cada ausencia.
- `OllamaGenerativo.generate`: `stop` solo si el servidor terminó con `done_reason=stop`, hay contenido y, si se pidió esquema, el JSON es válido. `length` si cortó la salida. `error` ante fallo de red o HTTP, redirección, plazo, salida vacía, respuesta no terminada, error del servidor o posible truncado de la entrada (`prompt_eval_count + max_tokens > num_ctx`; Ollama recorta la entrada sin avisar). El motivo queda en `ultimo_error` y `usage.failures`. Si `puede_enviar` lo prohíbe, `EnvioNoPermitido` sin llamada.
- `EmbeddingsLocales`: `SentenceTransformer(ruta, device="cpu", local_files_only=True, trust_remote_code=False)`, prefijo `query: ` configurable, `normalize_embeddings=True`, rechazo (`EntradaDemasiadoLarga`) si el texto supera `max_seq_length` según el propio tokenizador. `recurso()` devuelve el `ModelResource` (dimensión, revisión, límite).
- `BusquedaCandidatos` (`CandidateLookup`): `registrar(vault_id, candidatos)` (rechaza ids ajenos), `find`, `get`, `find_contextual(vault_id, profile, limit)` y `buscar(...)` (con vía y puntuación para diagnóstico). Vía textual exacta (nombre o alias; NFC + `casefold`) y vía semántica con `util.semantic_search` sobre el corpus de **una** bóveda, más revalidación de la bóveda en cada resultado. La puntuación ordena y no descarta (salvo un mínimo explícito). Perfiles rotulados (`nombre: …; tipo: …; alias: …; descripción: …; contexto: …`).
- `fragmentar(doc, …) -> list[SourceChunk]`; `leer_fuente(bytes, nombre=)`; `detectar_bovedas(raíz)`, `documentos_de(bóveda)`.
- `comprobacion.ejecutar(motor, chunks, contexto)` → `validar_lote` + contabilidad propia de B (ningún fragmento perdido ni completo falso). `cargar_motor("modulo:objeto")`, por defecto `s9k_engine:crear_motor` (nombre a confirmar con A).

## 5. Pruebas

`python -m pytest integration -q -p no:cacheprovider` con el venv común de A, `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1` y el contrato de esta copia en `PYTHONPATH` (el venv tiene instalado en modo editable el contrato de la copia de A, sin la 1.1.0):

- **21 passed, 1 skipped, rc=0** (13,4 s). El omitido es la prueba opcional con pesos reales (`S9K_E5_DIR`), que pasó aparte: **1 passed, rc=0**.
- Contrato: `python -m pytest -q` en `contracts/` → **57 passed, rc=0** (50 previas + 7 nuevas). El venv común no tiene `jsonschema`; se tomó del venv de B (`jsonschema==4.26.0`, `pydantic==2.13.4`).

Qué cubren (sin red externa ni pesos; servidor HTTP simulado en `localhost`, vectores deterministas):
- **T02-e (parte B):** salida cortada → `length`; JSON roto, vacía, no terminada, posible truncado de entrada, error del servidor y HTTP 500 → `error`; redirección no seguida; plazo de pared.
- **T02-g (parte B):** `reservado` nunca sale a un externo (sin petición); el `ProviderSet` elige Ollama local aunque un externo tenga más prioridad y falla cerrado si solo hay externos; sin `num_ctx` explícito no se construye.
- **T01 (parte B):** `SourceChunk` válidos con offsets exactos e ids deterministas (acentos, CRLF y párrafos largos); PDF con página sin texto declarada pendiente; detección de bóvedas; parámetros reales de la fábrica de Sentence Transformers; prefijo E5 y rechazo sin truncar; lookup filtrado por bóveda **antes** de codificar y buscar; homónimos devueltos sin fusionar; alias exacto que no depende de la puntuación; ruta B5 que acepta un lote correcto y detecta un «completo» con un fragmento perdido.

## 6. Limitaciones y pendientes

1. **Stanza no carga** con `torch==2.16.0+cpu` (formato antiguo de los `.pt` de recursos 1.15.0). Bloquea el paso 2 de A. Lo decide A + organizador (versión de torch del lock); no se aplica `weights_only=False`.
2. **Coref** necesita `FacebookAI/xlm-roberta-large` (2,1 GiB, MIT): pendiente del propietario.
3. **Elección del modelo de embeddings** (e5-small frente a qwen3-embedding:0.6b): pendiente del propietario. Recomendación de B: e5-small.
4. **`EntityProfile` y evidencia de candidatos** (§7): A aún no ha dejado propuesta en `motor.py`. `find_contextual` acepta `PerfilConsulta` o cualquier objeto con `name`, `entity_type`, `aliases`, `description` y `context`. `EntityCandidate` no lleva evidencia (`extra=forbid`); queda para la PR común.
5. **(Superado en la Ronda 3 para el OCR; la visión sigue aplazada.)** **OCR y visión:** no hay motor OCR instalado (ni Tesseract ni pdftoppm autorizados aquí). Las páginas sin texto se declaran en `paginas_sin_texto`; `ProveedorOcr` es solo interfaz. Tampoco hay detección de escaneos con pie residual (cobertura de imagen de la V3).
6. **Idioma:** `fragmentar` recibe el idioma; no hay detección automática (`und` por defecto).
7. **Truncado de entrada en Ollama:** la comprobación usa `prompt_eval_count`. Con caché de prompt puede contar menos y no detectarlo (falso negativo, nunca falso positivo). Se medirá con el servidor real.
8. **Dependencias:** `integration/requirements.txt` usa las versiones de `engine/requirements.txt` de A. `pypdf==6.1.1` no está en el lock común: lo instalé en el venv común con `--no-deps` y versión fija; hay que incorporarlo al lock. Divergencia a resolver por el organizador: el lock de A fija `pydantic==2.14.4` y `contracts/requirements.txt`, `2.13.4`.
9. **Caché duplicada:** la descarga de Stanza dejó 1,4 GiB en la caché de usuario de Hugging Face. Sin borrar; se puede eliminar si se autoriza.
10. Sin ejecución real de B5: inferencia congelada y motor de A sin punto de entrada publicado.

## Ronda 2 en VM110

**Base:** `equipo-b/integracion@a40d343` → commit de esta ronda en el clon de la máquina de pruebas del Equipo B (sin push). **Motor de A:** `origin/equipo-a/motor@56ec1f0` (exportado con `git archive`, sin modificar, importado por `S9K_ENGINE_SRC`). **Inferencia:** ninguna llamada a Ollama en esta ronda; todo con proveedor simulado o servidores HTTP falsos locales. Toda ejecución con Stanza/xlm-roberta/e5 se hizo bajo el cerrojo compartido de carga pesada.

### R2.1 Comprobación conjunta (B5): `python -m s9k_integracion.comprobacion`

documento → `SourceChunk` → `crear_motor` de A → `KnowledgeBatch` → `validar_lote` + contabilidad de B. Por defecto **una fase por documento** (la segunda ve como candidatas las entidades de la primera: identidad entre documentos); `--un-lote` lo hace en una sola llamada.

- **Registro por etapa** en un directorio de resultados que **debe estar fuera del repositorio y vacío** (permisos 700): `etapa_stanza.jsonl` (menciones, cadenas, degradaciones, carga y RSS), `etapa_langextract.jsonl` (por pasada E/R: extracciones, fallo, llamadas), `etapa_candidatos.jsonl` (consulta, vía `nombre_exacto|alias|semantica`, similitud), `etapa_identidad.jsonl` (cada decisión: pendiente, motivo, candidatas, unión), `etapa_registro_candidatos.jsonl`, `lote_faseN.json`, `llamadas_ia.jsonl` (una línea por llamada) y `resumen.json` (embudo con pérdidas entre etapas, contabilidad, conocimiento validado, tiempos por etapa y por función, tokens, RSS y pico). La observación envuelve `ejecutar_pasada`, `decidir` y el analizador de A en tiempo de ejecución y los restaura; no cambia el motor.
- **Modo real:** `S9K_OLLAMA_URL` (solo por entorno), `num_ctx=8192` fijo, `keep_alive` largo (2 h por defecto), `--presupuesto-s` **obligatorio**. **Presupuesto de inferencia:** suma `prompt_eval_duration + eval_duration`; `load_duration` se contabiliza aparte y no consume presupuesto. Antes de cada llamada se estima el prellenado (caracteres/3 a 12 tok/s); si no cabe en lo que queda o el presupuesto está agotado, **la llamada no se envía** (`PresupuestoAgotado`), se registra el rechazo y el proceso termina limpio con código 3 tras escribir el registro. El plazo de cada petición HTTP es `restante + carga máxima`, de modo que una llamada no puede rebasar el presupuesto más de lo que tarda en cortarse.
- **`--simulado`:** proveedor local sin red que reproduce el formato de LangExtract y del verificador y nunca respalda nada (`insuficiente`/`parcial`): prueba la tubería entera con Stanza, LangExtract y e5 reales sin inferencia. `--registrar todas` registra también las no publicables como candidatas para ejercitar la vía de identidad entre documentos.

### R2.2 Documentos para la comprobación conjunta y coste estimado

Del corpus de calibración del Equipo B (**no reservado**): extractos del primer fragmento de dos documentos sobre la misma persona (una biografía moderna y una crónica en castellano antiguo). Fuera del repositorio, en el almacén de evaluación de B, con su hash.

| Juego | Doc. A (biografía) | Doc. B (crónica) | Fenómenos |
|---|---|---|---|
| **mínimo** | 353 car. `sha256:f0b559da…` | 371 car. `sha256:4cb4d17d…` | identidad compartida (Roger de Flor); alias totalmente distintos (Roger von Blume, Rutger Blume); Brindisi ↔ Brindiz; homónimos (emperador Federico II / Federico); sujeto omitido; padre «Ricardo de Flor»; relación dirigida (hijo de); fechas (c. 1267, 1305); atributos (caballero templario, alemán) |
| **recomendado** | 1118 car. `sha256:1ae8e9a3…` | 1447 car. `sha256:2886438b…` | lo anterior + Federico II emperador frente a Federico II de Sicilia; Acre = San Juan de Acre = Ptolemayde; atribución («como refiere Pachimerio», «los templarios le acusaron»); negación («no se podia defender»); evento con fecha (defensa de Acre, 1291); entidades sin relaciones (Valencia, Mallorca) |
| completo (sim-01) | 1488 car. | 1950 car. | todo el primer fragmento |

Coste, medido con el **proveedor simulado sobre el motor real de A** (prompts reales; tokens = caracteres/3) y velocidades medidas de Qwen 2.5 7B en CPU (≈12 tok/s entrada, ≈6,5 tok/s salida). La salida es una estimación (la simulada no es representativa) y el pase R simulado no devuelve relaciones, así que en real habrá además verificación de relaciones:

| Juego | Llamadas (sim.) | Tokens entrada | Prellenado | Salida estimada | **Inferencia estimada** |
|---|---|---|---|---|---|
| mínimo | 9 (4 E/R + 5 verificación) | ≈8 400 | ≈700 s | ≈2 000–2 800 tok ≈ 310–430 s | **≈17–19 min** (+2–4 min si hay relaciones) |
| recomendado | 14 | ≈20 800 | ≈1 730 s | ≈4 000 tok ≈ 615 s | **≈39–45 min** |
| completo | 16 | ≈26 200 | ≈2 190 s | ≈4 500 tok ≈ 700 s | **≈48–55 min** |

Más una carga en frío (≈280 s, fuera del presupuesto) si el modelo no está ya cargado con `num_ctx=8192`. El coste está dominado por la **entrada fija** de los prompts (ejemplos de LangExtract ≈1 300 tokens por pase y contexto de verificación), no por el texto del documento. **Propuesta:** el juego **mínimo** con `--presupuesto-s 1080` es el mínimo útil y prueba la tubería real con un modelo real; probablemente se corte por presupuesto en la verificación del segundo documento (el corte limpio también es un resultado). El **recomendado** necesita ≈45 min de inferencia: solo si el organizador lo autoriza. Una reducción del coste fijo de los prompts es decisión de A.

Observaciones de las ejecuciones simuladas (no miden calidad; para A):
- La primera carga de Stanza con correferencia tarda ≈147 s; RSS ≈4,5–4,8 GiB y pico ≈5,9 GiB con el juego completo (de 8 GiB de la máquina).
- Llegan a identidad, como entidades, menciones de correferencia que no son nominales («fue», «Ejerció», «también», cláusulas completas): consultan al lookup y entran en el lote como entidades (fase 1 del completo: 56 entidades para 57 menciones no pronominales).
- Con e5-small las similitudes entre perfiles quedan comprimidas (≈0,85–0,90 para casi todo): la vía semántica devuelve siempre los mismos candidatos y no discrimina; la textual sí encontró «Roger de Flor» entre documentos y el motor pidió la verificación de identidad (simulada: pendiente `identidad_no_verificada`, que es lo correcto sin respaldo).

### R2.3 Multiproveedor y privacidad (§11)

| Destino | Origen V3 | Qué se conserva | Qué cambia |
|---|---|---|---|
| `externos.py` | `legacy/v3/data-engine/app/external_ai/openai_compatible.py@v3-archivada`, `legacy/v3/data-engine/app/external_processing/providers/nvidia.py@v3-archivada` | `/chat/completions` y `/embeddings`, Bearer, validación de URL base, mapa de errores HTTP, `finish_reason` | `GenerativeModel`/`EmbeddingModel` del contrato; política antes de conectar; clave resuelta por llamada desde `secret_ref`; transporte de `http_seguro.py` |
| `credenciales.py` | `legacy/v3/data-engine/app/knowledge_v3/proveedores_ia.py@v3-archivada` | AES-GCM con clave derivada por HKDF de una clave maestra, máscara de claves | Clave maestra solo por entorno o fichero 0600 (sin ruta por defecto); dato asociado = referencia (un token no se puede mover de referencia); almacén 0600 obligatorio |
| `seguridad.py`, `politica.py` | `legacy/v3/data-engine/app/external_ai/security.py@v3-archivada`, visibilidades tope de `proveedores_ia.py@v3-archivada` | Patrones de secretos; tope por visibilidad | Bloqueo de la carga si contiene un secreto o la propia clave; política sobre `puede_enviar` del contrato |
| `origenes.py` (no-montado ≠ vacío) | `legacy/v3/viewer/app/vault_mount.py@v3-archivada` | Un origen que no responde no es una bóveda vacía | Reconciliación de inventario con estado `no_disponible` |

La V3 **no tenía** adaptadores propios de Anthropic ni de Gemini (solo una mención en el analizador de respuestas): no se implementan; ambos son utilizables por su endpoint compatible con OpenAI como `openai_compatible`.

- **Política de salida en código** (`PoliticaSalida`, sobre `puede_enviar`): `reservado` nunca a externos; `privado` solo con autorización expresa por proveedor (`privado_autorizado`) **y** `allows_private_data`; `publico` solo a externos habilitados y con externos permitidos en el despliegue (desactivado por defecto). Se aplica al texto **y** al contexto recuperado: el lookup recorta evidencias, alias y descripción de una candidata más restrictiva que la petición (queda la etiqueta); los embeddings externos se piden por clase de privacidad y una candidata sin clase cuenta como `reservado`.
- **Sin caída automática a externos:** el relevo solo va a proveedores locales; un externo nunca entra como relevo y, si la política lo rechaza, no se prueba el siguiente externo.
- **Selección por función** (entidades, relaciones, atributos, eventos/cronología, verificación, visión, embeddings, reranking): `seleccion` por función o, en su defecto, capacidad y prioridad. El contrato tiene **un solo puerto de generación**, así que las cuatro funciones generativas deben resolver al mismo proveedor; si no, `ConfiguracionInvalida` (ver propuestas de contrato).
- **Trazabilidad por llamada** (`llamadas_ia.jsonl`): función, proveedor, tipo, local, modelo y versión, configuración efectiva (lista blanca de parámetros), privacidad, tamaño y SHA-256 de la entrada, tokens, inferencia/prellenado/generación/carga/cola/pared, `finish_reason`, error, intento, reintentos, cambio de proveedor y motivo de rechazo. **Nunca** la URL, la clave ni el texto. Reintentos: `params.max_retries` (0 por defecto) en una sola capa, solo ante errores de transporte y nunca con credencial rechazada.

### R2.4 Independencia de Nextcloud (§10), a nivel de modelo

`ConexionDocumental` (nombre, URL WebDAV, usuario, referencia de credencial, raíz, plazo): rechaza URL con credenciales embebidas, referencias con forma de secreto y raíces que salen de sí mismas; su `repr` no muestra la URL. La identidad de bóveda y documento sale de la **ruta relativa a la raíz** + hash del contenido, nunca de servidor, URL, raíz o ruta absoluta. `reconciliar` distingue `nuevo`, `sin_cambios`, `modificado` (mismo `document_id`), `borrado` (solo si la bóveda se listó bien y el documento falta) y `no_disponible` (origen caído o bóveda ausente: el inventario se conserva). Cliente WebDAV real y su configuración web: **pendiente (B06–B08)**.

### R2.5 Pruebas

En la máquina de pruebas del Equipo B, venv común (solo lectura), sin red y con el contrato de la rama en `PYTHONPATH`: `python -m pytest integration -q -p no:cacheprovider` → **38 passed, 1 skipped, PYTEST_RC=0** (16,9 s). El omitido es la prueba con pesos reales de e5 (requiere `S9K_E5_DIR`).

Nuevas (pocas, cada una calibrada con una mutación que la pone roja):
- `test_privacidad_multiproveedor.py`: matriz de la política; cliente compatible con OpenAI contra un servidor falso (Bearer, `finish_reason`, `reservado` rechazado sin conexión, carga con la clave bloqueada); sin caída a externos y relevo local trazado; selección por función; credenciales cifradas (dato asociado, clave maestra, permisos); recorte de privacidad en el lookup.
- `test_presupuesto_comprobacion.py`: suma de prellenado + generación con carga aparte, llamada no enviada al agotarse, prellenado estimado que no cabe; comprobación completa (con un motor doble mínimo) en modo real contra un Ollama falso que se corta con código 3 dejando registro sin URL; modo simulado; resultados dentro del repositorio y modo real sin presupuesto rechazados.
- `test_origenes.py`: dos «servidores» (directorios en rutas distintas) dan las mismas bóvedas, documentos, ids de documento y de fragmento; modificación conserva el id; bóveda ausente y origen desmontado no son borrado; validación de la conexión.

**Calibración** (`integration/herramientas/calibrar_mutaciones.py`, sobre una copia temporal; el árbol no se toca): base verde (3/3) y **14/14 mutaciones detectadas** (rc=1 de pytest en cada una; rc de la herramienta = 0). Mutaciones: externos no habilitados, privado sin autorización, reservado a externos, relevo a externos, política antes de conectar, secreto en la carga, recorte del lookup, dato asociado del cifrado, llamada enviada con el presupuesto agotado, carga contada como inferencia, inferencia = total, `num_ctx` ≠ 8192, id dependiente de la raíz, desconexión como borrado. El filtro duplicado de relevo en `construir_proveedores` no cambia el comportamiento (la regla vive en `ProveedorTrazado`) y no se calibra.

### R2.6 Propuestas de contrato (no aplicadas; `contracts/` no se toca)

1. **`EntityCandidate.privacy`** (opcional, por defecto `reservado`): hoy la clase de la candidata y de sus evidencias la guarda B aparte; en el contrato evitaría que otro lookup la pierda. Motivo: §11, la política alcanza al contexto recuperado.
2. **Función en `GenerationRequest`** (`task`/`funcion`, opcional) o un puerto por función en `ProviderSet`: sin ello la selección por función solo puede validarse (un proveedor para las cuatro funciones generativas), no aplicarse.

### R2.7 Pendientes y bloqueos

1. **Ejecución real de B5** con Qwen: pendiente de la ventana de inferencia del organizador (`S9K_OLLAMA_URL` y `--presupuesto-s`). Propuesta: juego mínimo, 1080 s.
2. **`cryptography`** como dependencia directa de B (ya instalada y en el lock común de A como transitiva): **pendiente de autorización**; solo la usa `credenciales.py` y se importa al usarla.
3. **Reintentos:** el puente de A deja los reintentos al proveedor; en B son `params.max_retries` (0 por defecto). Acordar con A que no haya dos capas.
4. Sin pruebas con claves reales de proveedores externos (ni autorización para usarlas); el adaptador compatible con OpenAI solo está probado contra un servidor falso.
5. Cliente WebDAV, web e instalador: B06–B08.

### R2.8 Ejecución real del organizador (`real-01-minimo`) y correcciones de B

El organizador ejecutó el juego mínimo con `--presupuesto-s 1080` y el motor de A `bf44507`: 7 llamadas enviadas, 916,7 s de inferencia, 5 verificaciones rechazadas por presupuesto, código de salida 3. Las correcciones se hicieron **sin llamar a Ollama**.

**Medido en esa ejecución** (sirve para recalibrar la estimación de R2.2):

| Llamada | Tokens entrada | Tokens salida | Prellenado | Generación |
|---|---|---|---|---|
| E, doc. A / doc. B | 830 / 832 | 380 / 495 | 30,4 / 27,8 s | 64,1 / 84,5 s |
| R, doc. A / doc. B | 1412 / 1420 | 688 / 777 | 47,9 / 28,2 s | 121,0 / 139,0 s |
| verificación (3 enviadas) | 1229 / 512 / 2228 | 618 / 153 / 576 | 42,6 / 11,7 / 79,9 s | 107,4 / 24,9 / 107,2 s |

- Prellenado real ≈ 28 tok/s (no 12) y generación ≈ 5,7 tok/s: **el coste lo domina la salida** (≈70 % del tiempo), no la entrada. El rechazo previo con 12 tok/s es conservador; `--prellenado-tok-s` permite ajustarlo.
- Entrada fija medida (entrada − texto − contexto, en proporción a los tokens reales): pasada E ≈ 570 tokens y pasada R ≈ 1 175 tokens por llamada, con ≈3,2 caracteres por token.
- Tras el primer rechazo, el presupuesto queda agotado para el resto de la ejecución (incluida la verificación de 840 caracteres que habría cabido): es deliberado para no dejar verificaciones sueltas; el trabajo queda continuable.

**Defectos de B corregidos:**

1. **El rechazo por presupuesto llegaba al motor como un error genérico y la fase se veía completa.** `PresupuestoAgotado` lleva ahora `codigo="presupuesto_agotado"`, `retryable=True` y la `estimacion` que lo provocó: es distinguible por tipo y atributos. Además, como el estado del trabajo lo decide quien orquesta, B ya no copia el `outcome` del motor: `estado_de_fase` deja **`parcial_continuable`** toda fase con alguna llamada rechazada por presupuesto (con sus fragmentos en `reintentar`), no empieza fases nuevas con el presupuesto agotado (`no_iniciada`) y anota como `defectos_del_motor` un lote «completo» o una incidencia no reintentable causados por ese rechazo. El resumen lleva `estado_trabajo` y `reintentar` globales. **Pendiente de A:** `verification.py` captura cualquier excepción del proveedor como `verificacion_error_proveedor` con `retryable=False`; debería propagar `retryable`/`codigo` de la excepción (o no capturar `PresupuestoAgotado`) para que el propio lote no sea completo.
2. **La traza no distinguía pasada E, pasada R y verificación.** Cada llamada lleva ahora `tarea` (`pasada_E`, `pasada_R`, `verificacion_soporte`, `verificacion_identidad`) además de la `funcion` del puerto. `GenerationRequest` no tiene campo para ello (ni `params`), así que la tarea se marca con una variable de contexto (`con_tarea`), que la comprobación pone al envolver `ejecutar_pasada` y `verificar` del motor; si un día la petición trae `task`, prevalece. **Propuesta de contrato:** `GenerationRequest.task: str | None` (MINOR); sin ella, en producción solo se ve la función del puerto.
3. **`stanza_s` = 0.** El motor `bf44507` usa `analizar_ventana` y la observación solo envolvía `analizar`. Ahora se envuelven las dos (`analizar_ventana` solo si el analizador real la tiene, para no cambiar el camino del motor) y se separan **carga** (delta de `carga_segundos` del analizador) y **análisis**: `tiempos.stanza_s`, `stanza_carga_s`, `stanza_analisis_s` y `etapa_stanza_ventana.jsonl`.
4. **Llamadas rechazadas con tokens 0 y sin motivo.** Cada rechazo registra `estado="rechazada_por_presupuesto"`, `rechazo` con el texto y `estimacion` (caracteres, tokens estimados, prellenado estimado, restante, consumido, tope y supuestos). `tokens_entrada` sigue a 0 porque no se envió nada.
5. **Resumen:** `llamadas_por_funcion`, `llamadas_por_tarea` (enviadas y rechazadas) y `entrada_fija_estimada` por tarea (caracteres fijos medios, tokens por caracteres/3 y tokens en proporción a los reales).

Prueba nueva: la comprobación completa con un motor doble que **reproduce el comportamiento de A** (verificación que captura el error y cierra el lote como completo), contra un Ollama falso: fase 1 `parcial_continuable` con dos defectos del motor, fase 2 `no_iniciada`, `reintentar` = todos los fragmentos, tareas `pasada_E`/`pasada_R`/`verificacion_soporte`, estimación del rechazo, carga y análisis de Stanza separados, entrada fija por pasada. Mutaciones nuevas: C1 (fase con rechazos tratada como completa) y C2 (rechazo no reintentable).

Verificación de estas correcciones (sin Ollama): `python -m pytest integration -q -p no:cacheprovider` → **38 passed, 1 skipped, PYTEST_RC=0**; calibración → base verde y **16/16 mutaciones detectadas** (`CAL_RC=0`). Ejecución simulada con el motor real de A `bf44507`, Stanza con correferencia y e5 (`sim-minimo-bf44507`, rc=0): Stanza 28,7 s = carga 15,2 s + análisis 13,5 s; tareas registradas `pasada_E`, `pasada_R` y `verificacion_soporte` (2 de cada).

## Ronda 3: OCR

**Orden del propietario (20-12-2026):** el OCR es requisito y está autorizado desde el principio; Tesseract está instalado en la máquina de pruebas. Debe funcionar con PDF con texto, escaneado y mixto, e imágenes con texto. Tiene que conservar la página, la posición y la procedencia, y el texto tiene que llegar al motor. Solo se aplaza la interpretación semántica de imágenes y dibujos con un modelo de visión: **esto lee texto; no describe imágenes**.

**Base:** `equipo-b/integracion@bfe7da3`. Commit en el clon de la máquina de pruebas del Equipo B, sin push. **Motor de A:** `origin/equipo-a/motor@56ec1f0`, el último exportado (el `4647021` de GitHub no lo está; ver pendientes). **Sin Ollama.** Toda ejecución pesada se hizo bajo el cerrojo compartido. **Sin dependencias Python nuevas:** `pypdf` ya estaba en el lock; Tesseract 5.5.0 (spa/fra/eng) y poppler-utils (`pdftoppm`, `pdftotext`) son paquetes del sistema ya instalados y se usan por `subprocess`. Sin Pillow.

### R3.1 Qué se ha hecho

| Pieza | Fichero | Qué hace |
|---|---|---|
| Clasificación por página | `s9k_integracion/paginas_pdf.py` | Criterio medible: caracteres no blancos de texto nativo, cobertura de imagen y **cajas** de cada imagen (recorrido del flujo de contenido con CTM, Form XObjects y `/Rotate`). Tipos: **escaneada** (< 16 caracteres nativos; o texto residual ≤ 200 sobre imagen ≥ 0,9 con sello ≤ 30, o ≥ 0,5 con texto solo en pie o cabecera), **mixta** (texto nativo + imagen ≥ 4 % de la página, hasta 8 regiones; una imagen ≥ 85 % bajo más de 200 caracteres nativos es un **fondo** y no se lee) y **texto** |
| No duplicación | `paginas_pdf.ocr_nuevo` | Una línea OCR se descarta si ≥ 50 % de su caja cae sobre palabras nativas (`pdftotext -bbox`) **o** si es, entera, una línea nativa con erratas (similitud ≥ 0,85; nunca subcadena) |
| OCR | `s9k_integracion/ocr.py` | `pdftoppm` dibuja **una página** (o solo la región con `-x -y -W -H`) a 300 ppp, con un tope de 4200 px en el lado largo; Tesseract la lee en **TSV** con `--psm 3`, idiomas configurables (`es`→`spa`, `fr`→`fra`, `en`→`eng`) y `OMP_THREAD_LIMIT=1`. Las palabras se agrupan en **líneas con caja (normalizada sobre la página) y confianza**, y los párrafos se separan por línea en blanco. Suelo de confianza por línea: 0,4 (0,7 en las regiones de imagen de páginas mixtas y en la relectura de texto disperso). Una imagen con < 20 palabras fiables se relee con `--psm 11`. Diagnósticos distintos para «sin texto» (`OCR_NO_TEXT_DETECTED`) y para un fallo (`OCR_FALLIDO`, `OCR_TIEMPO_AGOTADO`, `OCR_PAGINA_NO_RASTERIZABLE`, `OCR_FUERA_DE_PLAZO`) |
| Recursos | `ocr.leer_paginas_pdf`, `ConfigOcr` | Página a página, con 1–4 procesos en paralelo (2 por defecto). Plazo por página (180 s) y plazo total opcional: lo que no se empieza queda `OCR_FUERA_DE_PLAZO`, continuable. **Reanudación por página:** cada página terminada se guarda (escritura atómica) bajo una clave de hash de fuente y configuración. `pypdf` lee el fichero de forma perezosa y nunca se dibuja el PDF entero |
| Lectura | `documentos.py` | `leer_pdf` (bytes o ruta) e `leer_imagen` (PNG, JPG, TIFF multipágina, BMP, WebP). Por defecto, `ocr="auto"`: Tesseract si está instalado; si no, las páginas que lo necesitan quedan en `paginas_sin_texto`, nunca como procesadas, y una imagen sin motor da `ocr_no_disponible`. Cada línea OCR es un `TramoPagina` con página, caja, confianza y región. `informe_paginas` guarda por página el tipo, el motivo, el diagnóstico, los segundos, la confianza y las líneas descartadas o repetidas |
| SourceChunk | `fragmentacion.py` | Un fragmento **no mezcla** texto nativo y OCR: se corta en el cambio de modalidad. El fragmento OCR declara `source_kind=ocr` y `ocr` (motor, versión, idiomas y confianza media ponderada por caracteres), y lleva una `VisualRegion(origin=ocr)` por línea con su página, su `bbox` y `extracted_text` igual al texto exacto del fragmento. El `offset_map` enlaza cada línea con su `region_id`, así que cualquier tramo de evidencia se localiza en página y caja. `chunking_version` pasa a `b-parrafos-ocr-v1` solo en documentos con OCR; los demás no cambian (`b-parrafos-v1`, mismos ids) |
| Comprobación B5 | `comprobacion.py` | `--ocr-idiomas` (por defecto `--idioma`), `--ocr-procesos`, `--ocr-reanudacion` y `--sin-ocr`. El manifiesto registra el motor OCR y, por documento, las modalidades, los tipos de página y las páginas sin texto o fallidas |
| Herramientas | `herramientas/medir_ocr.py`, `herramientas/verificar_anclaje_ocr.py` | Medición por documento (tiempo, RSS, confianza, CER) y verificación del anclaje de un resultado B5. Solo escriben cifras |

**Reutilizado de la V3** (copiado y adaptado, citado en cada módulo): de `legacy/v3/data-engine/app/knowledge_v3/multimodal/providers/tesseract.py@v3-archivada`, la lectura TSV, las cajas normalizadas, la agrupación en líneas, los diagnósticos y `OMP_THREAD_LIMIT`. De `.../providers/rasterizer.py@v3-archivada`, `pdftoppm -gray -hide-annotations`, el plazo por página y el borrado de la imagen tras leerla. De `.../providers/_proceso.py@v3-archivada`, la ejecución sin shell, con plazo y en el mismo grupo. De `.../adapters/pdf.py@v3-archivada`, la cobertura de imagen, `texto_solo_en_los_bordes`, los umbrales y `linea_repetida`. De `knowledge_v3/ocr_config.py@v3-archivada`, la tabla de idiomas. Diferencias con la V3: no se usa Pillow, se usan cajas de imagen en lugar de solo el área, la página mixta se lee (en la V3, la lámina ilustrada no pasaba por OCR), hay no duplicación geométrica y la paralelización y la reanudación son por página. `ocr_lane.py` y `ingest_v3.py` no se reutilizan porque medían un OCR sobre texto gold renderizado y eran orquestación de la V3. Las medidas de `b1-ocr-vm105.json` eran sobre ese texto renderizado y no son comparables.

### R3.2 Mediciones reales

Medido en la máquina de pruebas (6 vCPU / 8 GB) con `herramientas/medir_ocr.py`, un proceso por documento y bajo el cerrojo. Documentos del corpus propio de B, ninguno del reservado. RSS «hijo» = el mayor proceso de Tesseract o `pdftoppm`, uno por proceso en paralelo.

| Documento | Tipo | Páginas (tipos) | Págs. OCR | Tiempo total | s/pág. OCR media / máx. | RSS hijo / propio | Confianza media (palabras) |
|---|---|---|---|---|---|---|---|
| Crónica de Jaime I (Muret), escaneo real 300 ppp | PDF escaneado | 2 (2 esc.) | 2 | 10,8 s con 2 proc.; 20,7 s con 1 | 10,5 / 10,7 | 121 / 50 MiB | 0,929 (867) |
| JPEG original de la página 1 de ese escaneo (2254×3568) | imagen | 1 | 1 | 3,2 s | 3,2 | 120 / 34 MiB | 0,920 (393) |
| Mapa de Molins, JPEG (5264×3948) | imagen (mapa) | 1 | 1 | 8,1 s (incluye relectura con psm 11) | 8,1 | 362 / 35 MiB | 0,808 (76; 311 líneas descartadas por confianza) |
| Mixto **construido** con `pdfunite`: PDF con texto de 2 p. + el escaneo de 2 p. | PDF mixto por páginas | 4 (2 texto, 2 esc.) | 2 | 10,9 s | 10,5 / 10,7 | 121 / 50 MiB | 0,929 (867) |
| Trudvang, manual del jugador, p. 1-12 (extracto real) | PDF mixto real | 12 (6 mixtas, 4 esc., 2 texto) | 10 | 29,4 s | 5,4 / 11,5 | 125 / 74 MiB | 0,965 (226) |
| Trudvang completo (254 p.), 4 procesos | PDF mixto real | 254 (72 mixtas, 19 esc., 163 texto) | 91 | 156,6 s | 6,1 / 19,6 | 125 / 99 MiB (≈1,4 GiB usados en la máquina durante la tanda) | 0,932 (2515) |

- **Fragmentos:** escaneado → 4 OCR (75 regiones, todas con página y caja). Mixto construido → 3 `pdf_text` + 4 `ocr`, sin fragmentos mezclados. Trudvang 1-12 → 13 `pdf_text` + 1 `ocr`. Trudvang completo → 571 `pdf_text` + 9 `ocr`.
- **No duplicación medida:** en Trudvang 1-12 se descartaron 24 líneas OCR que repetían texto nativo (22 en una página con texto impreso sobre una lámina) y 5 de baja confianza. En el libro completo, 514 repetidas y 106 descartadas. Las páginas 2 y 4 (láminas sin texto) se leyeron y dieron `OCR_NO_TEXT_DETECTED`, lo que no cuenta como fallo. Ninguna página falló.
- **El libro completo se midió antes de añadir el suelo de 0,4 en páginas escaneadas y la relectura dispersa de imágenes** (que solo afecta a imágenes). El resto de las filas es de la versión final. En el escaneo, el suelo de 0,4 no descartó ninguna línea.

**CER aproximado.** Las páginas con texto nativo se rasterizan a 300 ppp, se pasan por OCR y se comparan con su propio texto nativo (normalizado: NFC, espacios y guiones de corte). El CER es sensible al orden de lectura; el recall de palabras no.

| Página | Caracteres de referencia | CER | Recall de palabras | Confianza |
|---|---|---|---|---|
| PDF generado de calibración (1 columna), p. 1 y 2 | 3772 + 475 | 0,000 | 1,000 | 0,963 |
| Trudvang p. 9 (texto real) | 2989 | 0,049 | 0,998 | 0,956 |
| Trudvang p. 12 (dos columnas) | 3239 | 0,394 | 0,984 | 0,959 |
| V20 Básica (hoja de personaje: formulario con campos) | 1634 | 0,811 | 0,512 | 0,802 |

Lectura: en texto corrido el OCR es casi exacto. El CER de 0,39 de la p. 12 se debe al orden de lectura, porque el texto nativo y el OCR recorren las columnas de forma distinta, y el recall de palabras es 0,98. **Un formulario o una hoja de personaje no se lee bien** (recall 0,51). No hay CER del escaneo real porque no tengo transcripción de referencia: la confianza media es 0,93, y en la página 1 se ven erratas reales del tipo «CAÍTULO VIL» o «yerificar».

### R3.3 Recorrido hasta el motor (B5 `--simulado`, sin Ollama)

`python -m s9k_integracion.comprobacion --boveda comprobacion-b5 --documento documentos/cronica-de-jaime-i-escaneado.pdf=<escaneo> --idioma es --privacidad publico --simulado --registrar todas`, con el motor de A `56ec1f0` (`S9K_ENGINE_SRC`), Stanza con correferencia (caché local de modelos) y e5 local.

- El PDF escaneado da **4 `SourceChunk` OCR**: páginas 1-2, `ocr.engine=tesseract 5.5.0`, `languages=[spa]`, confianza por fragmento de 0,92 a 0,94 y regiones con `bbox`. El contrato los valida al construirlos.
- El motor real de A los procesó con Stanza (carga 17,7 s; análisis 149,6 s para 4784 caracteres; el OCR del documento tardó 10,8 s): `outcome=completo_sin_hechos` (el proveedor simulado nunca respalda nada), sin incidencias y `codigo_salida=0`. Pasada E: 4 llamadas; pasada R: 4; verificación de soporte: 11.
- **Anclaje** (`herramientas/verificar_anclaje_ocr.py`, rc=0): 20/20 evidencias y 195/195 menciones son **literales del texto OCR**. La `page` que pone el motor coincide con el `offset_map` en 20/20, y las 20 evidencias y las 195 menciones se localizan en la caja de su línea. Ejemplo: evidencia de la página 2 que abarca 4 líneas, con la primera caja en `x=0,173 y=0,108 w=0,709 h=0,018`.
- Una primera ejecución sin la caché de modelos de Hugging Face dio `degradacion_linguistica (correferencia_no_disponible:OSError)` en los 4 fragmentos. Era configuración de la ejecución, no un defecto del OCR. Con la caché: sin incidencias.

### R3.4 Pruebas

`integration/tests/test_ocr.py` tiene 8 pruebas. Seis son de **lógica pura sin Tesseract**: usan un motor OCR doble sobre PDF escritos a mano, con una imagen XObject de verdad que `pypdf` mide.

- clasificación escaneada, texto, mixta, fondo y viñeta;
- proyección de cajas TSV de una región a la página, con los filtros de alfanuméricos y confianza;
- no duplicación geométrica y textual;
- PDF de texto + escaneado: página, caja, `region_id` en el `offset_map`, texto de región igual al del fragmento, y fragmentos sin mezclar;
- PDF mixto: solo se pide la región de la lámina, con su caja exacta, y no se duplica;
- sin motor, la página queda pendiente.

Dos se omiten si no hay `tesseract`/`pdftoppm`, como en el CI: un **escaneo real** construido en la prueba (página rasterizada por `pdftoppm` incrustada como imagen gris), leído como PDF y como PNG, con el texto y la caja de la línea comprobados; y la **reanudación** por página con 2 procesos.

Ejecutado en la máquina de pruebas, desde la raíz y con el contrato en `PYTHONPATH`:

- `python -m pytest integration -q -p no:cacheprovider` → **46 passed, 1 skipped, PYTEST_RC=0** (62 s). La omitida es la prueba con pesos e5 (`S9K_E5_DIR`).
- Sin Tesseract en el `PATH` (como en el CI): `test_ocr.py` → **6 passed, 2 skipped, PYTEST_RC=0**.
- **Calibración** (`herramientas/calibrar_mutaciones.py`): base verde y **29/29 mutaciones detectadas** (`CAL_RC=0`): las 16 anteriores y 13 nuevas de OCR. O1, escaneada no detectada; O2, mixta no detectada; O3, fondo tratado como lámina; O4, línea sin página; O5, caja sin proyectar a la página; O6, eje y invertido; O7, mixta duplicando lo nativo; O8, sin no duplicación geométrica; O9, sin no duplicación textual; O10, fragmento que mezcla modalidades; O11, `offset_map` sin `region_id`; O12, sin suelo de confianza; O13, reanudación rota. De O1 a O12 las detectan pruebas sin Tesseract. O13 solo la detecta la prueba con Tesseract (en el CI se omitiría).

### R3.5 Pendientes y propuestas

1. **Para A:** el lote del motor deja `Evidence.region_id`/`bbox` y `Mention.region_id` a `null`, aunque el dato está en `chunk.offset_map` y `visual_regions`. B lo localiza con la herramienta, pero el `KnowledgeBatch` debería llevarlo (rellenarlo desde el `offset_map` del tramo de la evidencia).
2. **Propuesta de contrato (MINOR, no aplicada):** `VisualRegion.confidence: float | None` (0-1). Hoy la confianza por línea solo llega agregada en `OcrInfo.mean_confidence` por fragmento, y la revisión no puede señalar la línea dudosa. Motivo: procedencia y revisión. Alternativa: dejarla solo en el informe de B. Riesgo: ninguno (opcional).
3. **Motor `4647021`:** no está exportado en la máquina de pruebas. El recorrido se hizo con `56ec1f0` (antecesor directo, sin la ronda 3 de A). Para repetirlo hay que exportar `4647021` y relanzar la misma orden (≈3 min).
4. **Escaneado del reservado:** no consultado (AGENTS §3). Lo mide quien corresponda en H1 con esta misma ruta (`leer_fuente` con `ocr="auto"`).
5. **Límites medidos:** los formularios dan recall de 0,51; en los mapas solo se leen rótulos sueltos (76 palabras fiables), y entender el mapa es visión, que está aplazada; en páginas a varias columnas el orden de lectura del OCR puede no ser el del texto nativo. La unión de palabras cortadas con guion (`join_wrapped_lines`, misma longitud) desplaza dos caracteres entre las regiones de dos líneas consecutivas, así que una palabra cortada se localiza en ambas cajas. Las páginas con `/Rotate` están cubiertas en la proyección de cajas, pero no hay un PDF girado real en las pruebas.
6. **Coste:** unos 10 s por página escaneada a 300 ppp con un proceso y unos 125 MiB por proceso. Con 4 procesos, el libro de 254 páginas tarda 2,6 min. El cuello de botella del recorrido es Stanza (150 s para 4,8 mil caracteres), no el OCR.
7. CER del escaneo real pendiente de una transcripción de referencia.

## Ronda 4: orden de lectura a varias columnas, proveedores y credenciales

**Orden del propietario (20-12-2026):** el error del 39 % en documentos a dos columnas debía investigarse y corregirse, sobre todo el orden de lectura, porque muchos manuales de rol usan varias columnas. Se reutilizan las herramientas que ya había, sin dependencias nuevas. Además: `cryptography` queda autorizada como dependencia directa; se conserva el sistema multiproveedor de la V3 con NVIDIA configurable desde la web, pero **nunca** en las evaluaciones locales (Qwen local), y el reservado nunca sale; y la traza registra lo que devuelve Ollama.

**Base:** `equipo-b/integracion@97e248dd` (incluye `integrado`/`main 80d4d56`). Commit en el clon de la máquina de pruebas del Equipo B, sin push. **Sin Ollama ni proveedores externos.** Las tandas pesadas se hicieron bajo el cerrojo compartido. **Sin dependencias nuevas:** `pdftotext -bbox-layout` es de poppler-utils, que ya estaba instalado.

### R4.1 Causa del «39 %» (medida)

Era un problema de **orden**, no de reconocimiento: el recall de palabras de esa página era 0,98. Y además la página 12 de Trudvang tiene **tres** columnas, no dos. Había dos órdenes distintos, y ninguno era el de lectura:

- **Texto nativo (`pypdf.extract_text`):** sigue el orden del flujo de contenido del PDF. En los manuales maquetados ese orden mezcla columnas, recuadros y cabeceras. Contra una referencia independiente (`pdftotext` de poppler, con su propio análisis de orden de lectura), la tau de Kendall de pypdf es 0,50 en la p. 12, −0,07 en la p. 152, −0,18 en la p. 110 y −0,27 en la p. 95.
- **OCR (Tesseract):** con `--psm 3` el orden de bloques es razonable (tau 0,83 en la p. 12), pero no coincide con el de pypdf. **`--psm 1` da exactamente lo mismo que `--psm 3`**, y `--psm 4` y `--psm 6` son peores: suponen una sola columna, juntan renglones de columnas distintas en la misma línea y ya no hay orden que los arregle. En la p. 12, el CER frente a la referencia es 0,61 con psm 4 y 0,60 con psm 6, contra 0,45 con psm 3. Se mantiene `--psm 3`.

Así que el 39 % comparaba dos órdenes malos entre sí.

### R4.2 Qué se ha hecho

| Pieza | Fichero | Qué hace |
|---|---|---|
| Líneas nativas con caja | `s9k_integracion/lineas_pdf.py` | `pdftotext -bbox-layout`, por lotes de 16 páginas. Cada línea nativa llega con su caja normalizada, igual que una línea de Tesseract |
| Orden por columnas | `s9k_integracion/orden_lectura.py` | **Un único algoritmo para el texto nativo y el OCR**, sobre cajas. Corte XY recursivo: (1) un blanco horizontal a todo el ancho de ≥ 2,5 **pasos de línea**, medidos de borde superior a borde superior (no depende de la altura de la caja, que en Tesseract es la de la tinta y en poppler la de la fuente), separa secciones; (2) **medianiles** en la proyección de x, buscados de menos a más cubiertos, con hasta un 15 % de líneas que los crucen; ganan los **limpios**; (3) si no hay ninguno limpio, se parte por el mayor blanco horizontal que destaque; (4) si tampoco, las líneas que cruzan parten la región en bandas. **Tabla:** renglones alineados entre columnas, todas las columnas con celdas cortas (mediana < 25 caracteres), llenado < 0,7 y ≤ 30 filas. Entonces se lee por filas; si no, por columnas, porque leer un texto por filas lo mezcla y es mucho peor que leer una tabla por columnas. **Cabeceras y pies:** línea en la franja del 8 % superior o inferior que es un número de página o que se repite (sin cifras) en ≥ 3 páginas. Salen del texto y se cuentan en el informe |
| Lectura | `documentos.py` | `leer_pdf` en dos pasadas: recoge las líneas nativas y OCR de cada página; detecta las cabeceras y pies del documento; ordena cada página. La no duplicación usa las cajas nativas ya leídas. `leer_imagen` también ordena. Cada línea es un `TramoPagina` con página y caja (y confianza si es OCR). `informe_paginas` registra `columnas`, `tablas` y `cabeceras_pies` (y sus equivalentes `_ocr`). Sin `pdftotext`, el texto nativo sigue siendo el de pypdf, y `orden_por_columnas=False` reproduce el comportamiento anterior |
| Medición | `herramientas/medir_orden.py` | Por página, frente a la referencia de poppler: CER, recall, tau de Kendall sobre las palabras únicas y **guiones**, la fracción de palabras cortadas con guion que continúan en la línea siguiente, una medida que no necesita referencia. Mide también la cifra de la ronda 3: el CER del OCR contra el texto nativo del mismo lector |

### R4.3 Resultados (antes → después)

Páginas reales del corpus no reservado; el OCR es de la página dibujada a 300 ppp, como en la ronda 3. Hay dos medidas:

- **«OCR contra nativo»** es la cifra del 39 %: el CER entre las dos lecturas que hace el lector de la misma página.
- **«contra poppler»** es el CER y la tau frente a una referencia independiente. Esa referencia **no es un gold**: en las páginas con recuadros o láminas, poppler a veces lee el título de una sección y salta a otra columna (comprobado al leer la p. 21). Por eso se da también la medida de guiones, que no depende de ninguna referencia.

| Página (tipo) | OCR contra nativo | Nativo contra poppler: CER / tau | OCR contra poppler: CER / tau | Guiones (nativo después) |
|---|---|---|---|---|
| Trudvang p. 9 (3 col.) | 0,047 → **0,029** | 0,022 → 0,003 / 1,00 → 1,00 | 0,032 → 0,028 / 1,00 → 1,00 | 1,00 |
| **Trudvang p. 12 (3 col., la del 39 %)** | **0,401 → 0,028** | 0,494 → 0,222 / 0,50 → **1,00** | 0,449 → 0,247 / 0,83 → **1,00** | 1,00 |
| Trudvang p. 21 (3 col.) | 0,717 → **0,001** | 0,379 → 0,279 / 0,28 → 0,73 | 0,492 → 0,279 / 0,54 → 0,73 | 1,00 |
| Trudvang p. 86 (5 col.) | 0,442 → **0,009** | 0,439 → 0,028 / 0,51 → 0,82 | 0,032 → 0,033 / 0,87 → 0,84 | — |
| Trudvang p. 110 (3 col., pie) | 0,533 → **0,040** | 0,669 → 0,342 / −0,18 → 0,87 | 0,334 → 0,337 / 0,86 → 0,85 | 1,00 |
| Trudvang p. 134 (3 col. + tabla) | 0,776 → **0,081** | 0,366 → 0,640 / 0,66 → 0,21 (*) | 0,634 → 0,625 / 0,19 → 0,25 | 1,00 |
| Trudvang p. 152 (2 col. + tabla ancha) | 0,537 → **0,014** | 0,636 → 0,369 / −0,07 → 0,78 | 0,378 → 0,375 / 0,78 → 0,77 | 1,00 |
| Trudvang p. 248 (4 col.) | 0,468 → 0,468 (**reconocimiento**: recall 0,83, letra pequeña) | 0,044 → 0,002 / 0,95 → 1,00 | 0,467 → 0,467 | — |
| Trudvang p. 40 (texto + tablas) | 0,644 → **0,162** | 0,509 → 0,123 / 0,07 → 1,00 | 0,224 → 0,056 / 0,91 → 1,00 | 1,00 |
| Trudvang p. 95 (3 col. + tabla) | 0,520 → **0,040** | 0,636 → 0,318 / −0,27 → 0,97 | 0,300 → 0,300 / 0,97 → 0,97 | 1,00 |
| V20 p. 5 (2 col., cabecera y pie) | 0,016 → **0,008** | 0,008 → **0,000** / 1,00 → 1,00 | 0,008 → 0,008 / 1,00 → 1,00 | 1,00 |
| V20 p. 258 (1-2 col. + tabla) | 0,125 → **0,037** | 0,061 → 0,055 / 0,99 → 0,99 | 0,125 → 0,057 / 0,84 → 0,99 | 1,00 |
| V20 p. 96 (2 col. + recuadro) | 0,036 → **0,018** | 0,551 → 0,539 / 0,66 → 0,65 (*) | 0,541 → 0,541 / 0,65 → 0,65 | 1,00 |
| V20 p. 490 (índice a 3 col.) | 0,013 → 0,013 | 0,000 → 0,000 / 1,00 → 1,00 | 0,013 → 0,013 / 1,00 → 1,00 | — |
| Hoja de juego (formulario) | 0,536 → **0,783 (peor)** | 0,814 → 0,732 / 0,24 → 0,33 | 0,689 → 0,706 / 0,47 → 0,57 | — |
| V20 Básica (formulario con campos) | 0,804 → 0,760 | 0,727 → 0,707 / 0,23 → 0,48 | 0,744 → 0,734 / 0,60 → 0,60 | — |

(*) En las p. 134 y 96 nuestro orden y el de poppler difieren a propósito. En la p. 134, nosotros leemos el conjuro de las columnas 1 y 2 (texto y tabla de mejoras) y después el de la columna 3; poppler empieza por la columna 3. En los dos casos, todas las palabras cortadas con guion continúan bien (guiones = 1,00), y nativo y OCR coinciden entre sí (0,081 y 0,018).

**Otros tipos de documento**, de extremo a extremo con `leer_pdf`/`leer_imagen` y Tesseract real:

| Documento | Tipo | Resultado |
|---|---|---|
| Crónica de Jaime I, escaneo real de 2 p. | PDF escaneado, 1 columna | Texto **idéntico** al de antes (diferencia 0,000), 75 líneas con página y caja, 10,7 s |
| Mixto construido (2 p. de texto + 2 escaneadas) | PDF mixto | Texto idéntico al de antes, 10,5 s |
| Trudvang p. 1-12 | PDF mixto real | Columnas detectadas por página (1, 2 o 3), 3 pies retirados, 28,1 s (antes 28,3 s); el texto cambia un 5 % en los primeros 6000 caracteres, por el orden |
| Trudvang p. 12 dibujada a 300 ppp | imagen PNG | 3 columnas, 91 líneas con caja; CER frente a poppler 0,248 (= el OCR de la página PDF, coherente) |

**Recuento en los manuales** (solo texto nativo, 13 s para 254 + 495 páginas; número máximo de columnas de cada página): en Trudvang, 36 páginas de 1 columna, 35 de 2, 176 de 3 y 7 de 4 o más; 75 páginas con alguna tabla y 238 cabeceras o pies retirados (8 firmas repetidas). En V20, 46, 430 y 19 páginas de 1, 2 y 3 columnas; 41 páginas con tabla y 988 cabeceras o pies retirados (15 firmas).

**Lectura de los resultados.** El orden de lectura entre el texto nativo y el OCR de una misma página **pasa a coincidir**: el CER entre las dos lecturas baja de 0,40-0,78 a 0,001-0,08 en las páginas a varias columnas. Las excepciones son la p. 40, con 0,16 por las tablas, y la p. 248, donde el problema es de reconocimiento. Frente a la referencia independiente, el texto nativo mejora mucho (tau de −0,27 a 0,97 en la p. 95). El OCR ya era razonable con psm 3 y mejora sobre todo en la p. 12 (tau 1,00). En **una columna y en los escaneos de una columna no cambia nada**: la diferencia es 0,000. Los **formularios siguen mal** y el de la hoja de juego empeora en la comparación entre nativo y OCR: un formulario no tiene orden de lectura de párrafos, y lo que le falta es leer campos y etiquetas, no columnas.

### R4.4 Proveedores, credenciales y traza

- **Modo evaluación** (`PoliticaSalida.modo_evaluacion`): con él, ningún externo recibe nada, aunque esté habilitado, autorizado para privados y configurado como preferente (motivo `modo_evaluacion_solo_local`). Además `construir_proveedores` ni siquiera lo instancia. **La comprobación B5 lo usa siempre.** El reservado sigue sin salir nunca (P3) y, sin habilitación en el despliegue, no sale nada (P1).
- **Configuración de la V3** (`s9k_integracion/importacion_v3.py`, adaptado de `semilla_de_entorno` y `nvidia_config` de la V3): lee `providers.env`/`nvidia.env` (`KEY=VALUE`, `export`, comillas) y genera un `ollama-v3` local y un `nvidia-v3` `openai_compatible`. El de NVIDIA se importa **siempre deshabilitado** (aunque la V3 dijera `S9K_NVIDIA_ENABLED=true`) y **sin datos privados**, porque `S9K_EXTERNAL_AI_ALLOW_PRIVATE_CONTENT` se ignora: lo decide el despliegue. Se habilita desde la web. Conserva el endpoint validado, los modelos de revisión y adjudicador, los plazos, los reintentos y la concurrencia. **La clave** va cifrada (AES-GCM) al `AlmacenCredenciales`; la configuración solo lleva `secret_ref`, y el resumen y el `repr` solo dan nombres de clave.
- **`credenciales.py` frente a la V3:** ya usaba el mismo esquema (HKDF-SHA256 con la misma sal e `info`, AES-GCM, prefijo `v1.`, clave maestra por `S9K_PROVIDERS_MASTER_KEY`/`_FILE`). Diferencia deliberada: el dato asociado es la referencia del secreto y no el id del proveedor. No se añade la lectura de la credencial desde una variable de entorno en claro de la V3: la importación la lleva al almacén cifrado.
- **`cryptography`** pasa a ser dependencia directa autorizada en `integration/requirements.txt`, con sus dependencias en versión exacta.
- **Traza de Ollama:** cada `RegistroLlamada` guarda `ollama` con lo que devuelve Ollama: `prompt_eval_count`, `eval_count`, `prompt_eval_duration`, `eval_duration`, `load_duration` y `total_duration`. Sirve para medir la caché de prompt.

### R4.5 Pruebas

- `tests/test_orden_lectura.py` (13): 2 y 3 columnas con títulos que cruzan y viñetas al borde, el mismo orden con cajas de fuente y de tinta, secciones apiladas, una tabla interna de una columna, columnas sobre una tabla ancha que ocupa el medianil, medianil ancho que no es tabla, tabla por filas, índice que no es tabla, cabeceras y pies repetidos, tau, y de extremo a extremo un PDF cuyo flujo va **fila a fila** (con `pdftotext`; se omite sin él) y un OCR a dos columnas con motor doble.
- `tests/test_proveedores_evaluacion.py` (7): importación de la V3 sin valores y deshabilitada; por defecto ningún externo recibe nada; el modo evaluación fuerza el local aunque todo lo demás lo permita; el reservado nunca sale aunque el externo sea preferente; un externo sin endpoint ni habilitar no se elige; la comprobación B5 es una evaluación local; y la traza guarda lo que devuelve Ollama (Ollama falso).
- `python -m pytest integration -q -p no:cacheprovider` → **66 passed, 1 skipped, PYTEST_RC=0**. Sin `tesseract`/`pdftotext` en el `PATH` (como en el CI), las tres suites nuevas o tocadas dan **25 passed, 3 skipped, rc=0**.
- **Calibración:** **49/49 mutaciones detectadas, CAL_RC=0**: las 29 anteriores, R1-R13 del orden de lectura y V1-V7 de proveedores y traza. Durante la calibración apareció una rama muerta en la búsqueda de medianiles (su mutación no la detectaba nada). Se eliminó y se comprobó que el orden medido no cambia.

### R4.6 Lock común (cryptography)

El lock común de A (`engine/requirements.lock`, en el árbol exportado del motor) **ya contiene** estas líneas y el venv de la máquina de pruebas **ya las tiene instaladas** (comprobado: 51.0.1, 2.1.1, 3.12). No hay que instalar nada; esta rama no tiene `engine/` y no se ha tocado:

```
cffi==2.1.1
cryptography==51.0.1
pycparser==3.12
```

### R4.7 Pendientes

1. **Formularios** (hojas de personaje): el orden por columnas no los arregla, y en la hoja de juego el acuerdo entre nativo y OCR empeora. Hay que leerlos como pares etiqueta-campo (y los AcroForm, por sus campos). Es otra tarea.
2. **Cambia el texto extraído de los PDF a varias columnas** y, con él, los ids de sus fragmentos respecto a ingestas anteriores. `chunking_version` no cambia, porque el troceo es el mismo. Si se quiere distinguir, propongo registrar la versión del extractor (`orden-lectura-v1`) en el manifiesto. Queda a decisión del organizador.
3. La referencia independiente de poppler no es un gold. Una medida de orden con un gold de lectura humana la tendría que hacer quien evalúa (B-evaluación), sin el material reservado.
4. Trudvang p. 248: el CER del OCR (0,47, recall 0,83) es de reconocimiento de letra pequeña, no de orden. Si importa, pide 400 ppp en esas páginas.
5. El motor `4647021` de A sigue sin exportar en la máquina de pruebas (igual que en la ronda 3).

## Ronda 5: procedencia del extractor, continuación de trabajos y coordinador de recursos

### R5.1 Procedencia del extractor

`DocumentoLeido.extractor = "orden-lectura-v1"` cuando el texto se ordenó por cajas (PDF con `pdftotext -bbox-layout`, OCR o imagen). Cada `SourceChunk` lo declara en `chunking_version`, por ejemplo `b-parrafos-ocr-v1+orden-lectura-v1`. El texto plano sigue como `b-parrafos-v1`, porque conserva el orden del fichero. El manifiesto de la comprobación registra `extractor` y `chunking_version` por documento. No hace falta cambiar el contrato. Mutación R14.

### R5.2 Continuar un trabajo interrumpido

La caché de respuestas de A vive en el proceso del motor; tras un `kill`, se pierde. B añade:

- **Punto de control** (`--reanudacion DIR`, `RespuestasPersistentes`): guarda en disco cada respuesta terminada (`stop`, no vacía). La clave incluye proveedor, modelo, configuración efectiva, privacidad, límite de salida y SHA-256 de sistema, prompt y esquema. Una continuación con la misma petición la reutiliza sin llamar y sin consumir presupuesto. En la traza aparece como `reutilizada_del_punto_de_control`.
- **Libro del presupuesto** (`--presupuesto-libro`): un único tope compartido por varias ejecuciones. El tope del libro manda y no se reinicia, aunque se pida otro.
- **Diario de llamadas:** se escribe llamada a llamada, así que sobrevive a un `kill -9`.

Ensayo `--simulado`: se interrumpe con `kill -9` tras la 4.ª pasada E y se repite la misma orden. Resultado: 15 llamadas reutilizadas, 18 nuevas y estado `completo`. Mutaciones C3-C6.

### R5.3 Coordinador de recursos del producto (orden del propietario del 20-12, §4)

`s9k_integracion/recursos.py` sustituye `flock pesado.lock` por una cola con reservas de memoria por tipo de tarea. Se usa en procesos en segundo plano (worker) y desde la línea de órdenes (`python -m s9k_integracion.recursos ejecutar --tipo evaluacion -- <orden>`).

**Admisión.** Hacen falta las dos condiciones:

1. Suma de las reservas vivas más la nueva ≤ capacidad de las tareas pesadas.
2. `MemAvailable` − lo que las reservas vivas aún pueden crecer (reserva − RSS actual) − margen ≥ reserva nueva.

Una petición que nunca cabría se rechaza al pedirla (`ReservaImposible`): no espera para siempre ni termina en OOM.

**Cola.** Se atiende por orden de llegada. Se puede adelantar a la primera mientras lleve menos de `max_adelanto_s` (300 s) esperando; después no la adelanta nadie, así que no hay inanición.

**Liberación.** Cada reserva pertenece a procesos concretos (pid + instante de arranque). Si mueren (fallo, `kill -9`, OOM), la reserva y las peticiones en cola se retiran en la siguiente consulta. El envoltorio de línea de órdenes mata a su hijo si él muere (`PR_SET_PDEATHSIG`).

**Estado compartido.** Vive en `S9K_RECURSOS_DIR`, fuera del repositorio, protegido con `fcntl.flock`. Ficheros 0660: el directorio debe ser del grupo común del worker y de los equipos, con setgid.

**Proceso único de modelos** (`servicio_modelos.py`):

- pide la reserva `modelos` y carga una sola vez el motor de A (con Stanza y correferencia dentro) y los embeddings de Sentence Transformers;
- atiende las peticiones de una en una por un socket Unix (subdirectorio 0700);
- se cierra tras `inactividad_s`, o antes (`ceder_s`) si está ocioso y hay en cola una tarea que no cabe mientras él exista;
- la fábrica del producto (`fabrica_producto`) fija `max_caracteres_ventana` = ventana de la reserva y rechaza fragmentos mayores;
- la comprobación B5 respeta `S9K_VENTANA_MAX`, que el envoltorio pone según el tipo.

**Reservas por tipo (MiB).** Las cifras con Stanza son medidas, salvo donde se indica:

| Tipo | Reserva | Ventana | Base |
|---|---:|---:|---|
| modelos / stanza_coref / evaluacion / pruebas_modelos | 4800 | 1200 | pico medido de 4640 con 1118 caracteres y de 4878 con 1712 (motor 5bfbcab, máquina de pruebas de B); A midió unos 5,8 GB con unos 1800 y unos 7,2 GB con unos 3500. **El valor de 1200 → 4800 está por confirmar con una medición.** |
| sentence_transformers | 768 | — | e5-small y torch |
| ocr | 640 | — | Tesseract con 2 procesos |
| ingesta | 256 | — | picos de lectura fuera del proceso de modelos |
| pruebas | 512 | — | suite sin modelos |

**Presupuesto de la máquina (8 GB sin swap; objetivo ≤ 7300 MiB):**

| Partida | MiB | Nota |
|---|---:|---|
| Sistema y servicios base | 600 | medido: 1424 usados en reposo − Neo4j (~750) − visor (~100) |
| Neo4j (`mem_limit`) | **1280 aplicado** | antes 2048; aplicado con heap 640m en la máquina de pruebas, con autorización del propietario del 20-12 (no lo aplicó B) |
| Visor | 128 | uso ~100 |
| Worker (orquestación, sin modelos) | 384 | |
| Tareas pesadas (capacidad del coordinador) | 4908 | una reserva de modelos (4800) a la vez; OCR e ingesta esperan a que el proceso de modelos ceda |
| **Total** | **7300** | quedan 580 hasta 7880 |

*(Escrito antes del cambio de Neo4j; se conserva como registro.)* Con Neo4j a 2048, la capacidad baja a 4140 y la reserva de modelos no cabe. El coordinador la rechaza al pedirla (lo prueba la prueba de «reserva imposible»). Stanza con correferencia y Neo4j a su límite actual no caben juntos en 7,3 GB: hay que reducir el límite de Neo4j o la ventana, o prescindir de la correferencia (decisión de A). **No se ha tocado nada de producción.**

**Límites systemd propuestos para el worker del producto nuevo.** Los de la release V3 instalada no se tocan.

- `s9k-worker.service`: `MemoryHigh=320M`, `MemoryMax=384M` y sin `RLIMIT_AS`. Un límite de espacio de direcciones de 1 GB es incompatible con torch y Stanza, que reservan mucho espacio virtual sin usarlo; el límite real es el del cgroup. Lleva `Environment=S9K_RECURSOS_DIR=/run/s9-knowledge/recursos` (`RuntimeDirectory`, grupo común).
- `s9k-modelos.service` (lo arranca el worker al encolar; se cierra solo por inactividad): `MemoryHigh=4800M` (la reserva), `MemoryMax=5120M` (si algo se escapa, muere este servicio y no la máquina), `OOMScoreAdjust=500` (antes que Neo4j) y `Restart=on-failure`.
- Evaluaciones de los equipos: el envoltorio `recursos ejecutar`. Propuesta pendiente: lanzarlas con `systemd-run --user --scope -p MemoryMax=<reserva>` para que la reserva también se haga cumplir.

**Qué ve y configura la web** (`python -m s9k_integracion.recursos estado` devuelve el JSON):

- Ver: memoria disponible, reservado, capacidad y margen; reservas vivas (tipo, MiB, RSS real y antigüedad); cola (tipo, MiB y espera); tabla de reservas por tipo y presupuesto de la máquina.
- Configurar: margen, `max_adelanto_s`, `inactividad_s` y `ceder_s` del proceso de modelos, y reservas por tipo (con aviso de que exigen medición).
- Propuesto, no implementado: pausar la cola y cancelar una petición en cola.

**Pruebas** (`tests/test_recursos.py`, 12, sin modelos):

- admisión por capacidad y por memoria real, incluido el crecimiento de las reservas vivas;
- espera y entrada automática al liberarse;
- liberación si el bloque falla y espera máxima;
- liberación al morir el proceso dueño (proceso real con `kill -9`) y petición en cola de un proceso muerto;
- ausencia de inanición;
- reserva imposible;
- coherencia del presupuesto;
- envoltorio de línea de órdenes matado con `kill -9`: el hijo muere y la reserva queda libre;
- proceso de modelos: carga única, petición errónea y cesión;
- fábrica del producto con el doble del motor: dos lotes con un solo motor.

Mutaciones K1-K9, K11 y K12: todas detectadas. La K10 se descartó porque era código redundante (la liberación al caducar ya la hace el `finally` de quien solicita); se eliminó ese código.

### R5.4 Comprobación conjunta real del 20-12 (motor 5bfbcab), interrumpida

Se ejecutaron A y C completas. El organizador detuvo B1 durante el análisis de Stanza porque la memoria del hipervisor estaba saturada: Stanza en la máquina de pruebas y Qwen en el servidor de IA cargados a la vez. Mi guion lanzó después, automáticamente, la continuación B2. Hizo 1 llamada y la detuve yo.

**Presupuesto:** 2171,8 s de 2700 en el libro, 27 llamadas, sin ninguna `load_duration` > 10 s (máximo 3,4 s). La llamada que B1 tenía en curso cuando se le detuvo no está en el libro.

**Llamadas:**
- 28005 tokens de prompt según `prompt_eval_count` y 8444 de salida;
- prellenado 656 s, generación 1516 s (el 70 % de la inferencia);
- prellenado en frío: unos 29,6 tok/s; generación: 4,1-7,4 tok/s.

**Caché de prompt de Ollama:** `prompt_eval_count` cuenta el prompt entero aunque se reutilice el prefijo. La reutilización se ve en la duración: la segunda llamada E o R de cada grupo va a 89-192 tok/s, unos 550 tokens reutilizados en E y unos 830 en R. Las verificaciones apenas reutilizan (0-170). La continuación B2 prellenó 1211 tokens en 0,2 s, porque reutilizó el prefijo de la llamada que B1 dejó en curso.

**Ritmo:** A, 860 s de inferencia por 1000 caracteres (antes 1266); C, 353 (A estimaba 112).

**Anclaje OCR real:** `region_id` y `bbox` correctos en 21/21 evidencias y en 158/158 menciones.

### R5.5 Fases Stanza / modelo generativo, coordinador con Ollama y OCR (orden del propietario del 20-12, §2, §3 y §7)

Motor de A: `0619b75` (`analizar()` y `process(..., analisis_precalculado=)`).

**1. Coordinador con el estado de Ollama** (`recursos.py`).
- Recurso externo «modelo generativo cargado», leído de `GET /api/ps` (interfaz oficial; `S9K_OLLAMA_URL` por entorno, nunca en el repositorio).
- Exclusión en los dos sentidos: una tarea con Stanza (`stanza_coref`, `modelos`, `pruebas_modelos`) no entra con una reserva `fase_llm` viva ni con un modelo del producto cargado, y la fase LLM no entra con Stanza viva.
- `S9K_MODELOS_PRODUCTO` (por defecto `qwen2.5:7b`) y `S9K_BLOQUEAN_STANZA` (`producto` por defecto; `cualquiera` bloquea con cualquier modelo cargado). Con la regla «producto», los modelos de otros proyectos no se descargan ni bloquean; su memoria la protege el margen.
- Si no se puede leer `/api/ps`, Stanza **espera** (fallo seguro), con el motivo `estado_de_ollama_desconocido`. La espera y la reanudación son automáticas: la cola del coordinador.
- `estado()` publica `servidor_de_modelos` (accesible, cargados, reglas, `stanza_admitible`) y `salud_hipervisor: {disponible: false}`.
- **Límite declarado:** desde la máquina del producto no hay interfaz de salud del hipervisor. No se inventa: se protege con el presupuesto, el margen y el estado de Ollama. Las otras máquinas del hipervisor siguen dependiendo de que la carga total no se dispare. Eso solo lo puede vigilar quien tiene acceso al hipervisor.
- **Liberación del modelo** (`fases.liberar_si_propio`): `keep_alive` corto y configurable (`--keep-alive`, 5 min por defecto en el orquestador). `keep_alive: 0` (interfaz oficial `POST /api/generate`) solo si a la vez:
  - el modelo no estaba cargado al empezar la fase;
  - no hay otra fase LLM viva en el coordinador;
  - el `expires_at` actual coincide (±15 s) con el fin de la última llamada propia más el `keep_alive`.

  Si no, se espera al vencimiento. Ollama no dice quién cargó un modelo; esta es la única inferencia segura.
- **Web:** `estado()` y la configuración son JSON y variables de entorno. **No hay panel web en `integration/`**: mostrarlo y editarlo desde la web es trabajo de quien tenga la web; pendiente de asignar.

**2. Orquestador de fases** (`fases.py` y `comprobacion.py --fase`).
- Fase 1 (`--fase analisis`, reserva `stanza_coref`): lectura, OCR y `motor.analizar()` por grupos, con las mismas ventanas que `process`. Cada análisis se guarda de forma atómica en `almacen/analisis/<clave>.json`. La clave es el SHA-256 de la identidad de cada fragmento (bóveda, id, revisión, hash de la fuente, `chunking_version`, posiciones, idioma, SHA-256 del texto), más la ventana y la correferencia. Después, `liberar_modelos()`, con el RSS medido antes y después.
- Fase 2 (`--fase llm`, reserva `fase_llm`): el proceso retira `S9K_STANZA_DIR` antes de crear el motor (no puede cargar Stanza) y pasa `analisis_precalculado` por grupo. A rechaza el análisis si no coincide la versión o la configuración, y el fragmento queda pendiente, no inventado.
- Reanudación por etapa: un grupo cuyo análisis existe no se reanaliza; la fase 2 conserva su `--reanudacion` (respuestas del modelo).
- Limpieza: con el trabajo completo, `--retener-intermedios-s` 0 borra los intermedios, N los marca (`completado.json` con `borrar_desde`; `fases limpiar` borra solo lo marcado y vencido) y un valor negativo los conserva. Con el trabajo incompleto se conservan siempre para continuar. **No son copias de seguridad.**
- La escritura y la publicación no cambian.

**3. Prueba real ligera sin Ollama** (máquina de pruebas del Equipo B, bajo el coordinador y el cerrojo de tareas pesadas; `/api/ps` consultado solo para la admisión, ninguna generación). `fases ejecutar` con `minimo-a`, `minimo-b` y la p. 1 escaneada de la Crónica (OCR reanudado de su caché). Fase 2 con `--simulado`.

| | Fase 1 (Stanza real) | Fase 2 (simulada, análisis guardado) |
|---|---|---|
| rc / duración | 0 / 47,8 s (grupo 1: 28,3 s, con la carga de Stanza; 2,6 y 9,7 s los otros) | 0 / 25,0 s |
| RSS del proceso | 4321 → 4560 MiB (pico 4708); **631 MiB tras `liberar_modelos()`** en el mismo proceso | 999 MiB (Sentence Transformers incluido) |
| Stanza | 3 grupos analizados, ventana 1200, correferencia sí | `diagnostico_motor.cargas = {}`, `ventanas = []`, `reutilizados = 3`, `stanza_s = 0` |
| Resultado | 3 análisis, 272 KB | 3 grupos `completo`, trabajo `completo` |

Máquina durante la prueba (muestreo cada 2 s): máximo usado 4535 MiB y mínimo disponible 3344 MiB. `MemAvailable` antes y después de la fase 1: 6566 y 6632 MiB. La memoria de Stanza vuelve a la máquina al cerrarse el proceso de la fase 1. `liberar_modelos()` ya devuelve el 86 % dentro del proceso.

**4. OCR.**
- **«DE D. JAIME. 24»:** es el titulillo con folio de la página. En una página suelta no hay repetición con la que detectarlo. Corregido en `orden-lectura-v2`: la línea más alta o más baja de la página, dentro del 12 % del borde, de hasta 60 caracteres, en mayúsculas y con un número al principio o al final, sale del cuerpo. Su texto queda en el informe de la página (`cabeceras_pies_texto[_ocr]`). Releída la Crónica: retirada esa línea y solo esa.
- **«CAÍTULO VIL»:** es un encabezado de capítulo, información útil: no se retira. Ahora se marca (`titulos[_ocr]` en el informe de la página) y va en su propio párrafo. El texto sigue siendo el que lee Tesseract: «VIL» tiene 14 % de confianza por palabra y «CAÍTULO» 66 %. Repetido a 400 y 600 ppp sin mejora: la imagen de origen es de 300 ppp. B no lo reescribe, porque sería inventar.
- **«el do Monforte»:** Tesseract lee «do» con un 96,9 % de confianza (95,8 % y 96,6 % a 400 y 600 ppp). No es un fallo detectable de B ni un fallo de orden. Puede ser una errata del impreso o un límite del OCR. No se interpretan imágenes con modelos de visión, así que no hay forma de decidir sin inventar: **no se corrige**. Lo que queda es que el texto conserva el anclaje (`region_id`/`bbox`) para que la revisión humana lo compare con la imagen.
- **Muestreo §7** (`herramientas/muestrear_cabeceras.py`, texto nativo, documento entero y 30 páginas al azar con semilla 20):

| Manual | Páginas | Líneas retiradas (documento) | Con aspecto de prosa | Qué se retira |
|---|---:|---:|---:|---|
| Trudvang | 254 | 238 | 0 | «N \| capítulo N. <título>» y «capítulo N. <título> \| N» (titulillo con folio); 27/30 páginas de la muestra |
| V20 | 495 | 988 | 0 | número de página (494), «VAMPIRO LA MASCARADA EDICIÓN 20º ANIVERSARIO» (251) y el titulillo del capítulo; 30/30 páginas |

  En la muestra, ninguna línea retirada lleva información que no esté en el cuerpo o en el índice. Son títulos corrientes de capítulo y folios. Criterio de «prosa»: 6 o más palabras en minúscula.

**Pruebas:** suite de `integration/`: 94 passed y 1 skipped (PYTEST_RC=0). Calibración completa: 83/83 mutaciones detectadas. R7 se reescribió porque cambió la condición del filtro: 82/83 en la pasada completa y R7 detectada al repetirla sola. Mutaciones nuevas, todas detectadas:
- F1-F13: exclusión Stanza/LLM, Ollama desconocido, modelos ajenos, liberación (no se libera lo ya cargado, lo que otro usó después ni con otra fase viva), la fase 2 sin Stanza, la reutilización del análisis, el uso del análisis en la fase 2 y la limpieza;
- T1-T5: titulillo, línea extrema, minúsculas, marcado del título y párrafo propio;
- R14 actualizada a v2.

Doble de prueba: `tests/motor_doble_fases.py`, con la forma de la API de A. Cuenta entre procesos las cargas y los usos del análisis.

**Pendiente:**
- panel web del coordinador (fuera de `integration/`);
- comprobación real corta con Qwen cuando el organizador dé la señal;
- marcado de palabras de baja confianza por palabra (hoy solo hay confianza por línea): propuesta, no hecha;
- formularios (pares etiqueta-campo, AcroForm).
