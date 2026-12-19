# Informe del Equipo B (integración) — B02.4

**Base:** `equipo-b/integracion@0245bd1` (copia de trabajo sin git; el organizador commitea). **Fecha:** 19-12-2026. **Arquitectura:** DO-12 (Stanza + LangExtract + Sentence Transformers); no se comparan tecnologías.
**Alcance de este informe:** B0, B1 (parte B), B2, B3, B5. B4 (corpus y comparador) lo lleva otro agente de B en `evaluation/`.

## 1. Qué se entrega

| Tarea | Entregable | Estado |
|---|---|---|
| B0 | [`SOLICITUD_MODELOS.md`](SOLICITUD_MODELOS.md) y, tras la autorización del propietario, [`MANIFIESTO_MODELOS.md`](MANIFIESTO_MODELOS.md) | Descargado. E5 verificado sin red. **Stanza no carga con el lock de A** (torch 2.16 ↔ recursos 1.15.0) y coref necesita un modelo base no autorizado |
| B1 | `contracts/s9k_contrato/proveedores.py` (MINOR 1.1.0) + `contracts/tests/test_proveedores_en_proceso.py` | Hecho; esquemas no regenerados (organizador) |
| B2 | `s9k_integracion/embeddings.py`, `busqueda.py` | Hecho; `find_contextual` contra la firma orientativa de §7 |
| B3 | `documentos.py`, `fragmentacion.py`, `bovedas.py`, `http_seguro.py`, `generacion.py`, `proveedores.py` | Hecho para texto y PDF con capa de texto; OCR y visión: interfaz, sin motor instalado |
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
5. **OCR y visión:** no hay motor OCR instalado (ni Tesseract ni pdftoppm autorizados aquí). Las páginas sin texto se declaran en `paginas_sin_texto`; `ProveedorOcr` es solo interfaz. Tampoco hay detección de escaneos con pie residual (cobertura de imagen de la V3).
6. **Idioma:** `fragmentar` recibe el idioma; no hay detección automática (`und` por defecto).
7. **Truncado de entrada en Ollama:** la comprobación usa `prompt_eval_count`. Con caché de prompt puede contar menos y no detectarlo (falso negativo, nunca falso positivo). Se medirá con el servidor real.
8. **Dependencias:** `integration/requirements.txt` usa las versiones de `engine/requirements.txt` de A. `pypdf==6.1.1` no está en el lock común: lo instalé en el venv común con `--no-deps` y versión fija; hay que incorporarlo al lock. Divergencia a resolver por el organizador: el lock de A fija `pydantic==2.14.4` y `contracts/requirements.txt`, `2.13.4`.
9. **Caché duplicada:** la descarga de Stanza dejó 1,4 GiB en la caché de usuario de Hugging Face. Sin borrar; se puede eliminar si se autoriza.
10. Sin ejecución real de B5: inferencia congelada y motor de A sin punto de entrada publicado.
