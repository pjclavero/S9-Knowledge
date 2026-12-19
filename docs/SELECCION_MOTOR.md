# Selección de la arquitectura del motor (B02.1 a B02.3)

**Estado: B02.3 CERRADO** por decisión del propietario del 19-12-2026 (DO-12). No se reabre: no hay otra ronda de selección tecnológica.

## 1. Arquitectura seleccionada (vigente)

Un único motor integrado de **tres bibliotecas complementarias**, con un solo contrato, una sola canalización, un solo escritor canónico y un solo grafo publicado:

| Biblioteca | Decisión | Responsabilidad |
|---|---|---|
| Stanza | Seleccionada | Análisis lingüístico, entidades, menciones y correferencias |
| LangExtract | Seleccionada | Extracción semántica en dos pasadas especializadas (entidades y alias; relaciones, atributos, acontecimientos, cronología, reglas, negaciones y atribuciones) con anclaje a evidencias |
| Sentence Transformers | Seleccionada | Comparación contextual y búsqueda de identidades candidatas entre fragmentos y documentos |
| LinkTransformer, FreeLing, Graphiti y otras plataformas GraphRAG | No se incorporan | — |

La **especificación de implementación** es [`IMPLEMENTACION_MOTOR_INTEGRADO.md`](IMPLEMENTACION_MOTOR_INTEGRADO.md): funciones de cada biblioteca, interfaces públicas, flujo, desarrollo propio imprescindible, cambios mínimos del contrato, reutilización, reparto entre equipos, orden de ejecución y pruebas. Este documento no la repite.

Elegir estas bibliotecas **no demuestra** la calidad del conjunto: la integración y su comprobación corresponden a B02.4 y la evaluación a H1 (B03), con los criterios ratificados sin cambios.

## 2. Antecedentes que se conservan de la propuesta anterior (PR #327)

La propuesta del Equipo A (LangExtract como única biblioteca más desarrollo propio) queda **sustituida**. Sigue siendo útil como antecedente técnico, no normativo:

- Revisión del código de las ocho tecnologías y motivos de descarte (§A.1 a §A.3).
- Medido sin el modelo: el alineador de LangExtract deja sin anclar lo inventado y lo parafraseado, pero puede asignar a una mención repetida la posición de otra aparición (incidencia #664) y su estado no es fiable: el anclaje se verifica por código (§A.4.4). LangExtract envía por defecto `num_ctx` 2048 (§A.4.2).
- Medido sin el modelo: Graphiti funde homónimos por nombre exacto (§A.1.1, §A.4.3).
- Presupuesto de inferencia de B02: **41,7 min consumidos** de los 60 autorizados (todo en esperas de carga, 0 tokens); **saldo de 18,3 min** para B02.4. El cambio de arquitectura no lo reinicia.
- El modelo generativo no se pudo medir porque `qwen2.5:7b` no termina de cargar en el servidor de IA (§A.4.2); el diagnóstico está en [`ESTADO_DEL_PROYECTO.md`](ESTADO_DEL_PROYECTO.md).

Los apartados siguientes reproducen la propuesta revisada (revisión independiente única: conforme con observaciones, 12 hallazgos corregidos) con su numeración precedida de «A.»; sus referencias internas «§n» remiten a «§A.n».

---

## A.0 Resumen de la propuesta del Equipo A (sustituida)

- **Arquitectura recomendada: una sola biblioteca, Google LangExtract 1.7.2**, responsable de la extracción con menciones ancladas al texto, más un **desarrollo propio acotado** en `engine/` para identidad, ensamblado de afirmaciones, verificación de soporte, decisión y `KnowledgeBatch`. Sin embeddings, sin almacén interno de candidatos y sin modelos nuevos.
- **Graphiti queda descartado también como componente de identidad.** Su resolución funde por nombre exacto, sin llamar al modelo y sin mirar el tipo, a dos entidades homónimas. Se ha **medido ejecutándolo**, sin inferencia. Solo se evita guardando antes los nodos con uuids propios, es decir, con una identidad propia (§1.1). Además, `add_triplet` hace entre 0 y 2 llamadas lógicas al modelo por triplete aunque la extracción venga hecha. Medido: 1 llamada lógica, de datación, que fueron 12 peticiones HTTP con los reintentos. Si esa datación falla, sigue adelante en silencio. La combinación LangExtract + Graphiti no cumple las condiciones 4, 9, 10 y 11 de la orden (§3).
- **Comprobaciones prácticas incompletas por una causa de infraestructura.** Las dos llamadas reales a `qwen2.5:7b` agotaron su espera de 900 s **durante la carga en frío del modelo**: tras 15 min el proceso del modelo solo había cargado unos 1,5 GB de 4,7 GB. La primera llamada, además, quedó contaminada por una búsqueda en disco que lanzó A. La alineación de LangExtract con el modelo real, sus tokens y sus tiempos **no están medidos**. Sí está medido el comportamiento de su alineador, sin modelo, sobre texto real de calibración (§4.4).
- **Presupuesto:** B02.2 consumió **41,7 de 40 min**, con un **exceso de 1,7 min declarado**. Fueron 30,0 min de A más 11,7 de las sondas del organizador (§4.6), y todo fue espera de cargas que no terminaron: no se generó ningún token. **B02.4 dispone de 18,3 min** de los 60 de B02.
- **Pendiente de decisión:** §6.3. Es una petición de autorización por la carga en frío del servidor de IA y por cómo completar la comprobación de rendimiento, que es el riesgo principal de esta selección.

## A.1 Tecnologías revisadas y descartes (B02.1)

La revisión se hizo sobre el código fuente, sin instalar las bibliotecas salvo en las comprobaciones de B02.2, en entornos aislados. Abreviaturas de los commits revisados:

- `LX` = `google/langextract@0c2cd083`. Versión 1.7.2, que es la instalada.
- `GR` = `getzep/graphiti@cdb6ff92`. Versión 1.0.1, la misma que la instalada `graphiti-core==1.0.1`.
- `LR` = `HKUDS/LightRAG@f01096a8`. Versión 1.5.9.
- `NG` = `neo4j/neo4j-graphrag-python@91973584`. Versión 1.24.0.
- `LGB` = `neo4j-labs/llm-graph-builder@a728de6`. Versión 0.8.7.
- `TG` = `trustgraph-ai/trustgraph@3981899`. Línea 3.2 beta.
- `LI` = `run-llama/llama_index@7735c13`. `llama-index-core` 0.14.27.
- `MG` = `microsoft/graphrag@9f83790`. Versión 3.3.0.

| Tecnología | Licencia | Dependencias relevantes | Telemetría y salidas de red | Modelo de datos | Interfaces públicas | Veredicto |
|---|---|---|---|---|---|---|
| **LangExtract** 1.7.2 | Apache-2.0 | `google-genai`, `google-cloud-storage`, `pandas`, `numpy`, `aiohttp`, `requests`, `absl-py`, `ml_collections`, `regex`, `pydantic`, `PyYAML`. Las de Google se instalan aunque no se usen | No tiene telemetría. Solo se conecta al proveedor configurado. `fetch_urls` está desactivado por defecto (`LX:langextract/extraction.py:70`; descarga en `LX:langextract/io.py`). Los plugins se cargan por `entry_points` y se desactivan con `LANGEXTRACT_DISABLE_PLUGINS` (`LX:providers/__init__.py`) | `Extraction`: clase, texto literal, `char_interval`, `alignment_status` y `attributes` (`LX:core/data.py`). No tiene estado | `lx.extract(...)`, un `model=` inyectable (`BaseLanguageModel`) y `Resolver.align` | **Seleccionada** como única biblioteca (§5) |
| **Graphiti** 1.0.1 | Apache-2.0 | `neo4j`, `openai`, `posthog`, `numpy`, `tenacity`. Backend embebido `relate-db` 1.0.1, en fase *alpha* y proyecto experimental de Neo4j Labs | PostHog activado por defecto (`GR:graphiti_core/telemetry/telemetry.py`). Clientes de OpenAI por defecto para el modelo, los embeddings y el reranker (`GR:graphiti.py`) | `Entity`, `Episodic`, `RELATES_TO` y `EntityEdge`, con `fact` parafraseado y embeddings obligatorios (`docs/VIABILIDAD_GRAPHITI.md`) | `add_episode`, `add_triplet` y `search` | **Descartada** (§1.1) |
| **LightRAG** 1.5.9 | MIT | Instala paquetes en tiempo de ejecución con `pipmaster` | Proveedores por defecto | Grafo orientado a la recuperación: relaciones no dirigidas y nombres traducidos | `ainsert` y `ainsert_custom_kg` | **Descartada**: es esencialmente búsqueda, no tiene menciones, citas, posiciones, polaridad ni tiempo, y su instalación en ejecución es incompatible con AGENTS §4 |
| **Neo4j GraphRAG** 1.24.0 | Apache-2.0 | `neo4j`. El escritor y los resolutores exigen APOC | Ninguna destacable | Grafo léxico `Document`/`Chunk` y entidades | `SimpleKGPipeline`, `LLMEntityRelationExtractor` y `KGWriter` | **Descartada**: no cubre los requisitos esenciales (menciones, citas, epistemicidad, tiempo), su escritor compite con el canónico de B (DT-12) y necesita APOC |
| **LLM Graph Builder** 0.8.7 | Apache-2.0 | `torch`, `unstructured` y SDK de nube | SDK de nube | Aplicación completa con escritor propio | Aplicación, no biblioteca | **Descartada**: es una plataforma (habría que mantener un *fork*), su deduplicación es destructiva y es un proyecto experimental de Neo4j Labs |
| **TrustGraph** 3.2 beta | Apache-2.0 | Bus de mensajes, Cassandra, almacén vectorial y MinIO | Servicios propios | Plataforma; sin soporte de Neo4j en el código actual | Servicios | **Descartada**: infraestructura incompatible y versión beta |
| **LlamaIndex PG** 0.14.27 | MIT | `llama-index-*` | OpenAI y descarga de NLTK por defecto | `EntityNode` y `Relation`, sin posiciones | `SchemaLLMPathExtractor` y `PropertyGraphIndex` | **Descartada**: solapa con la extracción de LangExtract y no aporta identidad, epistemicidad ni anclaje |
| **MS GraphRAG** 3.3.0 | MIT | SDK de Azure y almacenamiento propio | Proveedores por defecto | Resúmenes de comunidades | CLI y canalización completa | **Descartada**: la identidad por igualdad de nombre en mayúsculas funde homónimos y altera los nombres propios; sin Neo4j y con un coste de llamadas desproporcionado |

Las comparativas archivadas de la V3 (`legacy/v3/docs/v3/S9_KNOWLEDGE_V3_DOSIER_REDISENO_INTEGRAL.md` §5) son conceptuales, sin versión ni lectura de código, y no mencionan LangExtract. Solo se reutilizan como patrón (estado por fuente y reintento), no como evidencia.

### A.1.1 Graphiti: por qué se descarta también como componente

Lo esencial que Graphiti aportaría en una combinación es la **identidad**. Los fallos están verificados en código y los dos primeros, además, medidos:

1. **Funde homónimos sin preguntar.** `_resolve_with_similarity` resuelve por nombre normalizado exacto cuando hay un solo candidato, «para todos los nombres, sin importar longitud ni entropía». No llama al modelo ni compara el tipo (`GR:graphiti_core/utils/maintenance/dedup_helpers.py:353-377`). En el caso medido, la mezcla de datos no la hace `promote_resolved_node` (`dedup_helpers.py:175`), que no promueve aquí. La hace `add_triplet` después de resolver (`GR:graphiti.py:2253-2268`): une las etiquetas, fusiona los atributos y **sobrescribe el resumen** del nodo existente con el del nodo nuevo. **Medido** (§4.3): un «Felipe» de tipo `Criado` llegó por `add_triplet` y quedó resuelto como el «Felipe» de tipo `Persona` (rey) que ya existía. Esto choca con el contrato («coincidir en el nombre no es ser la misma entidad», `conocimiento.py`), con REQ-03 («homónimos separados; nunca fusión por mera similitud») y con la precisión de identidades del 95 %.
2. **No hay opción para desactivarla, solo una forma de evitarla.** Ninguna opción pública apaga la resolución (`GR:graphiti.py:add_triplet`, docstring), y `identity_properties` solo añade una coincidencia previa por atributos: si no coincide, se aplica la fusión por nombre. Pero `add_triplet` **no resuelve** un nodo cuyo uuid ya existe en el grupo (`GR:graphiti.py:2219-2245`). Por tanto, guardando antes los nodos con uuids propios se evita la fusión. Y si hay 2 o más candidatos con el mismo nombre, la decisión pasa al modelo (`dedup_helpers.py:369-382`). Esa vía exige que **la identidad la decida A antes**, de modo que Graphiti deja de aportar identidad (variante evaluada y rechazada en el §3). Graphiti tampoco puede expresar las separaciones humanas (`EntityCandidate.blocked_merge_ids`).
3. **Resuelve sin contexto.** En `add_triplet`, `resolve_extracted_nodes` se llama sin episodio (`graphiti.py:2225` y `2240`). El modelo, cuando interviene, solo ve el nombre, el tipo y 120 caracteres de resumen de cada candidato (`node_operations.py:_resolve_with_llm`). Con eso no puede separar homónimos ni confirmar alias.
4. **Entre 0 y 2 llamadas lógicas al modelo por triplete**, aunque la extracción la haga otra biblioteca:
   - `extract_edges.extract_timestamps`, que se omite si la arista trae `valid_at` o `invalid_at`, o si no hay tiempo de referencia (`GR:graphiti_core/utils/maintenance/edge_operations.py:854-861`);
   - `dedupe_edges.resolve_edge` (`:981`), solo si hay aristas candidatas (`:1107-1117`), y salvo coincidencia literal del hecho y los extremos (vía rápida, `:942-949`).

   **Medido** (§4.3): con 0 candidatas, 1 llamada lógica (la de datación), que fueron 12 peticiones HTTP con los reintentos del cliente.
5. **La datación falla en silencio.** `_extract_edge_timestamps` captura la excepción y solo deja un aviso (`edge_operations.py:882`). **Medido**: con la llamada rechazada, `add_triplet` terminó «completado», con `Failed to extract timestamps…` solo en el registro. En cambio, `decide_edge_against_candidates` **propaga** el error (`:981`; visto en la primera ejecución, en la que `add_triplet` terminó con excepción). La pérdida silenciosa se limita, pues, a las fechas, pero contradice los estados honestos del contrato.
6. **Necesita infraestructura añadida:** un modelo de embeddings (DP-11), un almacén interno de candidatos (Relate 1.0.1 *alpha* o una base de Neo4j aparte) que habría que sincronizar con el grafo canónico y con las correcciones humanas, y más memoria en un anfitrión de IA de unos 9 GB de RAM, donde la carga del modelo generativo ya es crítica (§4.2).

## A.2 Matriz de capacidades

Clases: **N** nativa · **C** por configuración · **A** adaptación pequeña · **D** desarrollo propio significativo · **X** no disponible · **I** incompatible · **?** no verificada. Las cinco tecnologías descartadas sin ser finalistas (LR, NG, LGB, TG y MG) comparten los mismos motivos esenciales (§1) y se resumen en una columna. Las combinaciones se valoran en el §3.

Columnas: **LX** = LangExtract 1.7.2; **GR** = Graphiti 1.0.1; **LI** = LlamaIndex PG; **Resto** = LR, NG, LGB, TG y MG; **LX + propio** = la arquitectura recomendada; **LX + GR** = LangExtract más `add_triplet` de Graphiti.

| Capacidad | LX | GR | LI | Resto | LX + propio | LX + GR | Evidencia |
|---|---|---|---|---|---|---|---|
| Extracción genérica sin perfiles | C | N | C | N | C | C | `LX:prompting.py`: descripción más ejemplos neutrales del llamador; `GR:prompts/extract_*.py` |
| Tipos y relaciones descubiertos | A | N (en inglés) | C | N | A | A | `LX:core/data.py` (`extraction_class` libre); GR usa MAYÚSCULAS en inglés (G4) |
| Menciones con texto literal | N | X | X | X | N | N | `LX:Extraction.char_interval`; GR solo enlaza `MENTIONS` episodio→entidad |
| Posiciones (localización) | N, con defecto #664 **medido** | X | X | X | N + A | N + A | §4.4 |
| Identidad entre fragmentos y documentos | X | N | X | N (por nombre) | D | N, pero incompatible por homónimos | §1.1 |
| Alias, correferencias | A (atributo por ejemplos) | ? | X | X | A + D | ? | `LX:Extraction.attributes` |
| Homónimos | X | **I (medido)** | X | I (MG, por nombre) | D | **I** | §1.1 y §4.3 |
| Relaciones dirigidas | A | N | N | N/X | A | A | En LX, sujeto y objeto van como atributos |
| Atributos | N | N | C | N | N | N | `LX:core/data.py` (`Extraction.attributes`); `GR:edges.py` (`EntityEdge.attributes`); resto: estimado (ficha) |
| Eventos y cronología | A | N (solo ISO) | X | X | A | A | GR: G5 (pone el 1 de enero si falta el día) |
| Negación, modalidad y atribución | A | X | X | X | A | A | Atributos por ejemplos (§4.1); calidad con 7B **?** |
| Contradicciones | X | N (con riesgo, G3) | X | X | D | N, pero choca con DT-12 | `GR:utils/maintenance/edge_operations.py` (`resolve_edge`, invalidación); LX sin comparación entre extracciones (`LX:core/data.py`) |
| Cita literal verificable | N (con estado), **verificación propia necesaria (medido)** | X (paráfrasis) | X | X | N + A | N + A | §4.4 |
| Verificación semántica de soporte | X | X | X | X | D | D | Nadie la ofrece |
| Prevención de lo inventado | A | X | X | X | A | A | El alineador devuelve `None` para lo inventado o parafraseado (**medido**, §4.4) |
| Duplicados y reproceso | X | N | X | N | D (ids deterministas, `contracts/ids.py`) | N | LX solo fusiona pasadas por solapamiento (`LX:annotation.py:_merge_non_overlapping_extractions`); GR `dedup_helpers.py`; resto: estimado (ficha) |
| Incremental, corrección y retractación | X | A | X | X | D (vía `CandidateLookup` y `Correction` de B) | A, sin encajar en `Correction` | `GR:graphiti.py` (`remove_episode`); LX sin estado; resto: estimado (ficha) |
| Castellano en etiquetas | C | C (`prompt_overrides`) | C | X/C | C | C | LX: clases y atributos de los ejemplos (`LX:prompting.py`); GR: `llm_client/llm_runtime.py` (`prompt_overrides`); resto: estimado (ficha) |
| Nombres propios y citas intactos | N | ? | ? | X (LR y MG traducen o pasan a mayúsculas) | N | N/? | LX: la cita es un tramo del original (`LX:resolver.py`); LR y MG: estimado (ficha) |
| Encaje con `SourceChunk` y `KnowledgeBatch` | A | D | D | D/I | A + D | D | `LX:core/data.py` (`Document`, `AnnotatedDocument`); GR: `docs/VIABILIDAD_GRAPHITI.md` §3-§4; resto: estimado (ficha) |
| Ollama | N (y modelo inyectable) | C (`OpenAIGenericClient` en `/v1`) | C | C | N | C | LX: `num_ctx` 2048 por defecto (`LX:providers/ollama.py:109`), que se sustituye por el del proveedor (§4.2); GR: `llm_client/openai_generic_client.py` |
| Aislamiento por bóveda | no aplica (sin estado) | N (`group_id` exigido, C3) | estimado (ficha): sin ámbito propio | estimado (ficha) | lo da el contrato (ids con bóveda) | N | `GR:helpers.py` (`require_group_id(s)`); `contracts/s9k_contrato/ids.py` |
| Candidatos frente a publicado; escritor único | compatible (no escribe) | A (almacén propio) | I (almacén propio) | I | compatible | A | DT-12 |
| Embeddings y modelos añadidos | no necesita | obligatorios | opcionales | sí | no necesita | obligatorios | GR: `graphiti.py:2212-2217` (`add_triplet` genera embeddings); LX sin embebedor; resto: estimado (ficha) |
| Llamadas al modelo por fragmento | 1 por cada `max_char_buffer` y pasada (estimado) | 4 + 2N (estimado, G7) | ≥ 1 | alto | 1 de extracción + ≤ 1 de verificación (+ adjudicación ocasional) (estimado) | 1 + 0-2 lógicas por triplete (**medido**: 1 lógica, 12 HTTP, sin candidatas) | §1.1(4), §4.3 y §5.6 |
| Servicios añadidos | ninguno | almacén | almacén | plataforma | ninguno | almacén embebido o base aparte | GR: `driver/` (Neo4j, FalkorDB, Neptune, Relate); resto: estimado (ficha) |
| Mantenimiento y madurez | activo, 3 versiones en 3 meses | activo; la 1.0 rompió la API de la 0.x | activo | variable o beta | igual que LX | dos dependencias principales y Relate *alpha* | §1 (versiones y fechas); `relate_db-1.0.1.dist-info/METADATA` («Development Status :: 3 - Alpha») |

## A.3 Arquitecturas combinadas consideradas

Las 12 condiciones de la orden del propietario: (1) responsabilidades distintas; (2) aprovechan funciones reales; (3) no duplican la extracción; (4) no duplican la identidad; (5) no duplican las llamadas a la IA; (6) no duplican el almacenamiento ni la publicación; (7) interfaces públicas; (8) sin modificar las bibliotecas; (9) reducen el código propio; (10) mantienen el contrato; (11) ventaja real frente a una sola; (12) mantenible.

| Combinación | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | Resultado |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **LX + Graphiti (`add_triplet`)** | Sí | Sí | Sí | **No**: habría que corregir sus fusiones con identidad propia (homónimos, `blocked_merge_ids`) | **No**: 0-2 llamadas lógicas por triplete además de la extracción (medido: 1, la de fechas, que LX ya puede dar) | Parcial: almacén interno que hay que sincronizar con el canónico y con `CandidateLookup` | Sí | Sí | **No**: añade la sincronización y la corrección de identidades | **No**: homónimos y fechas que fallan en silencio | **No**: la identidad que aporta es justo la que hay que rehacer | Riesgo: Relate *alpha* y API recién rota | **Rechazada** |
| Identidad propia + Graphiti solo para aristas y almacén (nodos guardados antes con uuids propios, §1.1(2)) | Parcial | Débil: solo deduplicación e invalidación de aristas | Sí | Sí, pero solo porque Graphiti **no aporta** identidad | **No**: 0-2 llamadas por triplete más los embeddings de nombre y de hecho | **No**: almacén interno con su esquema, sincronizado con el canónico | Sí | Sí | **No**: añade adaptador, almacén y sincronización sin quitar código | Parcial: la invalidación propia choca con DT-12 | **No**: lo que aporta (deduplicar aristas) lo cubren los ids deterministas y la clave lógica del contrato | Riesgo: Relate *alpha*, embeddings, más memoria | **Rechazada** |
| Graphiti (`add_episode`) + alineador de LX | Parcial | Sí | Sí | No (igual que arriba) | No | Parcial | Sí | Sí | No: la paráfrasis de `fact` no se puede anclar (el alineador devuelve `None` en paráfrasis, **medido**) | No (G1, G2) | No | Riesgo | **Rechazada** |
| LX + LightRAG | No: ambos extraen, salvo `ainsert_custom_kg` | Débil | No | No | No | No | Sí | Sí | No | No | No | No (instala en ejecución) | **Rechazada** |
| LX + Neo4j GraphRAG | Solo el escritor (que es de B) o un extractor duplicado | Débil | No | — | No | No (escritor y APOC) | Sí | Sí | No | Parcial | No | Sí | **Rechazada** |
| LX + LlamaIndex PG | No: ambos extraen | Débil | No | — | No | No (almacén propio) | Sí | Sí | No | Parcial | No | Sí | **Rechazada** |

Conclusión: **ninguna combinación de dos bibliotecas aporta una ventaja real** frente a LangExtract sola. La única con una responsabilidad distinta, la identidad de Graphiti, es incompatible con el contrato en homónimos. Cuando se evita guardando antes los nodos, Graphiti deja de aportar identidad y solo añade almacén, embeddings y llamadas. Por eso se recomienda una sola biblioteca más un desarrollo propio acotado (§5), con su coste declarado honestamente.

## A.4 Comprobaciones prácticas (B02.2)

### A.4.1 Reparto previo del presupuesto y configuración

**Reparto registrado antes de la primera llamada** (05:32 CET): de los 60 min de B02, 40 para B02.2 y 20 reservados para B02.4. Los 40 se repartían así: C1 LangExtract 16, C2 Graphiti 18, C3 embeddings 2 y reserva 4.

**Revisión registrada antes de seguir** (05:53 CET), tras el fallo de la llamada 1 y al confirmar en código el descarte de Graphiti: C1 34, C2 0 (se comprueba sin inferencia), C3 0 (no se descargan embeddings) y reserva 7. El total de 40 y los 20 de B02.4 no cambiaron.

Contabilidad: un proxy local serializa las peticiones (una simultánea), registra cada una y rechaza las que superan su cuota. Se cuenta como consumo el tiempo de pared completo de cada petición, **incluida la carga en frío**: es un criterio conservador, porque la respuesta nunca llegó a separar la carga de la inferencia.

Configuración común:
- Entorno aislado con Python 3.13 del sistema: `langextract==1.7.2` y `graphiti-core[relate]==1.0.1`, que conviven sin conflictos (66 paquetes, 342 MB; `pip freeze` conservado fuera del repositorio).
- Variables de entorno: `LANGEXTRACT_DISABLE_PLUGINS=1`, `GRAPHITI_TELEMETRY_ENABLED=false`, sin claves de proveedores, `HF_HUB_OFFLINE=1` y un proxy HTTP(S) inexistente para cualquier destino que no fuera local. Así, cualquier intento de salida a la red habría fallado y quedado visible. **No se observó ninguno.**
- Modelo `qwen2.5:7b` (Q4_K_M) en el servidor de IA, con versión de Ollama 0.31.1.
- Fragmentos: calibración de B (`cal-12`, Quijote II-15, castellano, 1736 caracteres). El modo por obra no llegó a usarse.

### A.4.2 C1: LangExtract con `qwen2.5:7b` (no completada)

| Llamada | Hora | Petición | Resultado | Tiempo de pared | Tokens |
|---|---|---|---|---:|---|
| 1 | 05:35 | `lx.extract` sobre `cal-12:0`, `max_char_buffer` 2000, `num_ctx` 8192, `num_predict` 2048, `format: json` (6198 bytes) | Espera agotada (900 s) sin respuesta | 900,1 s | sin respuesta |
| 2 | 05:52 | Sonda mínima de carga en frío («Di hola.», `num_predict` 4, `num_ctx` 8192) | Espera agotada (900 s) sin respuesta | 900,1 s | sin respuesta |

**Diagnóstico (medido en el anfitrión del servidor de IA, sin modificar nada):**
- `/api/ps` estaba vacío antes y después de cada llamada.
- El proceso del modelo cargaba los pesos en memoria anónima (`--no-mmap`) a unos 1-2 MB/s. Su memoria residente fue de 1,22 GB a los 282 s, 1,34 GB a los 590 s y 1,51 GB a los 791 s. Los pesos ocupan 4,7 GB.
- Durante la carga, el núcleo consumía entre el 40 % y el 68 % de CPU. Había 150-300 MB libres de unos 9 GB de RAM, con 3,7 GB de caché de página, 395 MB de *swap* en uso y páginas enormes transparentes en `always`. Es compatible con una compactación de memoria, pero esto es una hipótesis, no algo verificado.
- Al agotarse la espera, Ollama abandona la carga y la siguiente petición empieza de cero.
- La llamada 1 quedó, además, **contaminada por A**: una búsqueda `find /` lanzada por A entre las 05:39 y las 05:46 saturó la CPU y el disco del mismo anfitrión, y a la vez corría un script de B. La llamada 2 se hizo sin esa contaminación y tampoco cargó el modelo en 15 min.

**Conclusión de C1:** con el estado actual del servidor de IA, **ninguna** biblioteca puede medirse, porque el modelo no llega a cargarse en 15 min. La tasa de alineación con el modelo real, los tokens por fragmento, los segundos por fragmento y la carga en frío **no están medidos**. No se hicieron más llamadas (encargo §7: es un problema de infraestructura). Queda pendiente la petición del §6.3.

**Hallazgo de configuración (verificado en código):** LangExtract envía `num_ctx = 2048` por defecto (`LX:langextract/providers/ollama.py:109`, `_DEFAULT_NUM_CTX`). Con un prompt de descripción, un ejemplo y un fragmento de 2000 caracteres, Ollama recortaría la entrada en silencio (**estimado**: no se ha medido). `GenerationRequest` no tiene `num_ctx` (`contracts/s9k_contrato/proveedores.py:69-75`). Lo fija la configuración del proveedor de B en `ProviderConfig.params` (`:42`; 8192 por defecto en `PERFIL_INICIAL`, `:52`), y debe ser coherente con `EngineSettings.max_context_tokens`. Si A necesitara controlarlo por petición, lo pediría según `CONTRATO.md` §4. Además, un `num_ctx` distinto entre clientes del mismo servidor obliga a recargar el modelo (estimado), un coste grave aquí.

### A.4.3 C2: Graphiti 1.0.1, resolución de homónimos (medida sin inferencia)

Montaje:
- Almacén embebido `RelateDriver(':memory:')`.
- Embebedor determinista de prueba, un vector por hash del texto, solo para que la API funcione sin modelo.
- Cliente generativo dirigido al proxy con cuota 0, de modo que toda llamada al modelo queda registrada y rechazada.

Prueba: un nodo «Felipe» (`Persona`, «Rey que gobierna Castilla») guardado con la operación pública del driver; después, `add_triplet` con otro «Felipe» (`Criado`, «Criado del molinero de la aldea») → «Tomasa».

| Medida | Resultado |
|---|---|
| ¿Se fundió el homónimo? | **Sí.** El origen resuelto de la arista es el uuid del rey, no el del criado enviado |
| Llamadas al modelo para decidir la fusión | **0**: fusión determinista por nombre exacto |
| Llamadas al modelo en la etapa de aristas | **1 lógica** (`extract_timestamps`; sin aristas candidatas no se llama a `resolve_edge`): 12 peticiones HTTP con los reintentos del cliente, todas rechazadas por la cuota 0 |
| Resultado de `add_triplet` con el modelo caído | Terminó «completado»: el fallo de la datación solo aparece como aviso en el registro. La deduplicación de aristas, en cambio, propaga el error (§1.1(5)) |
| Inferencia consumida | 0 s |

C2 se ejecutó **3 veces**, porque las dos primeras eran montajes fallidos del script: en la 1.ª `add_triplet` terminó con excepción en `decide_edge_against_candidates`, y en la 2.ª el script llamaba a un método inexistente. En total hubo 60 peticiones registradas y rechazadas, con 0 s de inferencia. El resultado de la tabla es el de la 3.ª.

No se midió la calidad de Graphiti con alias (por ejemplo, «Alonso Quijano» y «don Quijote»), porque exige el modelo real y embeddings. No cambia el veredicto: la fusión de homónimos ocurre antes y sin modelo.

### A.4.4 C1b: alineador de LangExtract sobre texto real (medido sin inferencia)

`lx.resolver.Resolver.align` aplicado al texto de `cal-12:0` con 12 salidas simuladas de un modelo:

| Caso | Estado del alineador | Posición | ¿Cita verificada por código (`texto[ini:fin] == cita`)? |
|---|---|---|---|
| «don Quijote» (1.ª) | `match_exact` | 46-57 | Sí |
| «el de los Espejos» | `match_exact` | 141-158 | Sí |
| «Sansón Carrasco», que solo aparece una vez | `match_fuzzy` | 585-600 | Sí (estado incoherente) |
| «don Quijote» (2.ª) | `match_exact` | 401-412 | Sí |
| «don Quijote» (3.ª) | `match_fuzzy` | **46-57, la posición de la 1.ª** | Sí, pero **en la aparición equivocada** (#664) |
| Tramo largo literal | `match_exact` | 572-672 | Sí |
| «Sanson Carrasco» (sin tilde) | `None` | — | No |
| Ortografía modernizada («extremo» por «estremo») | `match_fuzzy` | 0-77 | **No**: el tramo del texto difiere de la cita |
| Paráfrasis | `None` | — | No |
| Inventado | `None` | — | No |
| Tramo anterior en desorden | `match_fuzzy` | 21-41 | Sí |
| Tramo final | `match_exact` | 1708-1733 | Sí |

**Limitación del montaje:** las 12 salidas simuladas **no siguen el orden del texto**, y la fase exacta del alineador es monótona (`LX:langextract/resolver.py:615-630`, bloques «monotonically increasing»). Eso condiciona el estado `match_fuzzy` de «Sansón Carrasco» y, en parte, la posición de la 3.ª aparición. La incidencia #664 sigue confirmada aguas arriba con salidas ordenadas, pero el caso exacto de esta tabla depende del orden simulado.

Conclusiones medidas:
1. Lo inventado y lo parafraseado quedan **sin anclar**: es una base útil contra lo inventado.
2. El **estado** del alineador no es fiable: «Sansón Carrasco» es exacto y sale como `match_fuzzy`.
3. Una mención repetida puede recibir la **posición de otra aparición** (#664 reproducido), y la comparación de texto no lo detecta porque el texto coincide.
4. `match_fuzzy` puede devolver un tramo que no es la cita.

Por tanto, el motor necesita una **verificación de anclaje propia y pequeña**: comparar `texto[ini:fin] == cita` y asignar las apariciones repetidas por orden y contexto. Además, `anchor_verified` lo calcula el código, nunca el estado de LangExtract. Coste estimado: menos de 150 líneas.

### A.4.5 C3: embeddings

**No se descargó `qwen3-embedding:0.6b`** ni ningún otro modelo: la arquitectura recomendada no lo necesita (DP-11). No se cambió nada en el servidor de IA.

### A.4.6 Consumo acumulado

| Apartado | Asignado (revisado) | Consumido | Observación |
|---|---:|---:|---|
| C1 | 34 min | 30,0 min | 2 llamadas, ambas agotadas en la carga en frío; 0 tokens |
| C2 | 0 | 0 | 3 ejecuciones, 60 peticiones rechazadas por la cuota, 0 s de inferencia |
| C3 | 0 | 0 | — |
| Reserva | 7 min | 0 | — |
| Sondas del organizador | — | 11,7 min | Ver nota |
| **B02.2** | **40 min** | **41,7 min** | **Exceso de 1,7 min, declarado** |
| B02.4 | 20 min | 0 | Dispone de **18,3 min** (60 − 41,7) |

**Nota del organizador (registro, 19-12-2026):** con el anfitrión en reposo (sin agentes de A ni de B), el organizador hizo dos sondas mínimas de carga (`Hola`, `num_predict` 1). La de las 06:16 terminó a los 302 s **sin respuesta válida** y sin modelo cargado, lo que encaja con el límite de carga de Ollama, que por defecto es de 5 min (sin verificar: no hay acceso a su registro). La de las 06:22 se cortó a los 400 s sin respuesta. Se descuentan 11,7 min: **B02.2 queda en 41,7 de 40 min (1,7 min de exceso, declarado)**, y de los 60 de B02 quedan 18,3. El fallo de carga se reproduce, por tanto, **sin contención** de los equipos. El servidor de IA es además el mismo anfitrión desde el que trabajan los agentes (8 vCPU, unos 9 GB de RAM), y su disco da unos 32 MB/s en lectura directa (medido con `dd`, en solo lectura).

Errores: 2 esperas agotadas (`TimeoutError` a los 900 s). Carga en frío: no terminó en ningún caso (más de 900 s). Recursos: memoria residente del proceso del modelo de 1,5 GB como máximo, sin llegar a terminar la carga (§4.2).

## A.5 Arquitectura que recomendaba A (sustituida por la decisión del §1)

### A.5.1 Bibliotecas y responsabilidades

**Una sola biblioteca: `langextract==1.7.2`** (Apache-2.0). Es responsable de:
- la extracción por fragmento, con una llamada estructurada por `SourceChunk` (`max_char_buffer` ≥ longitud del fragmento y una pasada; nunca `extraction_passes` > 1, por la incidencia #645);
- devolver menciones, entidades, relaciones, atributos y eventos como tramos literales, con atributos en castellano. Entre esos atributos van sujeto, predicado, objeto, polaridad, modalidad, atribución, fecha literal y el nombre canónico que el texto haga explícito;
- su prompt lo forman la **descripción y los ejemplos neutrales en castellano**, como en su uso oficial, sin vocabulario de obra ni de género (AGENTS §3);
- el modelo se inyecta (`model=`) como un `BaseLanguageModel` que envuelve el `GenerativeModel` del `ProviderSet` de B. Así hay un solo presupuesto de concurrencia, un `num_ctx` fijado por configuración y ninguna llamada directa a Ollama desde la biblioteca.

**Desarrollo propio en `engine/`** (acotado, sin otra biblioteca):

| Componente propio | Responsabilidad | Por qué no lo da la biblioteca |
|---|---|---|
| Anclaje y evidencias | Verificar `texto[ini:fin] == cita`, reasignar las apariciones repetidas por orden, rechazar lo no literal, calcular `anchor_verified` y construir `Mention` y `Evidence` en coordenadas del documento (`char_start` del fragmento + posición) | Defectos medidos del alineador (§4.4) |
| Identidad | Dentro del fragmento: agrupar menciones por el atributo de nombre canónico y la evidencia. Entre fragmentos y documentos: `CandidateLookup.find` de B (bóveda), comparación normalizada **conservadora**. Coincidir en el nombre **no** basta: un nombre igual con tipo o contexto incompatible da `ambigua`. Adjudicación por el modelo solo para los casos ambiguos, con contexto literal. Respeto a `blocked_merge_ids`, emisión de `IdentityOperation` y alias solo con evidencia | Ninguna biblioteca revisada separa homónimos ni respeta las correcciones humanas |
| Afirmaciones, atributos, eventos y tiempo | Convertir las extracciones en `Claim` (código de predicado estable y `label_es`, rechazo de predicados genéricos), `Event` y `TemporalValue` (texto original; ISO solo si el calendario es gregoriano; si no, `desconocida`) | LX solo da atributos de texto libre |
| Verificación de soporte y decisión | `SupportCheck` por regla cuando sea determinista (la cita contiene sujeto, predicado y objeto; marcas de negación o modalidad) y, si no, **una** llamada de verificación por fragmento que agrupa sus afirmaciones. Aceptación automática conservadora, porque se exige una precisión ≥ 98 % sin vaciar el recobrado (DO-06) | Ninguna biblioteca verifica soporte |
| Lote, plazo y métricas | `KnowledgeBatch`, `parcial` con `chunk_ids_pending`, incidencias por errores de análisis (`suppress_parse_errors` contado, nunca silencioso), métricas calculadas por código y `validar_lote` antes de entregar | Contrato propio |

**Funciones de la biblioteca que se desactivan:** plugins (`LANGEXTRACT_DISABLE_PLUGINS`), `fetch_urls`, varias pasadas, la aceptación de `match_lesser` y `match_fuzzy` como anclaje verificado, y los proveedores de Google y OpenAI (no se configuran).

### A.5.2 Ventaja frente a las alternativas

Frente a una combinación, se evitan:
- un segundo almacén y su sincronización con el grafo canónico;
- un modelo de embeddings y su memoria en un anfitrión de unos 9 GB de RAM;
- 0-2 llamadas lógicas por triplete, más los embeddings;
- una identidad que funde homónimos.

Frente a un núcleo totalmente propio, LangExtract aporta la extracción estructurada y el alineador de tramos literales, que eran el punto débil de la V3 (anclaje), con una interfaz pública estable y sin estado.

**Coste honesto:** la identidad y la verificación de soporte son desarrollo propio. Es justo donde falló la V3 (F1 de relaciones del 7,3 %). El riesgo se acota así:
- reglas conservadoras (no fusionar por nombre sin evidencia);
- `ambigua` y `no_resuelta` permitidas por el contrato, en lugar de forzar una identidad;
- sin cascadas, glosarios ni perfiles;
- la evaluación de H1 la hace B.

### A.5.3 Flujo de datos `SourceChunk` → `KnowledgeBatch`

```text
SourceChunk (B) ─► comprobar versión, bóveda y privacidad (puede_enviar)
  ─► LangExtract.extract(Document(chunk.text), descripción + ejemplos neutros, model=GenerativeModel de B)
       → Extraction[clase, cita, char_interval, atributos]
  ─► anclaje propio: cita literal verificada; posiciones + chunk.char_start; apariciones repetidas
       → Mention, Evidence(anchor_verified)
  ─► identidad: grupos dentro del fragmento → CandidateLookup.find(vault, nombres) → reglas
       conservadoras → (solo ambiguos) adjudicación por el modelo con contexto
       → Entity, IdentityOperation, Mention.resolution
  ─► afirmaciones: Claim (predicado código + label_es, polaridad, modalidad, atribución, TemporalValue), Event
  ─► soporte y decisión: SupportCheck (regla | una llamada de verificación por fragmento) → Decision
  ─► KnowledgeBatch + métricas + incidencias → validar_lote(batch, chunks) → entrega a B
```

Datos intercambiados: solo los DTO del contrato y las `Extraction` de LangExtract dentro del motor. No hay estado persistente propio: la memoria entre lotes es el grafo canónico, consultado a través de `CandidateLookup`, más `PriorContext`.

### A.5.4 Componentes reutilizados y por desarrollar

- **Del contrato** (no se copian, se importan): `s9k_contrato.ids` (`derive_id`), los DTO, `validar_lote`, `es_publicable` y `puede_enviar`.
- **De `legacy/v3/`:** **ninguno del núcleo semántico**, que estaba clasificado como «Sustituir» (`INVENTARIO_REUTILIZACION.md` §3). Como mucho, y solo si en B02.4 se demuestra útil y genérico, se copiarían listas de marcas de negación y modalidad en castellano de `legacy/v3/data-engine/app/knowledge_v3/extraction/cues.py@v3-archivada`, citando el origen. Ese fichero no está revisado y no es un compromiso.
- **Por desarrollar:** los cinco componentes del §5.1.

### A.5.5 Dependencias, recursos y modelos

- **Dependencias:** `langextract==1.7.2` y las transitivas observadas (`google-genai==3.12.0`, `google-cloud-storage==3.18.2`, `pandas==3.1.2`, `numpy==2.5.5`, `aiohttp==3.14.5`, `requests==2.34.2`, `absl-py==2.5.1`, `ml_collections==1.1.0`, `regex`, `PyYAML==6.0.5`, `tqdm`, `more-itertools`, `python-dotenv`, `pydantic==2.14.4`). Requiere un lock con hashes en B02.4. Hay que comprobar que `pydantic` sea compatible con `s9k_contrato` (`>=2.7,<3`): lo es en la prueba. Las dependencias de Google son peso muerto, no salida de red.
- **Recursos:**
  - **Modelos:** solo `qwen2.5:7b`, sin embeddings, reranker, visión ni descargas automáticas.
  - **Almacenamiento:** ninguno propio.
  - **Servicios añadidos:** ninguno.

### A.5.6 Esfuerzo y rendimiento esperado

**Esfuerzo estimado** (jornadas de A):

| Componente | Jornadas |
|---|---:|
| Adaptador de LX y modelo inyectado | 1,5 |
| Anclaje y evidencias | 1,5 |
| Afirmaciones, atributos, eventos, tiempo y castellano | 2,5 |
| Identidad (rango 3-6 según el recobrado alcanzado en la comprobación mínima) | 3,5 |
| Soporte y decisión | 2,5 |
| Lote, plazo, continuación y métricas | 1,5 |
| T02/T03 y comprobación mínima | 1,5 |
| **Total** | **≈ 14,5 (rango 14-17)** |

**Rendimiento esperado: ESTIMADO, no medido** (§4.2):
- **Por llamada de extracción** de un fragmento de 2000 caracteres: unos 1500-2500 tokens de entrada (descripción, un ejemplo y el texto) y 600-1500 de salida.
- **Por fragmento**, con un 7B Q4 en 8 vCPU sin GPU (orden de magnitud, sin medir aquí): 1 llamada de extracción, como mucho 1 de verificación y alguna adjudicación ocasional. Supone unos **2-7 min por fragmento**.
- **Ventana de H1:** los 48 fragmentos de calibración llevarían entre 1,6 y 5,6 h. **No cabría en la ventana de 2 h** salvo en el extremo bajo.

Mitigaciones dentro de la arquitectura: un solo ejemplo corto, salida acotada (`num_predict` según `EngineSettings`), verificación agrupada por fragmento y verificación por regla siempre que sea posible. Si no basta, el contrato prevé que se entregue `parcial` con continuación (CA-07). **CA-07 y los umbrales no cambian** (DO-08, DT-13), y el tamaño del corpus de H1 **no se ajusta a la tecnología**. **Este es el riesgo principal**, y vale para cualquier arquitectura con un modelo de 7B en CPU.

### A.5.7 Riesgos pendientes

1. **Rendimiento sin medir** y servidor de IA que no carga el modelo en 15 min (§4.2, §6.3).
2. **Calidad de la extracción en castellano y francés con 7B:** alineación real, sujetos y objetos en atributos, y polaridad, modalidad y atribución. No medida.
3. **Identidad propia:** es el riesgo de repetir la V3, y tiene **dos caras**:
   - **Precisión ≥ 95 %:** se mitiga con reglas conservadoras y los estados `ambigua` y `no_resuelta`, sin glosarios.
   - **Recobrado ≥ 75 %:** la misma prudencia puede dejar sin vincular alias, títulos y referencias. Además, `CandidateLookup.find` solo busca por nombres (`contracts/s9k_contrato/motor.py:39`), así que un alias no documentado ni presente en el fragmento no se encuentra.

   Por eso la adjudicación por el modelo, con contexto, debe cubrir los alias y títulos plausibles, no solo los empates. El esfuerzo de identidad lleva un rango de 3 a 6 jornadas.
4. **Pérdidas silenciosas de LangExtract:** `suppress_parse_errors` y #664. Se contabilizan como incidencias y se corrige el anclaje en código.
5. Las dependencias de Google son peso y superficie, aunque no se usen.

## A.6 Plan de B02.4 que proponía A (sustituido por la especificación)

### A.6.1 Orden de trabajo

1. Crear `engine/` con un lock de dependencias (`langextract==1.7.2` y sus transitivas fijadas), el adaptador de modelo sobre `ProviderSet` y el `num_ctx` tomado de la configuración del proveedor (§4.2).
2. Anclaje y evidencias, con pruebas deterministas sobre los casos del §4.4.
3. Afirmaciones, eventos y tiempo, más el castellano y el rechazo de predicados genéricos.
4. Identidad conservadora con `CandidateLookup` de prueba (`engine/tests/`): homónimos, alias con evidencia y `blocked_merge_ids`. Criterio de prueba:
   - los homónimos de tipo o contexto distinto no se fusionan;
   - los alias y títulos documentados en la misma bóveda se vinculan (`vincular_mencion` o `fusionar` con evidencia), también si llegan por `CandidateLookup` con otro nombre;
   - un par separado por una persona nunca se vuelve a fusionar.
5. Soporte, decisión, lote, plazo y métricas, y `validar_lote` sin violaciones.
6. T02 y T03, pocas y útiles. Grupo 2 del CI en verde.

### A.6.2 Comprobación mínima

Con los **18,3 min** disponibles de B02: 3-5 fragmentos de calibración, para medir llamadas, tokens, segundos por fragmento, carga en frío, la tasa de anclaje verificado y la validez del lote. No es la evaluación de H1.

### A.6.3 Peticiones de autorización

Al organizador, y a través de él al propietario:

**a) Carga en frío del servidor de IA**
- **Motivo:** `qwen2.5:7b` no carga en 15 min, con alta presión de memoria en el anfitrión.
- **Alternativas:** que el responsable de infraestructura lo diagnostique (A no toca nada), o hacer las mediciones cuando el modelo esté ya cargado por otra tarea coordinada con B.
- **Coste:** tiempo de operación.
- **Riesgo:** si no se resuelve, H1 tampoco podrá ejecutarse.
- **Archivos afectados:** ninguno del repositorio.

**b) Medición de rendimiento**
- **Motivo:** el riesgo principal de esta selección está sin medir.
- **Propuesta:** hacer la comprobación mínima de B02.4 con los 18,3 min disponibles, solo cuando el servidor cargue el modelo (petición a).
- **Alternativa:** aprobar B02.3 con el rendimiento como riesgo abierto.
- **Archivos afectados:** ninguno.

## A.7 Confirmación

- No se ha empezado ninguna adaptación ni implementación definitiva.
- No se ha creado nada en `engine/` ni se ha modificado ninguna biblioteca.
- Los scripts de comprobación, los registros crudos y los entornos virtuales están **fuera del repositorio**. El entorno `venv-a-combo` (342 MB) se conserva hasta la aprobación de B02.3, por si hacen falta aclaraciones, y se elimina después.
- No se ha descargado ningún modelo ni se ha cambiado ninguna configuración del servidor de IA.
- No se ha usado el Neo4j de producción ni ningún servicio nuevo.
- No se ha consultado ningún gold ni material reservado.
