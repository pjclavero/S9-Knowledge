# Viabilidad de Graphiti: ficha técnica y riesgos para B02 y H1

Material de entrada del Equipo A para B02.1 (DT-13). **Antecedente: Graphiti no se incorpora (DO-12).** Era uno de los candidatos (DO-10): esta ficha dice qué comprobar, no qué concluir, y su §4 solo se aplica si Graphiti forma parte de la arquitectura aprobada en B02.3.

**Origen.** Lectura del código de `graphiti-core` en la etiqueta `v1.0.1` (publicada el 17-12-2026), hecha el 19-12-2026 sin instalar ni ejecutar nada. Las rutas citadas son de `github.com/getzep/graphiti` en esa etiqueta. Lo marcado **(no verificado)** debe medirlo A.

## 1. Datos básicos

| Aspecto | Hecho |
|---|---|
| Versión | 1.0.1. **La 1.0 rompe la API de la 0.x**: `graph_driver` y `group_id` son obligatorios, el modelo se configura con `llm_runtime` y `update_communities` ya no existe. Muchos ejemplos publicados no sirven |
| Licencia | Apache-2.0 (compatible con DP-01; se respeta su atribución) |
| Python | ≥ 3.11 |
| Dependencias base | `neo4j>=5.26`, `openai>=1.91`, `posthog>=3`, `pydantic>=2.11.5`, `httpx`, `numpy`, `tenacity`, `python-dotenv`. Se instalan `openai` y `posthog` aunque no se usen |
| Entrada | `add_episode(name, episode_body, source_description, reference_time, …, group_id=…)` y `add_episode_bulk(…)` |
| Salida | `AddEpisodeResults`: episodio, nodos, aristas y comunidades |
| Backends | Neo4j (`Neo4jDriver(uri, user, password, database='neo4j')`), FalkorDB, FalkorDBLite (embebido, Python ≥ 3.12), Neptune y Relate (embebido) |

## 2. Modelo de datos en Neo4j

- **Nodos:** `Entity` (más la etiqueta del tipo personalizado), `Episodic`, `Community` y `Saga`.
- **Relaciones:** `RELATES_TO`, `MENTIONS`, `HAS_MEMBER`, `HAS_EPISODE` y `NEXT_EPISODE`.
- **Arista `EntityEdge`:** `name`, `fact` (paráfrasis), `fact_embedding`, `episodes` (uuid de origen), `valid_at`, `invalid_at`, `expired_at`, `created_at` y `attributes`.
- **Índices:** de rango sobre `uuid`, `group_id` y `name`, y fulltext. **No crea índices vectoriales**: calcula la similitud por fuerza bruta con `vector.similarity.cosine`. Tampoco crea restricciones de unicidad.
- **Neo4j Community 5.x:** compatibilidad esperable pero **(no verificada)** para fulltext y `vector.similarity.cosine`.

## 3. Choques con el contrato y qué debe medir A

| # | Riesgo | Evidencia en el código | Contrato afectado | Qué medir o resolver en B02 |
|---|---|---|---|---|
| G1 | **Sin cita ni posiciones:** `fact` es una paráfrasis; el prompt pide no citar literalmente | `prompts/extract_edges.py` | `Evidence` (v1 §5.3) | Proporción de hechos que A puede anclar a una cita exacta del episodio, y coste de hacerlo |
| G2 | **Sin polaridad, modalidad ni atribución** | `edges.py` | `Claim.polarity`, `modality`, `attribution` | Cuántas negaciones, hipótesis y afirmaciones de personajes salen como hechos afirmativos |
| G3 | **Graphiti decide por su cuenta:** invalida, fusiona y resume en su grafo con un modelo de 7B | `utils/maintenance/edge_operations.py` (`resolve_edge`) | DT-12, escritor único | Que ninguna decisión de Graphiti llegue publicada sin pasar por el `KnowledgeBatch` y su validación |
| G4 | **Relaciones en inglés MAYÚSCULAS** por defecto (`WORKS_AT`), prompts en inglés | `prompts/extract_edges.py` | CA-01 | Castellano real con `prompt_overrides` o `custom_extraction_instructions`, y su coste de mantenimiento |
| G5 | **Tiempo solo gregoriano ISO 8601:** sin año completo pone el 1 de enero y lo que no se puede leer como fecha se descarta | `prompts/extract_edges.py`; `edge_operations.py` | `TemporalValue` | Fechas inventadas en calendarios ficticios o en novelas sin año |
| G6 | **Salida estructurada con modelos pequeños:** el propio README advierte de fallos; hay incidencias abiertas con modelos locales (aristas sin fechas, errores de validación) | README; incidencias #1909, #912, #2354 | Estabilidad | Tasa de respuestas inválidas con `qwen2.5:7b` en modo `json_schema` y en `json_object` |
| G7 | **Coste por episodio:** unas 4 + 2N llamadas al modelo (N = hechos), más las de resumen y atributos | Lectura de `node_operations.py` y `edge_operations.py` **(no medido)** | CA-07 (2 h por trabajo) | Llamadas, tokens y segundos reales por fragmento en 8 vCPU |
| G8 | **Salidas externas por defecto:** telemetría PostHog activada (opt-out) y clientes de OpenAI para el modelo, los embeddings y el reranker si no se pasan otros | `telemetry/telemetry.py`; `graphiti.py` | DT-15, AGENTS §4 | `GRAPHITI_TELEMETRY_ENABLED=false` obligatorio, pasar los tres clientes explícitos y probar sin acceso a internet |
| G9 | **Embeddings obligatorios:** sin un modelo de embeddings local no hay deduplicación ni búsqueda. El servidor de IA solo tiene `qwen2.5:7b` | `embedder/` | DP-11 | Modelo necesario, su tamaño y su tiempo |
| G10 | **Aislamiento solo lógico** (`group_id`) dentro de una base. Una consulta sin `group_id` mezcla bóvedas | `search/`, `node_operations.py` | CA-04, DT-12 | `group_id` por bóveda y versión; prueba A/B de aislamiento en su almacén de candidatos (DP-12) |
| G11 | **Reranker:** el de por defecto llama a OpenAI; el local (BGE) descarga un modelo de Hugging Face | `cross_encoder/` | DT-15, AGENTS §4 | Usar RRF (por defecto en la búsqueda) y no descargar nada sin autorización |

## 4. Cómo se usa, si se usa

1. Un `group_id` por bóveda y versión de configuración, nunca compartido.
2. Telemetría desactivada y cliente generativo, de embeddings y reranker pasados de forma explícita desde el `ProviderSet` del contrato.
3. Almacén de candidatos según DP-12, **nunca** el grafo canónico de VM105 antes de H1.
4. A convierte el resultado en un `KnowledgeBatch`: ancla cada hecho a una cita exacta (G1), fija polaridad y atribución (G2), etiqueta en castellano (G4), conserva el tiempo original (G5) y valida con `validar_lote`.
5. Si G1, G2 o G6 no tienen solución con coste razonable, A lo presenta en H1 como incompatibilidad, con la alternativa (núcleo propio con las primitivas reutilizables de la V3) y su coste. No se cambia el contrato para acomodar a Graphiti.

Queda **no verificado**: el soporte exacto en Neo4j Community 5.x, el soporte de `logprobs` en Ollama y la latencia real.
