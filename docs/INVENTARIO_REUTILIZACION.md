# Inventario de reutilización de la V3

Documento explicativo, elaborado en B00 sobre `v3-archivada` (`abea27e`) mediante lectura estática de imports desde el worker (`jobs/worker.py` → `jobs/handlers/ingest_v3.py` → `knowledge_v3.pipeline.ingest_cli.run_ingest`) y desde la web (`viewer/app/main.py`). No se ejecutó nada. Las rutas son relativas a `legacy/v3/`. La decisión de cada fila la concreta A en B02 con la lista exacta de módulos (`ENCARGO_EQUIPO_A_B02.md` §8) y B en su preparación paralela.

Clasificación: **Conservar** (se reutiliza casi tal cual) · **Adaptar** (se reutiliza con cambios) · **Sustituir** (lo reemplaza el desarrollo nuevo) · **Descartar** (no se lleva al producto nuevo).

## 1. Componentes

| Componente | Ubicación | Función | Dependencias | Estado conocido | Defectos | Clas. | Equipo | Cambios necesarios | Pruebas necesarias |
|---|---|---|---|---|---|---|---|---|---|
| Montaje de Nextcloud | `deploy/scripts/boveda_montaje.py`, `deploy/config/boveda-montaje.env.example`, `viewer/app/vault_mount.py` | Unidad systemd de `rclone mount` como usuario de servicio; exige `--read-only` y rechaza `--allow-other` | rclone, fusermount3, `deploy.sh` | En uso real | Acoplado a `lib.sh` | Conservar | B | Desacoplar de `lib.sh` | `deploy/tests/test_boveda_montaje_servicio.py`, adaptada |
| Detección de bóvedas y plantilla | `viewer/app/boveda_juegos.py`, `vault_scope.py`, `vault_writer.py`, `sources_catalog.py`, `partida_manifest_contract.py` | Carpetas de juego y partida; la plantilla (`_`, `.`) no se ingiere | `knowledge_v3.contracts.game_profile` | En uso real | El worker carga ficheros de la web por ruta de fichero | Adaptar | B | Pasarlos a `integration/` y quitar la carga por ruta; eliminar el «perfil de juego» como condición | Detección, carpetas repetidas, plantilla |
| Cola y worker | `data-engine/app/jobs/` (`worker.py`, `job_store.py`, `limites.py`, `progreso.py`, `acciones.py`, `cola_de_juego.py`) | Reclamación, latido, cancelación, límites y progreso por fragmento | stdlib, SQLite | En uso real | Un solo handler | Conservar | B | Registrar el handler del motor nuevo | Reclamación, trabajos huérfanos, cancelación, límites |
| Handler de ingesta | `data-engine/app/jobs/handlers/ingest_v3.py` (1841 líneas), `jobs/semantica.py` | Orquesta paquete → motor → Neo4j; códigos de error de PDF, IA y Neo4j | Todo `knowledge_v3` | En uso real | Monolítico; mezcla política de IA y semántica | Adaptar | B | Conservar los códigos de error y el control de plazo; llamar al motor nuevo por el contrato | Contrato de errores, plazo y continuación |
| PDF, OCR, imagen y visión | `data-engine/app/knowledge_v3/multimodal/` (`adapters/`, `providers/tesseract.py`, `rasterizer.py`, `imagen.py`, `vision.py`, `normalizer.py`, `registry.py`, `quality.py`, `textutil.py`, `agrupacion.py`, `ids.py`), `ocr_config.py`, `pipeline/ocr_render.py`, `pipeline/ocr_temporal.py` | Normaliza a episodios y fragmentos con offsets; OCR con Tesseract; pdftoppm; visión por proveedor | pypdf, cryptography, Pillow, tesseract, pdftoppm | En uso real | Episodios de tamaño fijo; `transcription.py` arrastra el glosario | Adaptar | B | Producir `SourceChunk` por estructura natural con `offset_map`; quitar el glosario | PDF cifrado, escaneado, imagen, offsets verificables |
| Proveedores de IA | `knowledge_v3/proveedores_ia.py` (almacén cifrado AES-GCM), `knowledge_v3/providers/`, `external_processing/` (`http_safe`, `providers/ollama.py`, …), `external_ai/` (`security`, `openai_compatible`, …), `extraction/ollama_client.py`, `extraction/provider_port.py` | Ollama (y NVIDIA) configurables desde la web, HTTP acotado, saneado de secretos | cryptography, urllib | En uso real | Tres capas solapadas; `consensus`, `calibration` y `prompts` son del motor viejo | Adaptar | B (A define necesidades) | Un único puerto de proveedor para generación y embeddings; fallo cerrado sin proveedor local; sin externos por defecto | Cifrado, enrutado, fallo cerrado |
| Escritor Neo4j | `knowledge_v3/writer/` (`writer`, `executor`, `cypher`, `schema.py`, `idempotency`, `provenance`, `rollback*`, `visibility`, `gate`, `admission`, `audit`, `state`), `driver_neo4j.py` | Aplica el plan con idempotencia, procedencia, reversión, constraints e índices | neo4j 5 | En uso real (worker y web) | Lleva la identidad V3 (`apply_identity`, `ownership_identity`) y condiciones semánticas antiguas | Adaptar | B (A entrega el lote) | Consumir `KnowledgeBatch`; código de relación más etiqueta en castellano; sin Cypher concatenado | T04: idempotencia, extremos, aislamiento, transacciones |
| Ledger | `knowledge_v3/ledger/` | Libro temporal de aserciones | — | En uso, pero en memoria (`InMemoryLedgerStore`) | Sin persistencia efectiva | Adaptar | B | Decidir en B06 si hace falta; si no, descartarlo | — |
| Contratos V3 | `knowledge_v3/contracts/`, `contracts/knowledge-v3/v1`, `knowledge-visibility/v1`, `review-status/v1` | Esquemas Pydantic y JSON | pydantic, jsonschema | En uso real | `claim`, `mention`, `resolution` y `assertion` llevan la semántica vieja | Sustituido en B01 por `contracts/s9k_contrato/`, diseño nuevo que conserva sus principios (ids por SHA-256, clase de privacidad, evidencia con offsets) | A y B | Hecho | T01 |
| Web: árbol, grafo y ficha | `viewer/app/main.py`, `api/`, `routers/` (`readonly`, `juegos`, `partida`, `resultado`), `providers/neo4j_provider.py`, `provenance_reader.py`, `graph_*.py`, `serializers.py`, `static/js/graph*.js`, `vendor/vis-network.min.js`, `templates/` | Árbol, grafo, filtros, ficha y procedencia | FastAPI, Jinja2, neo4j, vis-network | En uso real | `labels.py` lee etiquetas de `data-engine/app/schemas/rpg_schema.py` (legado) con `sys.path.insert`; rutas sin garantía de castellano | Adaptar | B | Etiquetas del vocabulario nuevo; quitar los `sys.path`; mostrar atributos, eventos, fechas y evidencia | T05 |
| Autenticación y permisos | `viewer/app/auth/` (`bootstrap`, `csrf`, `sessions`, `passwords` Argon2id, `db` SQLite v6, `middleware`, `next_url`), `authz/`, `policies/` | Primer administrador desde la web, CSRF, roles, visibilidad por partida | argon2-cffi | En uso real | Fallo preexistente que depende del orden en el limitador | Conservar | B | Ninguno de fondo | Las existentes, adaptadas |
| Administración web | `routers/admin.py`, `admin_config.py`, `proveedores_ia.py`, `health_admin.py`, `setup.py`, `chassis_operations.py` (2422 líneas), `health/`, `configuracion_efectiva.py`, `jobs_*` | Usuarios, configuración, proveedores, salud y cola | — | En uso real | `chassis_operations` es enorme | Conservar / Adaptar | B | Trocear; añadir reprocesado y estado del motor nuevo | Login en navegador, métodos de escritura, censo de rutas |
| Revisión y aceptación V3 en la web | `routers/v3_review.py`, `admin_aceptacion.py`, `chassis_review.py`, `chassis_correcciones.py`, `services/v3_*`, `static/js/v3-review.js` | Consola de revisión y aplicación de C7/C8 | `knowledge_v3.aceptacion` y planes de revisión | En uso real | Ligada a la aceptación que falló | Sustituir (se adapta la interfaz) | A (política) y B (interfaz) | Revisión excepcional sobre los estados `incierto` y `contradictorio` del contrato nuevo | — |
| Revisión V1 | `viewer/app/routers/reviews_console.py`, `services/review_console*.py`, `contracts/review-ingest/v1`, `data-engine/app/review/` | Consola de laboratorio sobre fixtures; tubería V1 | — | La web la monta, pero sirve fixtures; `review/` está huérfano | Duplica la revisión V3 | Descartar | B | — | — |
| Instalador | `deploy/scripts/` (`deploy.sh`, `lib.sh`, `preflight*`, `migrar_estado.py`, `migrate_sqlite.py`, `schema_versions.py`, `rollback-release.sh`, `verify*`), `deploy/ansible/`, `deploy/config/*.example`, `deploy/tests/` | Release con checksum, preflight, migraciones, TLS y vuelta atrás | bash, ansible | En uso real (instaló `abea27e`) | `lib.sh` muy grande; menciones a VM105 | Conservar | B | Rutas nuevas; manifiesto de esquema nuevo; quitar el aviso de SilverBullet | `deploy/tests`, adaptados |
| systemd | `data-engine/systemd/s9-knowledge-worker.service`, `viewer/systemd/*`, `deploy/ansible/roles/systemd/templates/` | Servicios del worker, la web y el healthcheck | — | En uso real | — | Conservar | B | Rutas nuevas | Sintaxis |
| Primitivas de hash e identificadores | `knowledge_v3/multimodal/ids.py`, `contracts/base.py`, `review/controlled_ingest/hashing.py` | Ids derivados por SHA-256 | — | En uso real | — | Conservar | A y B (en `contracts/`) | — | Determinismo |
| Motor semántico V3 | Ver §3 | Extracción, identidad, aceptación | — | En uso real; **fallido** | F1 de relaciones 7,3 %; aceptó inventadas | Sustituir | A | — | — |
| Benchmarks y gold V3 | `knowledge_v3/benchmarks/` (3,8 MB), `knowledge_v3/eval/`, `benchmarks/`, `pipeline/runner.py`, `extraction/semantic_bench.py` | Harness y datos del motor viejo | — | Parcialmente alcanzable desde el pipeline real (`pipeline/config.py`, `bundle.py`) | El producto dependía de código de benchmark | Descartar (gold V3) / Adaptar (ideas del harness) | B | El evaluador nuevo es independiente | — |
| Huérfanos V1/V2 | `ingest_rpg.py`, `ingest_code.py`, `import_graphify.py`, `relations/`, `review/`, `glossary/`, `audio/`, `youtube/`, `media/`, `cli/`, `prompts/`, `schemas/`, `exporters/`, `export_import/`, `access/`, `tools/`, `data-engine/config/settings.yaml` | Motores y transcripción antiguos | llama-index (declarado; ningún `.py` lo importa) | Huérfanos | — | Descartar | — | — | — |
| SilverBullet | Solo un aviso de restos en `deploy/scripts/lib.sh` (`avisar_restos_de_silverbullet`) y en `deploy.sh` (paso 2d) | — | — | Ya retirado del código | — | Descartar | B | Quitar el aviso. Comprobar en B10 si queda algo instalado en VM105, sin desinstalar nada antes | — |
| Ficheros `.bak` versionados | 19 ficheros: `data-engine/app/*.bak*`, `schemas/*.bak*`, `prompts/*.bak*`, `prompts/backups/`, `data-engine/backups/` (solo código) | Copias manuales de julio | — | — | — | Descartar | — | — | — |
| Artefactos y calibraciones | `artifacts/` (3,2 MB de informes y reproducciones), `mutaciones.py`, `scripts/calibracion`, `gate4`, `gate6`, `agreement`, `m5b`, `route_map`, los `.docx` de la raíz | Evidencia de auditorías anteriores | — | No intervienen | — | Descartar (quedan en el archivo) | — | — | — |

## 2. Primitivas reutilizables (candidatas a copiar a `contracts/` o `integration/`)

- `knowledge_v3/multimodal/ids.py`: `digest_of`, `derive_id`, `sha256_bytes`, `asset_id_for`, `episode_id_for`, `fragment_id_for`.
- `knowledge_v3/contracts/base.py`, `evidence.py` (`EvidenceFragment` con offsets), `episode.py`, `source_asset.py` (`PrivacyClass`, `allows_external_providers`).
- `knowledge_v3/multimodal/base.py`, `textutil.py`, `quality.py`.
- `knowledge_v3/writer/idempotency.py`, `provenance.py`, `visibility.py`, `cypher.py` (etiquetas públicas).
- `external_processing/http_safe.py` (`safe_urlopen`, `read_bounded`); `external_ai/security.py` (`assert_no_secrets`, `sanitize_request`).

Antes de usar Graphiti, A comprueba qué hace ya la biblioteca, para no copiar a mano lo que esta resuelve (v1 §2.2).

## 3. Núcleo que sustituye el Equipo A (todo en `data-engine/app/knowledge_v3/`)

- `extraction/`, salvo `ollama_client.py` y `provider_port.py`, que pasan a B: `semantic.py`, `ontology_prompt.py`, `coreference.py`, `deterministic.py`, `cues.py`, `lexicon.py`, `morphology.py`, `factivity.py`, `temporal.py`, `payload.py`, `pipeline.py`, `text.py`, …
- `engine/` completo: `identity`, `decision`, `promotion`, `contradiction`, `negation`, `signals`, `ontology`, `planner`, `temporal`, `evidence`, `snapshot`, `shadow`.
- `resolution/` completo, incluidos `glossary.py`, `similarity.py` y `cascade.py`; `reconcile/` completo.
- `aceptacion.py` (C7/C8), `generic_ontology.py`, `claim_metadata.py`, `correction_plan.py`, `review_plan.py`, `review_decisions.py` y `review_export.py`.
- `pipeline/entity_decisions.py`, `grouping.py`, `pipeline.py` y `graph_catalog.py`; `writer/apply_identity.py` y `ownership_identity.py`; `adapters/relation_candidate_v1.py`.
- `external_ai/consensus.py`, `calibration.py`, `prompts.py` y `response_parser.py`; fuera de `knowledge_v3`, `glossary/` y `relations/`.

## 4. Acoplamientos que hay que romper al reutilizar

1. La web importa código del motor con `sys.path.insert`: `labels.py` (lee `schemas/rpg_schema.py`), `recortes.py`, `jobs_client.py`, `vault_writer.py`, `health/checks.py` (`ocr_config`) y `services/v3_*`.
2. `extraction/text.py` importa `glossary.glossary_store.normalize_term`.
3. `pipeline/config.py` y `bundle.py` importan del paquete `benchmarks`.
4. El worker carga `boveda_juegos.py` y `vault_scope.py` de la web por ruta de fichero.

En el producto nuevo están prohibidos (`ARQUITECTURA.md` §4) y el CI rechaza los `sys.path` con rutas absolutas.

## 5. Datos sensibles en el archivo

- No hay credenciales reales; las contraseñas se leían de ficheros `*_FILE` y los tokens que aparecen en las pruebas son ficticios.
- Unos 45 ficheros contienen IPs privadas o rutas de VM105. Están en documentación (`docs/v3/`, `docs/current/`, `docs/coordination/`, `docs/archivados/`), pruebas, `README.md`, `deploy/README.md` y `deployments/local-vm105/README.md`. Ya están en el historial público (DP-07).
- No deben copiarse al producto nuevo: el CI rechaza cualquier IP privada fuera de `legacy/`.
