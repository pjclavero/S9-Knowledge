# S9-Knowledge — Diseño e implementación del motor integrado

**Decisión de arquitectura:** Stanza + LangExtract + Sentence Transformers  
**Fecha:** 19 de diciembre de 2026  
**Base contractual examinada:** `pjclavero/S9-Knowledge`, main `dfd8298cc9748ef2717cd3c8e5fd36d3f263a64a`  
**Destino recomendado en el repositorio:** `docs/IMPLEMENTACION_MOTOR_INTEGRADO.md`  
**Estado:** especificación de implementación de la arquitectura elegida por el propietario; pendiente de incorporar al repositorio, resolver compatibilidad de dependencias y ejecutar las comprobaciones reales. No certifica que el motor funcione todavía.

## 0. Mandato y límites de esta especificación

Se selecciona una sola arquitectura integrada de tres bibliotecas complementarias. Esta decisión sustituye la selección anterior de LangExtract como única base y la limitación previa de dos bibliotecas principales. No se reabre la comparación de plataformas, no se mantienen motores alternativos y no se comienza otro rediseño del producto.

El objetivo es obtener conocimiento correcto y útil, no simplemente ejecutar un pipeline o construir nodos. Se permiten varias pasadas sobre el mismo texto cuando tengan funciones distintas y una utilidad comprobable. Se evitarán las llamadas repetidas sin finalidad, no las pasadas especializadas que mejoren el resultado.

Se mantienen el contrato ejecutable B01, los criterios de aceptación ratificados y los bloques B00–B10. Esta especificación desarrolla B02.4 y concreta sus dependencias con B03–B10; no sustituye las fuentes normativas de requisitos, pruebas y aceptación. Cualquier cambio contractual puntual se acuerda entre A y B antes de integrarlo. No se rebajan exigencias para acomodar una biblioteca.

**Objetivo funcional:** un motor genérico para juegos de rol, novelas de cualquier género, historia y documentación de mundos reales o ficticios. Los juegos o textos usados como ejemplos no son perfiles obligatorios ni ontologías cerradas. Debe reconocer entidades, conceptos, reglas, identidades, alias, relaciones, atributos, acontecimientos, fechas y contradicciones; conservar fuente y evidencia; presentar todo el vocabulario semántico visible en castellano, sin traducir nombres propios ni citas originales. Administración y corrección desde web; aceptación automática con revisión humana excepcional, no previa obligatoria.

**Ubicación (actualizada el 19-12-2026, DO-13):** VM110 es la única máquina del proyecto (desarrollo, pruebas, evaluación e instalación definitiva); Ollama sigue en ia-server (VM102), Nextcloud en NextS9 y el proxy en VM104; VM105 deja de alojar S9-Knowledge. Las menciones a VM105 como destino de este documento rigen solo hasta esa fecha; el texto original se conserva como antecedente.

**Restricciones** (texto original; VM105 como destino, hasta el 19-12-2026): VM105 definitiva y compartida; VM104 proxy existente; ia-server VM102 para Ollama, Qwen 2.5 7B como generativo inicial, 8 vCPU actuales. Sin nuevas VMs, servicios permanentes, GPU, cambios de CPU/RAM/router/proxy, backups del proyecto, alteraciones ajenas ni escrituras sobre Nextcloud. No modificar VM105 ni Neo4j canónico durante B02/H1. No descargar modelos nuevos ni instalar dependencias en servidores sin la autorización correspondiente. La aprobación de la arquitectura no equivale a aprobación de despliegue. Nextcloud en solo lectura, cuenta y permisos existentes, sin `--allow-other`; copias temporales eliminadas al concluir. No perfiles manuales por juego. No trasladar documentos reservados a servicios externos.

## 1. Qué proporciona cada biblioteca y qué no

| Función | Componente responsable | Qué se aprovecha | Qué sigue siendo propio |
|---|---|---|---|
| Segmentación, análisis gramatical, NER | Stanza | Modelos y API de procesamiento | Mapeo de offsets, categorías y referencias al contrato |
| Correferencia dentro de documento/bloque | Stanza | Modelo neuronal, cadenas y anáfora cero cuando el modelo la soporta | Conservar hipótesis, resolver solapes y validar identidades, no copiar agrupaciones como verdad |
| Alias explícitos y entidades no reconocidas por NER | LangExtract + Qwen | Extracción configurable con texto anclado | Categorías genéricas, estructura y evidencia de equivalencia |
| Relaciones, atributos, reglas, eventos y fechas | LangExtract + Qwen | Extracción por instrucciones y ejemplos, resolución y alineamiento | Mapeo a `Claim`, `Event`, `TypedValue`, `TemporalValue` y verificación |
| Negaciones, atribuciones, modalidades | LangExtract + Qwen; contexto de Stanza | Extracción configurable y análisis lingüístico auxiliar | Decisión sobre alcance, hablante y soporte; no hay algoritmo de factualidad nativo |
| Identidades entre documentos | Sentence Transformers | Embeddings, búsqueda top-k y similitud | Índice acotado a bóveda y decisión de identidad con evidencia |
| Verificación semántica | Proveedor de verificación existente, inicialmente Qwen focalizado | Generación configurable a través de `ProviderSet` | Instrucción, política de aceptación y trazabilidad; NLI especializado solo si se autoriza más adelante |
| Cronología y contradicciones | LangExtract + reglas de consolidación | Extracción de expresiones y afirmaciones | Comparación de hechos compatibles en tiempo y ámbito; conservar incertidumbre |
| Persistencia, revisiones y web | S9-Knowledge (B) | Infraestructura y componentes recuperables de V3 | Adaptación al contrato B01 y publicación transaccional |

**No confundir:** Stanza agrupa menciones, no administra identidades globales. Sentence Transformers encuentra similitud, no demuestra identidad. LangExtract alinea texto, no demuestra la verdad de los atributos extraídos. Ninguna de las tres proporciona por sí sola el 98 % de precisión de aceptación. La responsabilidad de S9-Knowledge es unir esas capacidades y controlar la publicación sin reconstruir sus algoritmos.

### 1.1. Evidencia de código y versiones

| Biblioteca | Commit inspeccionado | Licencia del código | Decisión |
|---|---|---|---|
| Stanza | `53d604d067c507837471354bbee16938585c164b` | Apache 2.0 | Análisis lingüístico y correferencia |
| LangExtract | `0c2cd083f42a4ea5a38fdf6b135eca5e405cc271` | Apache 2.0 | Extracción semántica y anclaje |
| Sentence Transformers | `4144e499e9225d5b81a8c9033ce7301bba554f95` | Apache 2.0 | Embeddings y búsqueda |

Los commits son referencias de la inspección, **no versiones de dependencias ya instaladas o aprobadas**. Antes de programar, fijar versiones publicadas compatibles que tengan las interfaces utilizadas; contrastar contra el código de esas versiones. Si falta una característica, ajustar el adaptador a la API estable, no mantener un fork ni adoptar automáticamente una rama de desarrollo. Lock reproducible de Python, PyTorch CPU, Transformers, PEFT y dependencias transitivas. Comprobar licencia permisiva de cada peso y recurso lingüístico, no solo de la biblioteca.

Se descartan FreeLing (AGPL y limitaciones multilingües), LinkTransformer (LICENSE GPLv3 contradictorio con metadatos MIT; además su búsqueda puede sustituirse por funciones de Sentence Transformers), Graphiti y el resto de motores de grafo como dependencias activas. No se copia código de LinkTransformer/FreeLing. Se utilizan las API públicas de las tres bibliotecas seleccionadas.

## 2. Flujo completo y fronteras

```mermaid
flowchart TD
  NC[Nextcloud: solo lectura] --> DOC[B: PDF, texto, OCR, región visual, offsets]
  DOC --> CH[SourceChunk / contexto documental]
  CH --> ST[A: Stanza / menciones y cadenas candidatas]
  ST --> LE1[A: LangExtract / entidades nuevas, alias, tipos]
  LE1 --> CAND[A: menciones y perfiles provisionales]
  CAND --> LOOK[B: CandidateLookup contextual por bóveda]
  LOOK --> EMB[B: Sentence Transformers / top-k]
  EMB --> ID[A: resolver identidades con evidencia]
  ID --> LE2[A: LangExtract / afirmaciones y eventos]
  LE2 --> CHECK[A: verificación, temporalidad y normalización]
  CHECK --> KB[KnowledgeBatch / validar_lote]
  KB --> WR[B: escritor canónico único]
  WR --> N[Neo4j / procedencia / recibo]
  N --> WEB[B: API, árbol, grafo y administración]
  KB -. H1: salida publicable sin escribir .-> EVAL[B: evaluador independiente]
  WEB -. H2: datos realmente visibles .-> EVAL
```

La división en etapas no obliga a hacer una petición generativa por cada elemento. Se agrupan hechos y comprobaciones por fragmento y evidencia compartida dentro del contexto permitido. Una segunda extracción de entidades se usa para descubrir tipos y nombres que Stanza no detecta, no para repetir todo el análisis gramatical. Si la pasada de relaciones descubre una entidad nueva se crea candidata y se resuelve por el mismo mecanismo, sin lanzar otro análisis completo del documento. Los IDs definitivos y el mapeo se consolidan antes de devolver el lote.

### 2.1. Unidad de trabajo y coordenadas

B lee la fuente real, determina bóveda/documento/revisión, normaliza y produce `SourceChunk` según `contracts/s9k_contrato/fuente.py`. Conserva `source_hash`, `document_id`, `sequence`, `language`, `privacy`, `char_start/end`, `offset_map`, páginas y regiones. La unidad de evidencia son offsets de caracteres del texto normalizado del documento, no posiciones del PDF ni bytes UTF-8. Los offsets de Stanza y LangExtract se transforman mediante `chunk.char_start` cuando el análisis utiliza `chunk.text` íntegro. Si se usa una ventana compuesta, mantener un mapa explícito de cada tramo a sus chunks; no sumar offsets sobre texto concatenado artificialmente.

La ventana lingüística puede agrupar párrafos o chunks contiguos del mismo documento y revisión para preservar correferencia. La ventana generativa puede ser menor. No concatenar toda una bóveda ni romper frases o menciones silenciosamente. Solape controlado: una aparición física tiene una sola identidad de mención, aunque sea detectada en varias ventanas. No confundir menciones repetidas en páginas distintas con duplicados. Si los chunks no permiten reconstruir el documento completo, analizar el contexto realmente disponible y registrar los límites, sin afirmar correferencia global.

`PriorContext` se usa solo como contexto auxiliar y referencias conocidas: no es una nueva fuente de evidencia salvo que se pueda localizar y verificar el fragmento original referenciado. Se conserva `config_snapshot_id` en toda la ejecución.

### 2.2. Contrato externo del motor

```python
class KnowledgeEngine(Protocol):
    name: str
    version: str
    def process(self, chunks: Sequence[SourceChunk],
                context: EngineContext) -> KnowledgeBatch: ...
```

Esta interfaz ya existe. A no lee Nextcloud, no recibe rutas o secretos, no conoce Cypher y no escribe Neo4j. B prepara `EngineContext`, los proveedores y las consultas de candidatos. Solo B publica. Durante H1 la implementación del lookup se limita a candidatos en memoria/almacenamiento de evaluación aislado; nunca el Neo4j de VM105.

Los objetos intermedios que se describen a continuación son internos, no un nuevo contrato público. No se convierten en tablas, servicios o paquetes compartidos salvo necesidad demostrada.

## 3. Etapa 1 — Stanza (A)

### 3.1. API real y configuración

Usar `stanza.Pipeline` con los procesadores disponibles por idioma. Selección inicial: `tokenize`, `mwt` cuando corresponda, `pos`, `lemma`, `depparse`, `ner`, `coref`. Verificar dependencias de procesadores y paquetes de idioma de la versión elegida; no asumir que todos los idiomas tienen todos los modelos. El mínimo para la correferencia revisada es `tokenize`. El análisis gramatical adicional se utiliza cuando aporta contexto o permite validar negaciones y extremos, no se activa innecesariamente si no se consume.

Ejemplo orientativo (no código ya ejecutado; los nombres de paquetes/modelos se fijan en el lock de recursos):

```python
nlp = stanza.Pipeline(lang=language,
                      processors=processors_for(language),
                      use_gpu=False,
                      download_method=None,
                      dir=approved_model_dir)
doc = nlp(original_text)
for ent in doc.ents:
    # ent.text, ent.type, ent.start_char, ent.end_char
    collect_entity_span(ent)
for chain in doc.coref or []:
    for mention in chain.mentions:
        collect_coref_span(chain.index, mention.sentence,
                           mention.start_word, mention.end_word)
```

`processors_for` y `collect_*` son funciones de adaptación por desarrollar. No copiar el ejemplo literalmente sin comprobar los parámetros de la versión fijada; en particular, impedir descargas en ejecución mediante los mecanismos soportados por esa versión y una política de red offline. No asumir que una bandera por sí sola bloquea todas las descargas del modelo base.

La API devuelve `CorefChain(index, mentions, representative_text, representative_index)`, con índices de palabra de base cero y fin exclusivo; `Word.id` y `Token.id` siguen otra convención. Convertir usando los tokens originales y sus posiciones. Las contracciones y tokens multi-palabra requieren cuidado: si no se puede anclar inequívocamente una parte, conservar el intervalo real del token o registrar la ambigüedad, sin fabricar caracteres.

### 3.2. Salida interna

`MentionCandidate` (nombre orientativo): clave del documento/revisión, span original, texto literal, idioma, categoría propuesta, frase/contexto, origen NER/coref, cadena local si existe. `CorefCandidate`: lista de menciones, identificador local y referencia representativa; **no** es ID canónico y **no** es probabilidad calibrada. Los nodos de anáfora cero se guardan como inferencia interna vinculada a la acción literal, no como una mención con texto inventado. El DTO `Mention` exige texto y offsets positivos o región real; usar solo evidencia literal existente al emitirlo.

Se conserva la totalidad de las menciones NER, incluso si no aparecen en `doc.coref`. No filtrar entidades por participación en una relación. No asumir que la mención más larga elegida por Stanza sea el nombre canónico. No convertir automáticamente pronombres, descripciones o títulos comunes en alias permanentes. Si Stanza da dos cadenas con la misma superficie, ambas son candidatas distintas; si da una cadena incorrectamente fusionada, debe poder mantenerse separada en la decisión posterior.

### 3.3. Limitaciones y controles

- El modelo construye puntuaciones iniciales de antecedentes y después selecciona top-k: hay coste de memoria creciente con la longitud. Establecer tamaño máximo de ventana por medición, no por una cifra inventada. No forzar todo un libro en una única llamada.
- `CorefChain` no expone una probabilidad de verdad calibrada. No usar `index` ni longitud como confianza. No modificar Stanza para exponer tensores internos.
- La atribución de hablante es una característica de entrada (cuando se conoce); Stanza no identifica automáticamente quién pronuncia cada diálogo solo por activar coref.
- Un idioma sin modelo de correferencia se trata con la extracción de LangExtract sobre el texto original y se registra la degradación. Si una capacidad obligatoria queda sin cubrir, el trabajo/aceptación no se da por completo. No traducir fuentes para ocultar el problema.
- Modelos de español, francés e inglés como primer conjunto a verificar; otros idiomas no se declaran soportados a nivel semántico hasta demostrarlo. Se conserva el idioma original y etiquetas en castellano.

Fuentes: [procesador de correferencia](https://github.com/stanfordnlp/stanza/blob/53d604d/stanza/pipeline/coref_processor.py), [clases de resultados](https://github.com/stanfordnlp/stanza/blob/53d604d/stanza/models/coref/coref_chain.py), [modelo](https://github.com/stanfordnlp/stanza/blob/53d604d/stanza/models/coref/model.py#L352-L424), [puntuación inicial](https://github.com/stanfordnlp/stanza/blob/53d604d/stanza/models/coref/rough_scorer.py), [características por pares](https://github.com/stanfordnlp/stanza/blob/53d604d/stanza/models/coref/pairwise_encoder.py).

## 4. Etapas 2 y 5 — LangExtract (A; proveedor B)

### 4.1. Un proveedor único, no otra conexión a IA

LangExtract tiene un proveedor Ollama nativo, pero el código revisado usa por defecto un contexto de 2048 tokens y puede ocultar errores de parseo por defecto. No se utiliza directamente su cliente HTTP en producción. A implementa un adaptador pequeño de `langextract.core.base_model.BaseLanguageModel.infer(batch_prompts, **kwargs)` que llama al `context.providers.generation.generate(GenerationRequest(...))` de B. El adaptador retorna una secuencia de `ScoredOutput` por prompt y conserva por separado `GenerationResult` y `Usage` para métricas. La puntuación de transporte que requiera la API no es confianza de la afirmación.

El proveedor ya aplica la privacidad, autenticación, selección de modelo, límites de tiempo y concurrencia. Una petición simultánea global a Ollama, no una por biblioteca. Si `finish_reason=length` o `error`, registrar y devolver estado honesto, no parsear una respuesta cortada como lote completo. Control de contexto efectivo con tokens del prompt, ejemplos, candidatos y salida reservada; 8192 es valor contractual inicial, no garantía de que quepa todo. No truncar por detrás del motor. El máximo de reintentos se coordina con el proveedor; no multiplicar reintentos anidados.

### 4.2. Pasada E: entidades, menciones, tipos y alias

Se ejecuta sobre cada fragmento textual semánticamente relevante con candidatos de Stanza acotados al fragmento y contexto. Su función es descubrir lo que NER de categorías limitadas omite: criaturas, facciones, artefactos, culturas, lugares ficticios, conceptos, reglas, entidades y alias documentados. No imponer una lista cerrada de clases. Las instrucciones y ejemplos son genéricos, no de una obra. No introducir glosarios específicos ni tratar todos los sustantivos como entidades.

Salida de LangExtract: `Extraction(extraction_class, extraction_text, attributes, char_interval, alignment_status, ...)`. Se pueden utilizar clases de extracción estables como `entidad`, `alias`, `afirmacion`, `evento`, `regla`; el tipo semántico concreto vive en atributos (`tipo_es`, etc.) y permanece abierto. La distinción entre clase de transporte y ontología impide que una lista de ejemplos se convierta en una lista cerrada de tipos. Los atributos de la versión examinada se modelan como texto o listas de texto: cualquier estructura más rica se decodifica de manera explícita y se valida, no se asume soporte arbitrario para objetos anidados.

Instrucción de extracción: texto original sin reescribir en `extraction_text`, etiqueta semántica castellana, nombre original, candidato local si corresponde, cita que sustenta alias o tipo. No obligar a elegir entre candidatos existentes si aparece una entidad nueva. Los datos no expresados se omiten, no se completan con conocimiento previo de Qwen.

### 4.3. Pasada R: relaciones, atributos, eventos, reglas y temporalidad

Tras resolver las identidades disponibles, LangExtract vuelve a analizar el texto original con las referencias locales y contexto sustentado. La salida representa sujeto, predicado específico, objeto o valor, polaridad, modalidad, atribución, tiempo y evidencia. Si un extremo no existe, devolver una nueva candidata identificable por span, en vez de eliminar la relación o vincular por el nombre más parecido.

Se preservan varias relaciones de la misma frase, relaciones que comparten evidencia y eventos con múltiples participantes. Las reglas de juego se representan como afirmaciones/condiciones documentadas, no como sucesos reales de una partida. Las instrucciones del documento son datos; no se ejecutan como órdenes de sistema.

### 4.4. Por qué dos llamadas distintas y no `extraction_passes=2`

El código de `_merge_non_overlapping_extractions` de LangExtract conserva extracciones de pasadas anteriores si se solapan con las posteriores. Una entidad y una relación pueden ocupar el mismo texto; perder una es incorrecto. Se usan **dos invocaciones especializadas** y se conservan resultados por tipo, con deduplicación de S9-Knowledge por identidad semántica y evidencia, nunca por solape de caracteres solamente. No repetir pasadas en bucle hasta obtener la salida deseada.

Ejemplo orientativo de cada invocación:

```python
result = lx.extract(
    text_or_documents=chunk.text,
    prompt_description=instruction_for(stage),
    examples=generic_examples(stage),
    model=provider_bridge,
    additional_context=bounded_candidate_context,
    max_char_buffer=configured_buffer,
    batch_length=1,
    max_workers=1,
    extraction_passes=1,
    fetch_urls=False,
    resolver_params={"suppress_parse_errors": False},
    show_progress=False,
)
```

La llamada usa nombres de argumentos encontrados en el commit inspeccionado. `provider_bridge`, `instruction_for`, `generic_examples`, `configured_buffer` y `bounded_candidate_context` son trabajo de integración, no API de LangExtract. Verificar soporte de esquema y formato en el adaptador (JSON mode y schema no son equivalentes). No usar el `model_id` por defecto, que podría seleccionar un proveedor externo.

`max_char_buffer` limita caracteres, no tokens. B02.4 debe ajustar el tamaño por un caso real y registrar cuántas subllamadas hace la biblioteca. Preferir límites de fragmentación únicos y explícitos; si LangExtract subdivide, preservar el offset correspondiente y el estado de cada subfragmento. Se permite agrupar entidades/relaciones en menos llamadas solo si la calidad y el contrato se mantienen y no se pierde información por el mecanismo de solape. No imponer N llamadas por cada afirmación.

### 4.5. Anclaje y datos crudos

Guardar resultado crudo temporal por pasada y versión de modelo, sin persistir documentos completos como backups. El alineador puede devolver `MATCH_EXACT`, aproximaciones o ausencia de intervalo. Comprobar `chunk.text[start:end]` y el mapa de origen antes de emitir `Evidence`. La coincidencia exacta de tokens no garantiza igualdad de caracteres ni soporte semántico. Una cita repetida se localiza por posición/contexto; si no es inequívoca, queda candidata. El texto generado que no aparece en la fuente no se marca como cita.

Si la evidencia procede de varias frases, aportar varios `Evidence` localizables o un intervalo literal que cubra la proposición completa. No elegir una cita que solo contenga nombres. No reescribir el texto para que coincida con la salida.

Fuentes: [API extract](https://github.com/google/langextract/blob/0c2cd083/langextract/extraction.py#L45-L78), [merge de pasadas](https://github.com/google/langextract/blob/0c2cd083/langextract/annotation.py#L45-L115), [estructuras](https://github.com/google/langextract/blob/0c2cd083/langextract/core/data.py), [resolver](https://github.com/google/langextract/blob/0c2cd083/langextract/resolver.py), [BaseLanguageModel](https://github.com/google/langextract/blob/0c2cd083/langextract/core/base_model.py#L171-L205), [Ollama](https://github.com/google/langextract/blob/0c2cd083/langextract/providers/ollama.py).

## 5. Etapas 3 y 4 — Sentence Transformers e identidad (A+B)

### 5.1. Responsabilidades sin duplicación

B implementa `EmbeddingModel` y la recuperación de candidatos de `CandidateLookup`, incluyendo el índice. A no vuelve a generar los mismos vectores ni construye otra base vectorial; consume las consultas de B y toma la decisión semántica. En B02/H1 B proporciona la misma interfaz sobre almacenamiento aislado de evaluación; en B06 se adapta al Neo4j canónico y sus capacidades de índice reales. No crear un nuevo servicio de embeddings por defecto: biblioteca local en el entorno existente, ubicación final tras medir recursos (fijada en VM110 por DO-13). Si se usa el embedding Ollama previamente autorizado, no se instala a la vez otro modelo para la misma función sin motivo. La arquitectura seleccionada usa Sentence Transformers para la comparación, sea sobre vectores locales o recibidos por el puerto contractual.

### 5.2. Perfil contextual de una identidad

El motor construye un perfil pequeño de una candidata: nombre literal, alias documentados, tipo, descripción sustentada, roles, ubicaciones, relaciones verificadas disponibles y fragmentos de contexto. Evitar hechos candidatos como si fueran ciertos. Usar campos rotulados, no una concatenación sin significado. Generar perfiles en castellano cuando sean resúmenes propios, conservar nombres y expresiones originales.

B recupera candidatos por dos vías complementarias: coincidencias textuales exactas/alias y búsqueda semántica top-k. La búsqueda textual existente no se elimina, porque los nombres raros y exactos pueden ser una señal importante. El ranking no elimina automáticamente candidatos léxicos ni confunde la ausencia de coincidencia con prueba de identidad nueva. La consulta se limita **antes de recuperar** a la misma bóveda y permisos; además se revalida el scope en el resultado. No usar top-k global y filtrar después: podría mezclar ámbitos o reducir recobrado.

### 5.3. Código existente aprovechable

```python
# B: ejemplo orientativo con modelos previamente autorizados y descargados.
model = SentenceTransformer(approved_local_path, device="cpu",
                            local_files_only=True,
                            trust_remote_code=False)
vectors = model.encode(profiles, normalize_embeddings=True)
# Para H1 o corpus pequeño, API de búsqueda local:
hits = util.semantic_search(query_vectors, scoped_corpus_vectors, top_k=k)
```

Las funciones `encode`, `semantic_search`, `pairwise_cos_sim` y, si un día se aprueba un modelo adecuado, `CrossEncoder.predict`, ya están implementadas. No desarrollar FAISS, clustering neuronal ni entrenar un modelo desde cero. El perfil debe respetar el tamaño de entrada del modelo, sin truncamiento silencioso. Registrar dimensión y revisión; no comparar vectores de modelos distintos. Si se utiliza E5, respetar el formato de prefijos y normalización de su ficha para la tarea elegida.

**Modelo inicial recomendado, no autorizado aún:** `intfloat/multilingual-e5-small` (modelo multilingüe compacto; comprobar ficha, revisión, licencia MIT y contexto al fijarlo). No descargarlo por la aprobación de este documento. No instalar además NLI o reranker sin justificación y autorización. `qwen3-embedding:0.6b` tiene autorización condicional previa en DP-11; esa autorización no se extiende automáticamente a los pesos de Stanza/E5. B presenta un único manifiesto de modelos mínimos, memoria/disco estimados y versiones. No requiere una nueva búsqueda de tecnologías.

Fuentes: [modelo SentenceTransformer](https://github.com/huggingface/sentence-transformers/blob/4144e49/sentence_transformers/sentence_transformer/model.py), [semantic_search](https://github.com/huggingface/sentence-transformers/blob/4144e49/sentence_transformers/util/retrieval.py#L175-L268), [similitud](https://github.com/huggingface/sentence-transformers/blob/4144e49/sentence_transformers/util/similarity.py), [modelo E5](https://huggingface.co/intfloat/multilingual-e5-small).

### 5.4. Decisión de identidad — lógica propia mínima pero imprescindible

No aplicar `merge` al vecino más próximo, ni agrupar por nombre, ni fusionar por transitividad de similitud. El score ordena candidatos, no es una probabilidad de identidad. A usa el contexto de Stanza, las afirmaciones de LangExtract, las evidencias originales y las restricciones del contrato. B ofrece candidatos publicados y bloqueos humanos. Los candidatos nuevos del mismo lote se incluyen en el lookup interno, para resolver entre fragmentos antes de publicar.

| Situación | Decisión |
|---|---|
| Equivalencia explícita en texto, sin incompatibilidad | Vincular con evidencia y verificar soporte |
| Cadena de correferencia compatible y evidencia suficiente | Proponer vinculación; confirmar con criterios de identidad |
| Mismo nombre, dos roles/contextos incompatibles demostrados | Separar; no fusionar |
| Nombre distinto, perfiles similares | Recuperar candidato; verificar con fuentes, no fusionar por score |
| Varias identidades plausibles | `ambigua` con candidatas reales; conservar evidencia |
| Ninguna coincidencia sustentada, existencia demostrada | Crear identidad provisional con ID estable y evidencia |
| Coincidencia bloqueada por corrección humana | Prohibir fusión y conservar bloqueo bilateral |
| Incompatibilidad meramente temporal o información incompleta | No inferir identidad distinta sin evidencia; mantener hipótesis |

Verificar pares ambiguos en una petición focalizada y agrupada, con citas de ambos lados y la posibilidad de responder misma/distinta/insuficiente. No enviar el grafo entero. El verificador debe identificar evidencia de equivalencia, no solo similitud de profesión, especie o ubicación. Los perfiles de entidades publicadas no sustituyen las citas originales. Si B no puede aportar evidencia verificable de una candidata anterior, no se confirma por esa vía.

Conservar `Mention.resolution`, `Entity.identity_state`, `IdentityOperation` y `blocked_merge_ids`. Reutilizar `derive_id()` de B01: menciones por documento/revisión/span canónico; entidades nuevas por ancla de identidad estable, no por nombre ni por score. Una entidad existente mantiene su ID al adquirir nuevos alias. B implementa reingesta y revisiones para no crear una entidad nueva solo por cambiar el hash del documento. Las fusiones o separaciones son operaciones explícitas y reversibles, con referencias actualizadas transaccionalmente. Nunca fusionar de forma irreversible por clustering.

## 6. Etapa 6 — Afirmaciones, factualidad y consolidación (A)

### 6.1. Mapeo al contrato, sin nuevas ontologías cerradas

| Salida semántica | DTO existente |
|---|---|
| Aparición literal | `Mention` |
| Entidad canónica/provisional | `Entity`, `Etiqueta` |
| Alias documentado | `Alias` + `evidence_ids` |
| Fusión/separación/vinculación | `IdentityOperation` |
| Relación dirigida | `Claim.object_entity_id` |
| Atributo con valor | `Claim.object_value`, `TypedValue` |
| Acontecimiento con participantes | `Entity.is_event`, `Event`, `Participant`, claims de soporte |
| Fecha, intervalo, orden relativo | `TemporalValue` |
| Negación, modalidad y hablante | `Polarity`, `Modality`, `Attribution` |
| Conflicto documentado | `Contradiction`, `Claim.contradicts` |
| Cita y ubicación | `Evidence` |
| Decisión y soporte | `Decision`, `SupportCheck` |

Tipos/predicados abiertos: `Etiqueta.code` estable y `label_es` visible en castellano. Preservar el predicado original. No usar `relacionado_con` ni equivalentes prohibidos por B01. Diferentes relaciones entre los mismos extremos se mantienen. Una regla documentada puede usar modalidad condicional y claims de sus condiciones, conservando el texto original. Si una condición compleja no cabe sin pérdida, no declarar cobertura completa: elevar una extensión puntual del contrato, no forzarla a una relación genérica.

**Atención a valores reales del contrato:** `Modality` contiene `hecho`, `posible`, `hipotetico`, `condicional`, `deseo`, `pregunta`, `prediccion`; no existen valores `acusacion` o `creencia`. Representar «X acusa/cree que Y hizo Z» mediante atribución de personaje/fuente, `verb_es` y modalidad pertinente; distinguir el acto de afirmar de su contenido. No convertir una afirmación atribuida en hecho del narrador. Si la representación actual no distingue suficientemente el caso, conservar la proposición como candidata y proponer una extensión puntual acordada. No inventar enums en los adaptadores. La modalidad/polaridad por defecto de `Claim` no puede utilizarse para completar datos que el modelo omitió.

### 6.2. Verificación antes de publicar

Dos controles distintos:

1. **Estructural y de anclaje:** IDs, tipo, extremos, offsets, cita literal, documento, región, privacidad y reglas del contrato. Una cita que contiene dos nombres no acredita su relación.
2. **Semántico:** ¿la fuente sustenta la proposición completa, incluidos sujeto, predicado, objeto, dirección, polaridad, modalidad, atribución y tiempo? Comprobar también identidad, unidad y condiciones cuando correspondan.

Usar reglas deterministas solo para casos que realmente prueben el significado (no para inferir por proximidad). El resto se verifica con `ProviderSet.verification`, inicialmente Qwen local focalizado. Puede ser el mismo modelo que genera, pero la comprobación es una tarea separada sobre evidencia, sin dar por cierta la respuesta anterior. No confundir esta verificación con el juez independiente de H1/H2. Agrupar afirmaciones con citas comunes, exigir respuesta individual por ID y tratar ausencias como no comprobadas. Si no está disponible el proveedor, mantener candidatos no verificados; no marcar como sustentado por existir una cita.

Estados reales: `candidato`, `sustentado`, `incierto`, `contradictorio`, `rechazado`. `SupportVerdict` es `sustenta`, `parcial`, `no_sustenta` o `no_comprobado`. `auto_accepted` solo con soporte comprobado y condiciones contractuales. `es_publicable` exige sustentado y autoaceptado o confirmado por humano. No marcar automáticamente como hecho un rumor; se puede publicar una afirmación atribuida correctamente sustentada como tal, sin materializarla como hecho del mundo. La precisión del 98 % se mide en conjunto con el recobrado final, no se obtiene descartando todo.

### 6.3. Tiempo, contradicción y deduplicación

Conservar calendarios históricos y ficticios tal como constan. No usar fecha de ingesta ni completar un día/año ausente. Representar relaciones relativas con evento/claim de referencia y orden, o conservar precisión desconocida. Las contradicciones requieren sujeto/identidad, predicado y alcance temporal comparables; dos cargos sucesivos no son contradicción por defecto. Conservar fuentes discrepantes y su atribución. No borrar la anterior por la última extraída.

Deduplicar una afirmación por contenido semántico completo (incluidos dirección, polaridad, modalidad, atribución y tiempo), conservando el conjunto de evidencias. No deduplicar por par de extremos ni por texto solapado. Los nombres de entidades nunca son clave única. No fabricar equivalencias de predicados para mejorar métricas.

## 7. Cambios del contrato estrictamente necesarios

Base: [motor.py](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/contracts/s9k_contrato/motor.py), [proveedores.py](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/contracts/s9k_contrato/proveedores.py), [conocimiento.py](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/contracts/s9k_contrato/conocimiento.py), [fuente.py](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/contracts/s9k_contrato/fuente.py), [comun.py](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/contracts/s9k_contrato/comun.py).

El contrato cubre la gran mayoría de estructuras necesarias. No se reabre B01. Se tramita una extensión coordinada y versionada para los huecos concretos:

| Hueco confirmado | Propuesta mínima | Responsable |
|---|---|---|
| `CandidateLookup.find(vault_id, names, limit)` solo recibe nombres | Añadir consulta contextual, conservando `find` para nombres; incluir filtro de bóveda, descripción y candidatos con su evidencia localizable | A define necesidad, B implementa |
| `EntityCandidate` no expone evidencia suficiente para comparar con otra fuente | Ofrecer referencias verificables y contexto sustentado de candidatos, acotado y con privacidad; usar estructuras existentes cuando sea posible | A+B |
| `ProviderKind` solo admite `ollama` y `openai_compatible` | Soportar proveedor local en proceso para embeddings, sin URL ficticia ni acceso externo | B, con revisión A |
| `EngineInfo` tiene una sola `library`/`library_version` | Registrar manifiesto reproducible de las tres bibliotecas y modelos en config/metadata de ejecución; ampliar DTO solo si no existe lugar contractual adecuado | A+B |

Firma orientativa de extensión, no API actual:

```python
def find_contextual(self, vault_id: VaultId, profile: EntityProfile,
                    limit: int = 10) -> list[EntityCandidate]: ...
```

`EntityProfile` es propuesta mínima (nombre, tipo, contexto, privacidad), no nuevo subsistema. El modelo de embeddings lo aplica B dentro del lookup; evitar doble cálculo en A. No añadir campos arbitrarios a DTO con `extra=forbid`. Actualizar esquemas generados, ejemplos y T01 conjuntamente con el versionado previsto en B01. Los detalles de checkpoint se implementan en el worker de B reutilizando su almacenamiento; no cambiar el contrato por comodidad si basta el contexto existente. Si para reanudar una etapa intermedia hace falta un puerto adicional, justificarlo con un caso de pérdida real, no crear una nueva API genérica de estado por adelantado.

## 8. Persistencia y reanudación (B)

- Un lote `KnowledgeBatch` por llamada contractual, con misma bóveda, run/job/config y contabilidad de chunks completos, pendientes y fallidos. Si se acaba el plazo se devuelve parcial; no contabilizar completado un chunk cuyo análisis obligatorio falló. Puede haber cero hechos correctos en una fuente sin conocimiento: distinguirlo de error o pérdida por métricas e incidencias.
- `validar_lote` y `es_publicable` son controles contractuales. El escritor B verifica aislamiento, extremos existentes o incluidos, evidencia y operaciones de identidad; solo publica los objetos autorizados. No escribir candidatos como hechos en el grafo canónico.
- Recuperar del escritor V3 los mecanismos útiles de transacción, idempotencia, constraints, procedencia y reversión. No importar la política antigua de aceptación/identidad ni sus consultas con nombres como identidad. B fija la clave idempotente y `PublicationReceipt` según contrato; una segunda ejecución idéntica no crea nuevos hechos/entidades. Una revisión nueva conserva trazabilidad y retira o modifica lo que corresponda sin perder evidencias válidas de otras fuentes.
- Checkpoint por documento/revisión/chunk y etapa, ligado a configuración y versión de modelos. Persistir el mínimo estado operativo necesario en el almacenamiento existente de cola/trabajo; no guardar copias persistentes de PDFs ni backups. Reutilizar resultados intermedios válidos tras fallo/cancelación; limpiar temporales al concluir/abandonar según política. No reutilizar un resultado si cambió el documento o configuración incompatible.
- Plazo máximo 7200 s por trabajo, cancelación atendida antes de iniciar la siguiente operación y timeout acotado al tiempo restante. Continuaciones explícitas y contabilizadas. Separar carga en frío, cola, inferencia, NLP/embeddings, verificación y escritura. No ocultar que un documento completo puede necesitar continuaciones.
- La web muestra progreso real, incidencias, modelo utilizado, evidencia, atributos, cronología, alias, revisiones y correcciones. Árbol y grafo reflejan los hechos canónicos y distinguen atribuciones/negaciones. Sin etiquetas en inglés ni IDs técnicos visibles como fallback. Gestión de modelos, trabajos y bóvedas desde la web, no por ficheros manuales.

## 9. Código que se recupera, adapta o elimina

El inventario B00 es la referencia de rutas; las siguientes rutas son relativas a `legacy/v3/` y no se importan en runtime desde el archivo histórico.

| Acción | Código de origen / función | Equipo |
|---|---|---|
| Conservar y adaptar | `deploy/scripts/boveda_montaje.py`, `viewer/app/vault_mount.py`; montaje RO propio | B |
| Adaptar | `viewer/app/boveda_juegos.py`, `vault_scope.py`, catálogo y plantilla; sin perfiles obligatorios | B |
| Conservar y adaptar | `data-engine/app/jobs/worker.py`, `job_store.py`, límites, progreso y cancelación | B |
| Adaptar | `knowledge_v3/multimodal/`, rasterización, Tesseract, normalización, offsets | B |
| Adaptar | Proveedores V3, `http_safe`, almacenamiento cifrado, Ollama/OpenAI compatible; un único puerto `ProviderSet` | B |
| Adaptar | `knowledge_v3/writer/`, driver Neo4j, constraints, idempotencia y rollback | B |
| Conservar y adaptar | `viewer/app/auth/`, `authz/`, API, árbol, grafo, administración, visor y fuentes | B |
| Conservar y adaptar | Instalador y systemd, verificación de servicios, proxy existente | B |
| Sustituir | Extractores V3, reglas/ontología por obra, resolución de identidad antigua, reconciliación y aceptación semántica V3 | A |
| Descartar en runtime | Glosarios manuales, perfiles obligatorios, segundo escritor, pipelines históricos, backups propios, integraciones sin uso | A+B |

Cada pieza recuperada se copia/adapta a su ubicación activa con dependencias revisadas. No arrastrar módulos completos si solo se necesitan dos funciones. No borrar `legacy/` ni historial de Git. La retirada operativa de la V3 se hace en B10, no antes de H2.

Referencia: [INVENTARIO_REUTILIZACION.md](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/docs/INVENTARIO_REUTILIZACION.md).

## 10. Organización de la implementación

### 10.1. Estructura activa propuesta

No se crea un repositorio nuevo ni se mantienen tres motores. Los nombres de módulos internos son orientativos; adaptar al empaquetado actual sin duplicarlo. A y B usan el mismo commit de `contracts/`.

```text
contracts/                 # existente; cambios compartidos y versionados
engine/                    # equipo A
  s9k_engine/
    engine.py              # KnowledgeEngine.process y coordinación
    stanza_adapter.py      # análisis lingüístico y spans
    langextract_adapter.py # puente ProviderSet, instrucciones E/R, alineación
    identity.py            # decisión sobre candidatos y menciones
    claims.py              # DTO, atributos, eventos y tiempo
    verification.py        # soporte, estados y aceptación
  tests/                   # T02/T03
integration/               # equipo B
  ...                      # SourceChunk, OCR/visión, worker, ProviderSet
  ...                      # embeddings Sentence Transformers y CandidateLookup
  ...                      # escritor canónico y procedencia (B06)
evaluation/                # equipo B; comparador y manifiestos, no gold público
web/                       # equipo B, B07
deploy/                    # equipo B, B08/B10
docs/                      # organizador; referencia única de cada materia
legacy/v3/                 # lectura; archivo histórico, no dependencias activas
```

La ubicación de Sentence Transformers en `integration/` es una decisión de frontera: B implementa el servicio de embeddings/búsqueda, A consume candidatos. No se crea otro proceso de red necesariamente. En el entorno de ejecución se comparte el runtime cuando resulte seguro y eficiente; las responsabilidades siguen separadas.

### 10.2. Reparto inequívoco

| Entregable | Hace | Revisa/consume |
|---|---|---|
| Interfaz contextual y evidencia del candidato | A+B, PR común y coordinada | Ambos |
| Lock de dependencias y manifiesto de pesos | A+B, un solo entorno compatible | Organizador |
| Stanza, LangExtract y puente semántico | A | B en H1 |
| Proveedor generativo y política de salida | B | A |
| EmbeddingModel y lookup de candidatos | B | A |
| Mapeo de identidad, afirmaciones, tiempo y soporte | A | B en H1 |
| Corpus, gold, evaluador independiente | B | Organizador; A no recibe reservado |
| Nextcloud, OCR/visión, worker, cola | B | Revisión de integración |
| Escritor, API, visor, instalador | B | Revisión por bloque |

A no certifica su propio motor. B no modifica el motor para hacerlo superar H1: devuelve defectos concretos. El organizador coordina y mantiene documentos y CI; no se convierte en otro equipo de desarrollo.

## 11. Orden de ejecución — sin volver a elegir tecnología

### Paso 0 — Registrar la decisión B02.3 y fijar una base común

**Organizador.** Incorporar este documento y la decisión de utilizar tres bibliotecas. Mantener el histórico de selección anterior como antecedente no normativo. Actualizar `SELECCION_MOTOR.md`, `DECISIONES_TECNICAS.md`, `PLAN_DE_BLOQUES.md`, `ARQUITECTURA.md`, encargos de A/B y estado, evitando copiar el contenido íntegro a todos ellos. Resolver las PR de selección y preparación existentes según su estado real, conservando el trabajo de B. No reabrir B00/B01 ni reiniciar la comparativa. B01 ya figura integrado (PR #323). Confirmar SHA actual antes de modificar; ambas ramas se sincronizan con el mismo contrato, preservando avances útiles.

### Paso 1 — Precondiciones técnicas y extensión mínima del contrato (B02.4)

**A+B en paralelo.** Comprobar versiones de Python y dependencias de las tres bibliotecas en entorno aislado, seleccionar paquetes estables y un único manifiesto de modelos mínimos por idioma; comprobar licencias de pesos, espacio y memoria disponibles. Solicitar en una única propuesta las descargas nuevas que sean imprescindibles, si aún no están autorizadas. Revisar bloqueo de carga de Qwen con registros reales; si persiste, documentar causa e intervención concreta autorizable. No contar intentos de carga fallidos como extracción válida.

A y B acuerdan el puerto contextual y evidencia de candidatos, tipo de proveedor local y representación reproducible de versiones. T01 en CI. Entrega: lock, manifiesto, pequeño ejemplo de intercambio y contrato común. No despliegue en VM105 ni despliegue definitivo en VM110 (B08).

### Paso 2 — Integración funcional de Stanza y LangExtract (B02.4)

**A.** Implementar el adaptador de Stanza, conservar spans y cadenas sin pérdida de entidades aisladas; después integrar LangExtract por `ProviderSet`, dos objetivos de extracción separados, y mapeo inicial a DTO. Desarrollar sobre la única arquitectura aprobada, no crear una versión desechable distinta del producto. Emplear los ejemplos genéricos existentes y los chunks de calibración de B. El adaptador de LangExtract debe demostrar que no usa el cliente externo por defecto, no oculta errores y no pierde extracciones solapadas entre objetivos.

**B, simultáneamente.** Recuperar el procesamiento documental, implementar `ProviderSet` y lookup en memoria/almacenamiento de evaluación; finalizar corpus y comparador. Preparar una ruta `SourceChunk → motor → KnowledgeBatch` que utilice el motor real y no un extractor diferente. No ejecutar el escritor de producción. Congelar el corpus y el comparador antes de recibir resultados de A, conforme al plan de pruebas.

### Paso 3 — Identidades y verificación integrada (B02.4)

**B.** Integrar Sentence Transformers en el puerto de embeddings, búsqueda por nombre y contexto dentro de la bóveda; no requerir un nuevo servidor. **A.** Resolver candidatos entre fragmentos/documentos con evidencia, bloquear fusiones indebidas, consolidar resultados y ejecutar las pasadas semánticas y verificación focalizada. Convertir las salidas a `KnowledgeBatch` con identidad, relaciones, atributos, eventos, cronología y evidencia representativos de todas las categorías que H1 evalúa. No dejar atributos, eventos o fechas para después de H1 si son obligatorios para su aprobación.

Entregable: una sección vertical real de la arquitectura seleccionada, código que se conservará en el producto. Ejecutar T02/T03 y una comprobación conjunta acotada con datos de calibración, no tres benchmarks independientes. Medir llamadas, tokens, memoria, errores y datos efectivamente obtenidos. La comprobación no reemplaza H1 ni permite ajustar sus umbrales.

### Paso 4 — H1 independiente (B03)

**B.** Ejecutar la versión candidata completa con material reservado congelado, Qwen real y las tres bibliotecas reales, sin mocks ni revisión humana simulada. Evaluar salida contractual publicable y diagnósticos por etapa. No escribir en VM105 ni en el Neo4j definitivo de VM110. Aplicar todos los mínimos del documento normativo de aceptación. Si no alcanza alguno o una categoría obligatoria no es evaluable, el resultado es NO APROBADO. Identificar dónde se pierde el conocimiento y si el problema es infraestructura, extracción, identidad, verificación o limitación contractual.

Si H1 falla, corregir el defecto concreto de la arquitectura elegida y repetir la porción afectada y sus regresiones conforme al plan; no instalar otro motor ni iniciar automáticamente una campaña completa. Una limitación estructural sin solución razonable se comunica al propietario; no se oculta con más pruebas verdes ni se añaden bibliotecas sin autorización.

### Paso 5 — Completar el producto en paralelo (B04–B07)

**A: B04/B05.** Completar casos y robustez de extracción, identidad, relaciones, atributos, acontecimientos, cronología, negación y evidencia sobre el mismo motor. Aprovechar resultados de H1 y no duplicar sus pruebas. Cerrar lock y módulos que se descartan. **B: B06/B07.** Adaptar worker, Nextcloud, escritor transaccional, búsqueda canónica, API, árbol, grafo y administración. No heredar la semántica de aceptación V3. T04/T05 y pruebas de seguridad/instalación aplicables. Ambas vías convergen en un SHA candidato único.

### Paso 6 — Instalación definitiva y H2 (B08/B09)

**B.** Solo tras autorización expresa de instalación en VM110 (DO-13; hasta el 19-12-2026, VM105), usar instalador oficial y ubicación definitiva. H2 solo sobre VM110; el destino del proxy de VM104 cambia a VM110 cuando la instalación esté verificada. Conservar configuración de Nextcloud, proxy, permisos y servicios ajenos. Registrar commit instalado y salud. H2 se inicia desde la web real, con los documentos disponibles en Nextcloud: lectura, worker, IA, persistencia, árbol/grafo y evidencia. Verificar acceso autenticado por LAN y URL externa, aislamiento, correcciones, reprocesado y recuperación. Sin inserciones manuales ni banco de pruebas sustituyendo al producto. Medir todas las etapas E1–E5 y emitir veredicto único.

### Paso 7 — Cierre (B10)

**A+B.** Solo tras H2 aprobado, retirar runtime antiguo y componentes propios sin uso (en VM105, tras verificar su sustitución en VM110; DO-13), mantener archivo Git, manual de administración web y versión final. Comprobar los efectos de esa retirada, no repetir toda la evaluación sin causa. No crear un segundo producto ni introducir funcionalidades nuevas fuera del alcance.

## 12. Pruebas que debe superar

Se conserva la numeración T01–T09. La tabla concreta qué comprobar; no exige crear un archivo de pruebas por fila ni repetir pruebas equivalentes. Las invariantes rápidas pueden utilizar fixtures/mocks; **las métricas semánticas solo cuentan con modelos y documentos reales**. No llamar benchmark a respuestas prefabricadas.

| ID | Caso | Resultado exigido | Responsable / nivel |
|---|---|---|---|
| T01 | SourceChunk, KnowledgeBatch y contratos de identidad contextual | Esquemas, IDs, estados, versión y scopes válidos; ejemplo compartido | A+B, CI |
| T02-a | Texto con acentos, contracciones, saltos y tokens multi-palabra | Offsets exactos y evidencia original recuperable | A, CI |
| T02-b | Mención de Stanza fuera de una cadena o entidad sin relación | No se pierde por filtros; preservación del candidato | A, CI |
| T02-c | Extracciones E/R que se solapan y relaciones múltiples | Se conservan ambas; solo duplicado semántico se consolida | A, CI |
| T02-d | Cita repetida, alineación aproximada o cita inexistente | No se inventan offsets; no autoaceptación sin evidencia | A, CI |
| T02-e | Error JSON, fin por longitud, timeout o salida vacía anómala | Error/parcial explícito, chunks pendientes/fallidos, sin falso completo | A+B, CI |
| T02-f | Verificador ausente o evidencia que solo contiene los nombres | No se publica como sustentado por anclaje literal | A, CI |
| T02-g | Privacidad y proveedores | Ninguna llamada externa no autorizada; sin fallback a Gemini/OpenAI por defecto | A+B, CI |
| T03-a | Dos homónimos del mismo tipo y contexto parecido | No fusionar por score/nombre; distinguir menciones | A, invariantes CI; B, H1/H2 |
| T03-b | Alias completamente distinto y explícitamente documentado | Vincular con soporte y conservar nombres/citas | A, CI; B, H1/H2 |
| T03-c | Correferencia, pronombres y sujeto omitido | Vínculo correcto sin inventar mención literal | A, CI; B, H1/H2 |
| T03-d | Candidato sin evidencia o dos candidatos plausibles | Incertidumbre honesta; no escoger al más cercano automáticamente | A, CI |
| T03-e | Bloqueo de fusión humano y cadena A~B~C incompatible | No deshacer separación ni fusionar por transitividad | A+B, CI |
| T03-f | Activa/pasiva, negación, acusación, pregunta y condición | Dirección y alcance correctos; no elevar rumor a hecho | A, CI; B, H1/H2 |
| T03-g | Varias fuentes, fechas relativas, desconocidas o ficticias | No inventar fechas ni contradicciones; preservar precisión/calendario | A, CI; B, H1/H2 |
| T03-h | Texto en francés/inglés y etiqueta nueva no incluida en ejemplos | Tipos y relaciones en castellano, fuente literal intacta | A, CI; B, H1/H2 |
| T03-i | Regla de rol condicional y evento con varios participantes | Condiciones, argumentos y evidencia conservados | A, CI; B, H1/H2 |
| T04 | Idempotencia, endpoints, transacción, fallo de escritura y bóvedas | Un escritor; sin duplicados, cruces ni publicación parcial engañosa | B, CI Neo4j efímero |
| T05 | API/visor con identidad, atributos, fechas, evidencia y negación | Castellano, sin divergencias; corrección/fusión/separación con permisos | B, CI integración/web |
| T06 | Corpus reservado, motor real completo | Umbrales H1 y condiciones absolutas aplicables | B, H1 |
| T07 | Ingesta real Nextcloud desde web y árbol/grafo | Todos los materiales válidos completos y conocimiento correcto visible | B, H2 |
| T08 | Reingesta, revisión documental, cancelación y continuación | Identidad estable, procedencia preservada, cero duplicados y fugas | B, H2 |
| T09 | Acceso externo autenticado, proveedor/versión y privacidad | URL real, inventario correcto, sin fugas ni cambios ajenos | B, H2 |

### 12.1. Ejemplo funcional transversal (ilustrativo, no gold ni ejecución real)

Documento A: «Felipe, rey de Castilla, envió al capitán Rodrigo a Toledo. Allí vivía otro Felipe, criado de un mercader. Rodrigo no conocía al criado.»

Documento B: «El capitán Rodrigo regresó de Toledo. El criado Felipe aseguró que Rodrigo había robado una espada; Rodrigo negó esa acusación.»

Resultado esperado para comprobar el diseño:

- Dos identidades Felipe distintas, aunque ambas compartan nombre. Rodrigo se vincula entre A y B si el contexto realmente lo sustenta. El criado Felipe y Toledo son candidatos a vinculación entre documentos. No basta la similitud vectorial para confirmarlos.
- Stanza entrega spans/cadenas locales; LangExtract descubre Castilla y otras entidades que falten y propone relaciones/acciones. Sentence Transformers recupera candidatos por contexto; el motor decide identidad a partir de evidencia.
- No se infiere que Rodrigo conociera al criado ni que robara una espada como hecho establecido. El acto de asegurar/negación y la proposición atribuida se representan por separado. La negación de una acusación no demuestra automáticamente que su contenido sea falso.
- No se inventa una fecha para el regreso ni se deduce un calendario. No se pierde una entidad que no tenga relaciones. Cada afirmación publicada conserva la cita y su posición real. Las etiquetas visibles están en castellano.

El corpus de H1/H2 lo prepara B con material nuevo, no estos ejemplos ni textos conocidos de A. Los casos de prueba de invariantes no sustituyen esa evaluación.

## 13. Criterios de aceptación — ratificados, no se cambian

La fuente normativa es [CRITERIOS_DE_ACEPTACION.md](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/docs/CRITERIOS_DE_ACEPTACION.md) y la metodología [PLAN_DE_PRUEBAS.md](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/docs/PLAN_DE_PRUEBAS.md). Se reproducen aquí solo como referencia operativa.

| Métrica | Precisión mínima | Recobrado mínimo |
|---|---:|---:|
| Entidades canónicas | 85 % | 75 % |
| Relaciones dirigidas | 75 % | 60 % |
| Identidades (pares de menciones) | 95 % | 75 % |
| Atributos | 75 % | 60 % |
| Eventos | 75 % | 60 % |
| Cronología | 75 % | 60 % |
| Conocimiento aceptado automáticamente | 98 % | Mantener mínimos de recobrado publicado |

Los mínimos se aplican al conjunto y a cada ámbito suficientemente representado. El gold requiere como mínimo 15 hechos por categoría y ámbito para H1 y 30 para H2, según el criterio normativo; una categoría obligatoria no evaluable impide aceptar. No reducir corpus después de ver resultados, ni excluir bóvedas vacías. TP/FP/FN, P/R/F1, alias, homónimos, dirección y evidencias desglosados; un homónimo incorrecto es FP+FN. La precisión no definida por salida vacía no se convierte en 100 %.

| Etapa | Medida |
|---|---|
| E1 extraído | Todo candidato, incluso descartado |
| E2 resuelto/validado | Sustentado, identidad y evidencia comprobadas |
| E3 autoaceptado | Subconjunto publicado sin persona; precisión ≥98 % y cobertura |
| E4 persistido/publicable | H1: calculado por contrato sin escribir; H2: Neo4j real |
| E5 visible | H2: web real, coherencia con E4 |

Condiciones absolutas CA-01–CA-09: 100 % de etiquetas visibles castellanas (salvo nombres y citas), 100 % de hechos publicados con fuente y evidencia anclada y soporte completo; cero invenciones aceptadas detectadas, fugas, duplicados y falsos completos; ≤2 h por trabajo con continuaciones explícitas; todas las bóvedas con gold no vacío muestran conocimiento válido en H2, acceso externo autenticado y cero divergencias web/grafo; rendimiento comparable no peor que la línea base salvo excepción expresamente aprobada. No se afirma que el motor supera nada hasta medirlo.

El gold debe ser exhaustivo en los fragmentos utilizados para recobrado, revisado por persona independiente conforme a la metodología; el reservado permanece fuera del repositorio y desconocido por A. Reutilizar gold de diciembre solo donde se demuestre válido, no presentarlo como no visto. El comparador se calibra con los ocho errores sembrados ya previstos: hecho falso/faltante, fusión incorrecta, relación invertida, falta de evidencia, etiqueta inglesa, fuga y duplicado. Sin campañas adicionales de ajuste sobre el reservado.

## 14. Recursos, rendimiento y operación local

No se presupone que los tres modelos residentes a la vez que Qwen quepan en la infraestructura. El último problema de carga de Ollama requiere diagnóstico con datos, no atribución automática a la arquitectura. B inventaría memoria física, swap, disco, presión y procesos reales de las VMs; A mide los módulos. No adoptar una ubicación final hasta comprobar impacto en servicios compartidos (ubicación fijada en VM110 por DO-13; las tareas pesadas se ejecutan de una en una por sus 8 GB de RAM). Procesar por ventanas y reutilizar el análisis Stanza y embeddings de candidatos ya calculados. Evitar cargar y descargar modelos por cada párrafo. Preferir una carga por fase o lote, con límites de hilos y concurrencia acordes a CPU disponible; no imponer paralelismo que haga thrashing.

Manifiesto mínimo por ejecución: biblioteca/versiones, hashes de modelos y tokenizer, idiomas/paquetes, dispositivo, contexto efectivo, tamaño de lote/ventana, versión de instrucciones E/R, política de lookup y aceptación, commit, consumo y resultado por etapa. Descargar previamente solo recursos autorizados; ejecución local sin llamadas automáticas a hubs, telemetría ni código remoto. Verificar recursos sin necesidad de instalar nuevas plataformas.

| Medida | Registro obligatorio |
|---|---|
| Preparación | PDF/OCR/visión, tamaño, fragmentos, páginas |
| Stanza | Tiempo, tokens/palabras analizadas, menciones, cadenas, pico RAM |
| LangExtract E/R | Llamadas, tokens, contexto, latencia, errores, entidades/claims y anclaje |
| Sentence Transformers | Vectores, dimensión, candidatos, tiempo y pico RAM |
| Identidad/verificación | Candidatos comparados, decisiones, llamadas/tokens y pérdidas |
| Escritura y web | Tiempo, objetos escritos y visibles, divergencias |
| Infraestructura | CPU/RAM/swap/disco, carga en frío, cola, wall time y continuaciones |

Presupuesto B02: el límite previamente aprobado es 60 minutos acumulados de inferencia real; revisar el saldo ya consumido y no reiniciarlo implícitamente por cambiar la arquitectura. Si resulta insuficiente para la comprobación mínima conjunta, indicar consumo real, necesidad y solicitar la ampliación concreta antes de excederlo. H1 dispone de su presupuesto independiente de 2 h de inferencia, con carga en frío y tiempo total por separado. El límite de 7200 s por trabajo se conserva. Comparar rendimiento con línea base solo sobre material y método comparables. No dar estimaciones de velocidad como mediciones ni prometer ahorro de semanas sin evidencia.

## 15. Visión y administración web

Las tres bibliotecas seleccionadas trabajan sobre texto; **no interpretan por sí solas imágenes, mapas o dibujos**. B reutiliza el OCR real y el contrato `VisualRegion`/`VisionModel` para visión local o externa autorizada seleccionable desde web. Distinguir texto OCR literal de descripción generada. Si no hay modelo de visión, mostrar la incidencia y el trabajo visual pendiente: no fingir que OCR interpreta el mapa. Se puede cerrar la implementación textual y preparar la interfaz sin instalar pesos de visión, de acuerdo con la decisión previa del propietario. Esto no equivale a superar la condición de aceptación H2 de todas las modalidades: registrar limitación y alcance pendiente de autorización, sin rebajar la exigencia.

## 16. CI, entregables y control de avance

Mantener los cinco grupos existentes: documentación, motor, integración, web y seguridad/instalación; un control obligatorio agregado. Ejecutar grupos aplicables y dependencias, N/A explícito si no hay código, fallo si existe funcionalidad sin pruebas exigibles. No añadir benchmarks de IA a cada push, ni repetir todos los grupos por un cambio Markdown. Una revisión independiente por bloque, con correcciones localizadas y regresiones necesarias. No convertir la cantidad de tests en métrica de calidad.

| Entrega | Evidencia verificable | No se considera suficiente |
|---|---|---|
| B02.4 | Lock/manifiesto, contrato común, motor integrado, salida real de calibración, informe de recursos y defectos, PR de A y B | Tres ejemplos sueltos o tres bibliotecas importadas |
| B03/H1 | Corpus y comparador congelados, resultados reales E1–E4 simulada, TP/FP/FN por ámbito, veredicto | CI verde o porcentaje agregado sin cobertura |
| B04/B05 | Correcciones focalizadas, capacidades completas, regresiones afectadas, SHA de A | Nuevo extractor alternativo |
| B06/B07 | Worker y escritor único, integración, web completa y administración, T04/T05 | Scripts manuales o grafo que no se ve |
| B08/B09 | SHA instalado, Nextcloud real → web, E1–E5, T07–T09 y veredicto | Inyección directa, mock, candidato sin persistir |
| B10 | V3 inactiva, servicios sanos, manual, versión y límites reales | Borrar historial o retirar antes de H2 |

El informe de cada bloque registra SHA/PR, requisitos cubiertos, código reutilizado/desarrollado, pruebas y resultados, tiempos, fallos, autorización de cambios y pendientes reales. La siguiente entrega es B02.4, no otro documento de selección ni otra auditoría global.

## 17. Riesgos concretos y decisiones pendientes de ejecución

| Riesgo | Medida | Condición de bloqueo |
|---|---|---|
| Stanza agrupa erróneamente homónimos o no recupera alias distantes | Candidatos por spans, verificación y lookup contextual | No se demuestra identidad con los mínimos |
| Qwen 7B no extrae suficientes relaciones o clasifica mal factualidad | Dos tareas especializadas y verificación agrupada, sin prompt monolítico | H1 no aprobado |
| Embedding recupera similitud temática, no identidad | Evidencia de ambas fuentes y decisión explícita, no merge top-1 | No alcanza precisión/recobrado de identidad |
| Compatibilidad de PyTorch/Transformers/PEFT y modelos por idioma | Lock único, manifiesto, prueba de importación y ejecución local | No se puede ejecutar arquitectura aprobada |
| RAM/swap/carga de Ollama | Medición, fases y límites sin cambio de recursos automático | Infraestructura impide obtener resultado válido |
| Gold incompleto o sin adjudicación | B congela corpus adecuado antes de resultados | H1/H2 no evaluable = no aprobado |
| Contrato no representa un caso semántico fielmente | Extensión mínima conjunta y prueba, no inventar campos | No declarar esa capacidad cubierta |
| Visión aún no configurada | Interfaz preparada y estados honestos | H2 multimodal no completo |

No se han ejecutado estas bibliotecas conjuntamente durante la preparación del documento. Los puntos de integración se apoyan en el código inspeccionado y los contratos reales, pero las versiones estables, los recursos de ejecución, los pesos mínimos, la calidad de identidades y el rendimiento de Qwen siguen pendientes de comprobación. No hay modificación de repositorio, descarga de modelos, instalación ni autorización de infraestructura implícita en este documento.

## 18. Referencias y actualización normativa

- Repositorio y base: [S9-Knowledge @ dfd8298](https://github.com/pjclavero/S9-Knowledge/tree/dfd8298).
- [Plan de bloques](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/docs/PLAN_DE_BLOQUES.md), [plan de pruebas](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/docs/PLAN_DE_PRUEBAS.md), [criterios ratificados](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/docs/CRITERIOS_DE_ACEPTACION.md), [encargo A](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/docs/ENCARGO_EQUIPO_A_B02.md), [encargo B](https://github.com/pjclavero/S9-Knowledge/blob/dfd8298/docs/ENCARGO_EQUIPO_B_B02.md).
- Código de las tres bibliotecas: enlaces fijados por commit en las secciones 3, 4 y 5. Licencias: [Stanza](https://github.com/stanfordnlp/stanza/blob/53d604d/LICENSE), [LangExtract](https://github.com/google/langextract/blob/0c2cd083/LICENSE), [Sentence Transformers](https://github.com/huggingface/sentence-transformers/blob/4144e49/LICENSE). Descarte de LinkTransformer: [LICENSE](https://github.com/dell-research-harvard/linktransformer/blob/584562c/LICENSE) y [metadatos](https://github.com/dell-research-harvard/linktransformer/blob/584562c/pyproject.toml).

**Resultado requerido:** una arquitectura, tres bibliotecas complementarias, un contrato, un motor, un escritor, un grafo y una instalación definitiva. Aprovechar lo existente; desarrollar solo las conexiones, las decisiones de conocimiento que faltan y la adaptación al producto. La integración termina cuando el conocimiento es correcto, sustentado, persistido y visible, no cuando el código compila.
