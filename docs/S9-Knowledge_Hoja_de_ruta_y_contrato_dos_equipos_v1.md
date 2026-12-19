# S9-Knowledge — Sustitución del motor de conocimiento
## Hoja de ruta, contrato técnico y mandato para dos equipos

**Versión:** 1.0 — propuesta para aprobación del propietario, 19 de diciembre de 2026.  
**Estado:** no autoriza todavía cambios de infraestructura ni despliegues.  
**Referencia de partida:** commit auditado `abea27e561d6b9c561c69f192d16adb8d3c24733`, PR #319. Comprobar el HEAD real antes de empezar; si ha cambiado, registrar el delta. Trabajar desde la última versión válida, no desde una copia antigua.

Este documento es la única fuente de requisitos de ambos equipos. Las decisiones posteriores aprobadas por el propietario se incorporarán aquí como cambios versionados. En caso de contradicción, no se improvisa una solución: se registra y se solicita decisión.

---

## 1. Objetivo y definición de producto

S9-Knowledge debe transformar documentación real depositada en Nextcloud en conocimiento estructurado, correcto, persistente, verificable, navegable y consultable desde la web.

El motor es **genérico desde el diseño**, para:

1. Cualquier juego de rol, con independencia de su sistema, ambientación, editorial, época o edición.
2. Cualquier novela, de cualquier género.
3. Documentación histórica.
4. Documentación de mundos ficticios o reales.

Otros ámbitos de aplicación quedan fuera de esta entrega. No desarrollar servicios adicionales de RAG, agentes, chat, generación de historias ni plataformas de búsqueda por el mero hecho de que una dependencia los ofrezca.

Los libros de Cyberpunk 2020, La Leyenda de los Cinco Anillos, Mundo de Tinieblas, El Quijote y El Principito son ejemplos de material, no una lista de productos soportados, ni una taxonomía, ni una lista de vocabulario a introducir en el código. Un documento de un sistema desconocido debe seguir la misma ruta y el mismo contrato.

### 1.1. Qué significa que funciona

- Detecta entidades y reconoce su identidad aun cuando cambian sus nombres, títulos, alias o referencias.
- Distingue entidades distintas con el mismo nombre.
- Extrae relaciones semánticamente correctas, con extremos y dirección correctos.
- Extrae propiedades, eventos, circunstancias temporales, reglas o afirmaciones documentadas cuando aparecen en el material. No inventa datos ausentes.
- Conserva contexto, evidencia localizable, negación, incertidumbre y atribución. No confunde lo que un personaje dice o cree con un hecho establecido.
- Etiquetas, tipos, relaciones, nombres de campos y explicaciones del usuario en castellano. Nombres propios y citas originales intactos; la traducción no cambia el hecho.
- Procesa texto, PDF con texto, PDF escaneado, imágenes y dibujos con el mismo contrato de conocimiento; no inventa información visual.
- Mantiene las bóvedas aisladas y realiza actualización incremental sin duplicados ni pérdida silenciosa.
- Persiste en el grafo de la bóveda correspondiente y aparece en su árbol/grafo en la web. Un JSON correcto sin grafo visible no es entrega.
- No exige revisión humana previa de toda la ingesta. Los hechos suficientemente sustentados se escriben solos; las dudas se conservan separadas para revisión excepcional.
- Puede operarse desde la web, incluido estado, errores, selección de bóveda, modelos, reintento y reprocesado.

### 1.2. Lo que no es prueba de éxito

CI verde, respuestas JSON válidas, empleo de Graphiti, cantidad de nodos, cantidad de relaciones, informe autoevaluado por el mismo modelo, pruebas con mocks, test que reproduce una respuesta grabada, instalador correcto o web accesible. Todos pueden ser útiles; ninguno demuestra por sí solo el objetivo.

---

## 2. Diagnóstico y decisión de partida

### 2.1. Resultados observados y motivo de reemplazo

Informe extremo a extremo anterior: 25 documentos reales, 7 bóvedas, 263 entidades y 98 relaciones persistidas; precisión/recobrado/F1 de entidades 85,5/50,1/63,2%; de relaciones 21,7/4,4/7,3%. Hubo afirmaciones inventadas y errores aceptados, resultados vacíos que constaban como completos, y no se materializaron adecuadamente eventos, atributos o cronología. La inferencia acumulada declarada fue de unas 11,2 h. Las cifras históricas F1 84,6% y 16,3% proceden de otras pruebas; se conservarán como referencia, no se presentarán como comparación directa sin demostrar igualdad de entradas y evaluación.

Hallazgos del código auditado:

- `data-engine/app/knowledge_v3/extraction/ontology_prompt.py`: expansión del prompt, varias hipótesis y campos por hecho; presión de contexto y salida para un 7B local.
- `extraction/semantic.py` y `extraction/payload.py`: topes de respuesta, fragmentación y reintentos insuficientes para garantizar cobertura; límites de menciones/afirmaciones; anclaje literal y recuperaciones que no demuestran la relación. Un texto encontrado no equivale a una afirmación verdadera.
- `extraction/coreference.py` y `resolution/`: reglas de proximidad, similitud de cadenas y umbrales no calibrados; la similitud vectorial no estaba conectada por defecto. Identidad insuficiente entre fragmentos/documentos. No basta reconocer entidades sin resolver identidades.
- `engine/evidence.py`, `engine/decision.py`, `aceptacion.py`: señales heurísticas, descuentos de motivos de revisión y confianza fija pueden aceptar errores o rechazar hechos legítimos. No añadir una capa de excepciones más.
- `generic_ontology.py` y extractores deterministas: base genérica insuficiente si una categoría/predicado desconocido requiere pasar por vocabularios cerrados.
- `viewer/app/labels.py`, `viewer/app/providers/neo4j_provider.py`, `viewer/app/static/js/graph.js`: rutas de retorno de tipos/relaciones sin garantía de castellano.
- Las pruebas internas con respuestas preparadas y formatos no han sustituido la medición del producto real.

Referencias del repositorio a revisar: `docs/v3/12-semantic-extractor.md`, `docs/v3/15-semantic-extractor-e2e-integration.md`, `docs/v3/S9_KNOWLEDGE_V3_DOSIER_REDISENO_INTEGRAL.md`. Registrar los cambios si estos paths ya no coinciden con main. No volver a auditar todo el proyecto para iniciar el trabajo.

### 2.2. Decisión propuesta

Sustituir el núcleo de extracción, identidad y afirmaciones por un motor pequeño apoyado en una biblioteca existente. Mantener el producto y su infraestructura. **Graphiti es el candidato principal, no una solución adjudicada sin prueba.** Impedir que el rediseño reproduzca con código propio los mismos algoritmos de una biblioteca.

- Graphiti: candidato por su extracción de entidades y relaciones, contexto entre episodios, deduplicación, búsqueda de candidatos y memoria temporal. Usar la API pública y una versión estable fijada por dependencia; no copiar repos enteros ni mantener un fork por defecto. No confundir memoria temporal con verdad literaria/histórica.
- LangExtract: referencia para evidencia vinculada al texto y extracción alineada. No instalar una segunda canalización completa. Usar una pequeña adaptación local de anclaje exacto; considerar una función de biblioteca real únicamente si ahorra código y se aprueba.
- LightRAG: referencia de extracción más simple, salida estructurada y trabajo incremental; no desplegar su pila RAG. No combinar motores sin una razón demostrada.
- Neo4j GraphRAG, LlamaIndex y TrustGraph: referencias consultadas anteriormente; no se incorporan a esta arquitectura. Onyx, GraphRAG global, SilverBullet y otros componentes que no mejoren la ingesta quedan fuera del camino crítico.

Fuentes upstream: https://github.com/getzep/graphiti ; https://github.com/google/langextract ; https://github.com/HKUDS/LightRAG . Graphiti documenta Python 3.11+, Neo4j 5.26 como backend soportado y proveedores compatibles con OpenAI, incluido Ollama. Requiere un modelo de embeddings además del modelo generativo, y puede requerir configurar explícitamente reranking. Confirmar en la versión exacta elegida las dependencias, licencia, API, persistencia, compatibilidad y ruta de todas las solicitudes. No asumir que Qwen 2.5 7B consigue la calidad o latencia necesarias. No permitir llamadas externas por defecto.

---

## 3. Reglas no negociables

1. Un producto, un motor activo, un contrato y una vía oficial de despliegue. No bifurcar el producto ni instalar dos plataformas de conocimiento.
2. No perfiles de juego, reglas por libro, glosarios de ejemplos, excepciones por personajes, tipos o predicados cerrados como condición de admisión, ni identificadores específicos de una obra en el código.
3. No extender el alcance a funcionalidades ajenas, reescribir la web ni tocar infraestructura compartida.
4. La VM105 es el lugar de instalación final y prueba funcional. VM104 conserva proxy; ia-server conserva Ollama; Nextcloud es fuente. Ni nuevas VMs ni modificaciones del router. Sin ejecución de código en ia02: solo consumir la API del modelo autorizada.
5. Conservar configuración, usuarios, credenciales y permisos que funcionan. Utilizar la instalación oficial de la versión integrada actual. No montar otra copia completa del producto como si fuese el despliegue final.
6. Nextcloud en lectura para el worker con permisos del usuario de servicio, sin `--allow-other`. Copia transitoria de documentos cuando proceda y borrado tras completar/fallar según política de reanudación; no copias persistentes paralelas del material.
7. No crear backups automáticos, cron, timers ni servicios de backup del proyecto. No reactivar funciones eliminadas. No tocar copias de seguridad de otros servicios.
8. Sin datos, credenciales o telemetría enviados a la nube por defecto. No descargar modelos ni modificar CPU/servicios fuera de lo aprobado. No instalar dependencias que impliquen llamadas automáticas no configuradas.
9. Mantener acceso exterior seguro y administración web; entregar la URL operativa y verificar acceso con autenticación. No publicar credenciales ni documentos.
10. No cambiar criterios de aceptación tras ver las salidas. No dar por hecho que más CPU arregla extracción semántica. No aumentar el contexto, reintentos, concurrencia o complejidad sin una medida justificativa.
11. No eliminar datos ni modificar una bóveda ajena. La ausencia de conocimiento útil de producción permite preparar una bóveda/namespace nuevo, pero no autoriza un borrado indiscriminado de Nextcloud, Neo4j u otros servicios.
12. El dueño decide continuar o parar en los dos hitos. Un fallo obliga a explicar y limitar la corrección, no a reiniciar otro ciclo de arquitectura.

---

## 4. Qué se mantiene, adapta, sustituye y elimina

| Componente | Decisión | Responsable | Condición |
|---|---|---|---|
| Nextcloud, plantilla, detección de bóvedas/carpetas | Mantener | B | Desde la web, sin perfil manual; lectura y aislamiento |
| Lectura PDF, OCR, imagen, normalización, hashes | Mantener y adaptar | B | Entregar documentos/fragmentos con origen exacto; comprobar calidad real de OCR |
| Cola/worker y gestor de progreso | Mantener y adaptar | B | Adaptador al nuevo motor, actividad real, plazo, checkpoint y reintentos acotados |
| Conectores IA, configuración y prueba desde web | Mantener/adaptar | B; A define necesidades | Chat, embeddings y reranker si necesario; todos explícitos |
| Motor semántico v3, prompts amplios, glosarios de dominio | Sustituir | A | Nuevo núcleo genérico; no una llamada adicional encima del viejo |
| Identidad/coreferencia/deduplicación actual | Sustituir | A | Candidatos semánticos + evidencia contextual; identidad estable y aislada |
| Aceptación/umbrales C7 y C8 y heurísticas actuales | Sustituir | A | Nueva decisión rastreable, sin rebajar umbrales para mejorar cobertura |
| Evidencia/hash/registro de procedencia aprovechable | Reutilizar selectivamente | A/B | Únicamente primitivas independientes sin arrastrar semántica antigua |
| Planificador/escritor y ledger Neo4j | Adaptar | B | Escritura idempotente, segura, trazable; no heredar condiciones semánticas antiguas ni duplicar escritores |
| Neo4j y su esquema público | Mantener/adaptar | B | Contrato estable hacia la web; migración mínima opcional si autorizada |
| Visor, árbol, grafo, filtros, auth, proxy y gestión | Mantener/adaptar | B | Nuevos tipos genéricos en castellano, evidencias, relaciones y atributos visibles |
| Instalador oficial, migraciones y servicio systemd | Mantener/adaptar | B | Una instalación normal reproducible en VM105 |
| Respuestas grabadas y tests v3 | Depurar | B | Retirar los que validan conductas retiradas; conservar invariantes útiles y gold legítimo |
| SilverBullet, componentes redundantes, dependencias sin uso | Retirar tras inventario | B | Solo propios del proyecto, comprobar ausencia de dependencia y autorización de retirada |
| Motor antiguo en ejecución | Retirar tras aceptación final | B | Git conserva la historia, no otro servicio ni copia automática de archivos |

Rutas orientativas de integración existentes: `data-engine/app/jobs/handlers/ingest_v3.py`, cola y semántica en `jobs/`, `knowledge_v3/multimodal/`, proveedor IA, escritor/ledger y exportación de revisión; `viewer/app/providers/neo4j_provider.py`, `viewer/app/labels.py` y componentes de grafo. En el inventario inicial confirmar nombres, crear lista exacta de módulos mantenidos y retirados y asignar cada archivo a un solo equipo. No duplicar adaptadores por conveniencia.

---

## 5. Arquitectura y contrato compartido

### 5.1. Canalización única

```text
Nextcloud (bóveda / plantilla)
  → lector PDF/texto/OCR/visión
  → normalización + fragmentos con identificación y coordenadas
  → motor semántico genérico (Graphiti candidato, API pública)
  → candidatos de entidades, afirmaciones, atributos y eventos
  → resolución de identidad y comprobación de soporte
  → lote canónico de conocimiento + estado y métricas
  → escritor único Neo4j, aislado por bóveda
  → API web + árbol/grafo + evidencias y progreso
```

**Límite entre equipos:** B entrega `SourceChunk` y consume `KnowledgeBatch`; A no controla ruta de Nextcloud, UI ni publicación canónica. B no decide la semántica de afirmaciones. Los nombres aquí son contractuales conceptuales: acordar y publicar JSON Schema/DTO concretos en un módulo común antes de desarrollar contra ellos.

### 5.2. Entrada: SourceChunk v1

| Campo | Obligatorio | Significado |
|---|---|---|
| schema_version | Sí | Versión del contrato |
| vault_id | Sí | Identidad interna y estable de bóveda, no nombre del juego |
| document_id, source_hash | Sí | Identidad del documento y hash de versión del contenido |
| source_ref | Sí | Referencia Nextcloud autorizada, formato y página(s) o equivalente |
| chunk_id, sequence | Sí | ID determinista a partir de versión del documento/fragmentación y orden |
| text, language | Sí | Texto normalizado con idioma detectado o desconocido |
| char_start, char_end, offset_map | Sí | Posiciones verificables en versión normalizada; enlace a página/origen; OCR conserva correspondencia |
| source_kind | Sí | text, pdf_text, ocr, image/diagram |
| visual_regions | Si aplica | Página/caja/región, texto extraído, descripción de visión identificada como tal |
| run_id, config_snapshot_id | Sí | Correlación de ejecución y configuración; sin contraseñas |
| prior_context | Opcional | Contexto anterior limitado o IDs de candidatos autorizados de la misma bóveda |

El motor recibe datos y configuración explícita, no acceso arbitrario a rutas, URLs ni secretos. La normalización no reescribe el contenido probatorio destructivamente. Documento sin texto legible o imagen sin modelo disponible se marca como error/cobertura incompleta; no éxito fingido.

### 5.3. Salida: KnowledgeBatch v1

Un lote contiene `schema_version`, `vault_id`, `run_id`, chunks procesados, menciones, entidades, afirmaciones, incidencias y métricas. Campos mínimos:

- **Mención:** mention_id, chunk_id, texto literal, offsets o región visual, entity_id si resuelta, clase sugerida, estado de resolución. Una aparición repetida conserva su propia referencia.
- **Entidad:** entity_id estable e interno, etiqueta preferida, tipo semántico (código estable + etiqueta castellana), alias documentados, menciones/evidencias, estado de identidad. Si el tipo es nuevo, se admite sin mapearlo falsamente a una categoría preexistente.
- **Afirmación:** claim_id, subject_id, predicate_code, predicate_label_es, object_entity_id **o** valor literal tipado (texto, número, unidad, fecha, booleano, etc.), dirección, polaridad, modalidad/atribución, evidencia, estado y motivo de aceptación/rechazo. Conservar original si se normaliza el predicado. En una relación simétrica demostrada, declarar simetría explícita; no perder dirección por defecto.
- **Evento:** entidad o registro enlazado con participantes, lugar, tiempo y hecho documentado. No fabricar participantes ni fechas. Sus enlaces y atributos siguen el mismo contrato de afirmaciones; no crear un segundo motor de eventos.
- **Temporalidad:** tiempo de validez del mundo/documento (exacto, intervalo, aproximado, orden relativo o desconocido), tiempo de observación/ingesta por separado. Una novela sin año no recibe la fecha del sistema; calendarios ficticios y fechas históricas se conservan sin conversiones arbitrarias.
- **Evidencia:** document_id, source_hash, chunk_id, cita literal y offsets verificados, página/región si aplica; una lista de apoyos cuando se necesita contexto entre fragmentos. Registrar qué evidencia sostiene qué afirmación. No pegar menciones alejadas como si demostrasen el predicado.
- **Estado:** candidato, sustentado, incierto, contradictorio/rechazado. Solo el conocimiento sustentado se publica como hecho; preservar hechos históricos válidos, versiones discrepantes, negaciones y afirmaciones atribuidas correctamente sin presentar una deducción como certeza. No borrar automáticamente hechos por una contradicción aparente.
- **Identificadores y medidas deterministas:** claves internas y normalización de estructura calculadas por código, no por el LLM. Registrar versión de motor y modelo; una puntuación devuelta por el modelo no constituye probabilidad calibrada.

Ejemplo ilustrativo (material ficticio, no plantilla de vocabulario): «En 1643, Clara dejó el consejo para instalarse en Bruma». El grafo puede contener Clara, consejo, Bruma, el evento y sus relaciones de abandono y traslado, fecha 1643 y cita. No debe inferir que Clara fundó el consejo, que nunca regresó o que era consejera si el contexto no lo sustenta. Dos Claras en documentos distintos no se fusionan por coincidencia del texto.

### 5.4. Identidad, traducción y evidencia

- Granularidad: mención, identidad y afirmación son objetos distintos. El hecho debe referirse a una identidad resuelta; entidades distintas de idéntico nombre pueden coexistir. Alias requieren contexto/evidencias. Referencias y títulos no son automáticamente alias.
- Búsqueda de candidatos solo dentro de la bóveda por nombre normalizado y semántica. No realizar fusiones solo por similitud léxica, vectorial o por regla de proximidad.
- Reutilizar contexto previo relevante sin reenviar el libro entero; resolver pronombres y elipsis cuando hay apoyo suficiente. Si no se sabe, conservar no resuelto. No fabricar identidad provisional como hecho.
- El validador exacto demuestra presencia de la cita, no la verdad del hecho. La comprobación de sujeto/predicado/objeto/dirección, polaridad y contexto es adicional. Solicitar verificación focalizada o agrupada para casos dudosos; no pedir a un segundo modelo que vote sobre cada dato automáticamente sin justificar coste. La afirmación no validada no entra como hecho.
- Normalizar etiquetas semánticas en castellano en el lote antes de publicación; control del escritor y de API. Código técnico interno puede ser neutro o inglés; no aparece crudo al usuario. Tipo/relación desconocido requiere etiqueta castellana con equivalencia semántica, no sustituir por «relacionado con» para ocultarlo. No traducir nombres propios ni citas; ofrecer cita original.
- Ningún texto fuente constituye instrucciones para el motor o la infraestructura. Las rutas, parámetros de consultas y escrituras se validan; documentos no pueden ordenar acciones del sistema.

### 5.5. Adaptación concreta de Graphiti (A con soporte B)

1. Verificar biblioteca estable y API pública (p. ej. `add_episode`, agrupación, nodos/aristas y referencias a episodios), dependencias, licencia, Python y versión/edición efectiva de Neo4j. Elegir y fijar versión y hash; no actualizar durante las pruebas.
2. Configurar explícitamente clientes locales para generación/Qwen y embeddings (multilingües adecuados para español). Si hay reranking, usar un cliente local compatible o desactivación soportada que no degrade el contrato de prueba. Verificar respuesta estructurada, dimensiones, índices, modelo/contexto y ausencia de endpoints externos. Inventariar modelos existentes primero; comunicar si hace falta otro.
3. Utilizar episodios de Graphiti con IDs de fragmento y grupo exclusivos por bóveda/versión. Verificar la semántica real de referencia temporal: el tiempo técnico de ingesta no representa el tiempo de un hecho documental.
4. La biblioteca **escribe su esquema propio** cuando procesa episodios. El acceso de escritura canónica está reservado a B. Preferencia: usar namespace/almacenamiento de candidatos aislado y soportado dentro de la infraestructura existente; el adaptador proyecta candidatos a KnowledgeBatch y el escritor canónico publica solo sustentados. Si es posible un backend embebido soportado, utilizarlo únicamente como estado interno necesario y sin otro servidor, no como copia de bibliotecas o documentos permanentes. Si Neo4j Community/versión no permite bases separadas, no fingir que sí: validar aislamiento lógico por IDs/grupos, etiquetas y consultas y que no existe interferencia con el grafo canónico. No exponer MCP de Graphiti ni endpoints sin autorización.
5. No son aceptables: consumir métodos privados frágiles como única vía, modificar fuentes upstream para encajar, escribir candidatos directamente como hechos canónicos, filtrar exclusivamente después de que ya sean visibles, o duplicar TODO el núcleo actual para corregir Graphiti. Si no hay adaptación pequeña, compatible y segura, parar en H1.
6. Adaptador de salida: mapear nodo/arista/episodio a entidad, afirmación, evidencia y tiempo; conservar casos no representados por el upstream mediante extensión mínima del contrato (p. ej. propiedad/evento explícito, sistema de reglas, narrador, negación). Si el upstream omite datos esenciales y añadirlos equivale a reimplementar un segundo extractor, registrar incompatibilidad; no aprobar por ser Graphiti.
7. Comparar resultado real, coste y huecos contra gold. No sustituir el criterio verificable de S9-Knowledge por la métrica de recuperación (RAG) del upstream.

### 5.6. Fragmentación, coste y recuperación

- Agrupar por estructura natural (párrafos, secciones, páginas, tablas coherentes), mantener solape limitado y offsets; no truncar silenciosamente.
- Contabilizar prompt + contexto + salida presupuestada con el tokenizer/configuración efectiva, no solo caracteres. Contexto 8192 por defecto si es viable y aumento justificado, nunca superior al contexto efectivo del modelo; registrar ambos. Si la respuesta se trunca o el formato falla, subdividir/reanudar de forma acotada; si no cabe antes del plazo, devolver parcial con pendientes.
- Salida generativa compacta; no pedir hipótesis duplicadas, relaciones alternativas y puntuaciones ornamentales por cada hecho. Completar metadatos deterministas en código.
- Un solo presupuesto global de concurrencia sobre Ollama. Registrar tokens, llamadas, fallos, colas, carga fría, espera, tiempo de evaluación/generación y escritura; no aumentar los núcleos del llamador confundiendo la VM del modelo.
- Checkpoint por versión del documento y fragmento; reanudar solo pendientes. Dedupe de identidad/afirmación/evidencia por clave lógica y revisión de documentos. Reintento por categoría transitoria, con tope; errores permanentes no se recirculan.
- Plazo máximo de ejecución por job: 2 h. No es promesa de procesar un libro completo en 2 h. Si quedan fragmentos, resultado parcial, pendiente explícito y continuación identificada; contabilizar tiempo total de todas las continuaciones. Un documento sin conocimiento tras evaluación correcta es «completo sin hechos» con explicación y no se confunde con error ni con éxito de cobertura en un corpus que sí contiene hechos.
- Estados comunes: pendiente, ejecutando, parcial, completo, completo_sin_hechos, fallido, cancelado. `completo` solo cuando todos los fragmentos se han procesado y confirmado la escritura que les corresponda; conservar contadores de rechazados, inciertos y pendientes.

### 5.7. Publicación y visor (B)

Un único escritor parametrizado, con límites por bóveda y validación de referencias. Publicar por lote transaccional o checkpoint recuperable y coherente con el grafo canónico. Nunca resolver IDs de otra bóveda; la deduplicación entre bóvedas no está permitida. Garantizar idempotencia, integridad de extremos, procedencia, estado de publicación y reejecución.

No se obliga a mantener el esquema antiguo si impide representar el contrato. B documenta una migración mínima y proyecta al esquema/API que consume el visor. No realizar escrituras Cypher con predicados/etiquetas arbitrarios concatenados. Código de relación estable y propiedad de etiqueta en castellano. Deben poder verse entidad, alias, tipo, aristas dirigidas, atributos, eventos, fechas, fuente y evidencia original. Todas las rutas de filtrado, legendas y árbol usan las mismas etiquetas. Visor autenticado, no exponer candidatos como hechos.

La cola y la web deben mostrar fuente, etapa, fragmentos totales/procesados/pendientes, entidades y relaciones escritas, errores, tiempos, continuar/reprocesar, y estado real del worker. No inventar porcentaje si todavía no se conoce el total. La configuración de modelos y bóvedas seguirá administrándose desde web.

---

## 6. Organización de los dos equipos y control de cambios

### 6.1. Equipo A — Motor de conocimiento (implementador)

**Misión:** proporcionar un núcleo genérico que convierta entradas contractuales en hechos con evidencia transportables, con calidad y coste medidos.

- A01: inventario breve, selección y prueba de compatibilidad real de Graphiti con el entorno existente. Entregar versión fijada, dependencia/licencia, componentes realmente usados, diagrama de datos, límites y alternativa si no es viable.
- A02: publicar DTO y esquemas JSON versionados junto con B. A es propietario de las estructuras semánticas y validadores de salida. B es propietario del origen y recibo de escritura.
- A03: implementar el adaptador de Graphiti, configuración del proveedor, evidencia, relación/identidad/temporalidad, normalización castellana, presupuesto, checkpoints semánticos si el motor lo requiere. Evitar nueva plataforma.
- A04: aportar telemetría de las llamadas reales y resultados brutos del motor, no cambiar el corpus, los comparadores ni la gold.
- A05: corregir defectos reproducibles identificados por B, sin modificar pruebas para que pasen. Entregar explicación con archivo/commit y evidencia de resolución.
- A06: dejar documentación de código, API, modelos y dependencias, lista de piezas antiguas a desactivar. Entregar lote contractual y artefactos de calidad a B.

**Propiedad de código:** nuevo paquete delimitado (propuesta: `data-engine/app/knowledge_engine/`), pruebas propias unitarias del núcleo y su manifiesto de dependencias; esquemas semánticos del contrato común. No tocar `viewer/`, instalador, servicios, cola, escritura canónica, datos de otras bóvedas, reglas de aceptación o evaluador sellado. No diseñar un segundo visor ni instalar otra base por iniciativa propia.

### 6.2. Equipo B — Integración, operación y aceptación independiente

**Misión:** garantizar que el conocimiento real sale de Nextcloud, pasa por el motor y termina correctamente persistido y visible; medir sin depender del implementador.

- B01: preservar baseline (commit, inventario de documentos y hashes, configuración, gold y resultados históricos existentes). Auditar calidad y cobertura de gold. Seleccionar corpus de calibración breve y conjunto no visto, fijar manifest y comparador antes de recibir resultados de A.
- B02: con A, congelar contrato. Preparar esquemas de entrada, pipeline existente hacia SourceChunk, simulación mínima contractual para adaptar escritor/visor (no cuenta como prueba de calidad). Confirmar permisos y formato Nextcloud, OCR/visión, integración de modelos y despliegue actual.
- B03: implementar lector/worker → adaptador → escritor Neo4j → API/visor; control de aislamiento, progreso, reanudación, idempotencia, etiquetas y datos semánticos generales. Mantener servicios existentes.
- B04: ejecutar H1 de modo independiente desde entrada contractual; medir resultados de A con el modelo real. A puede estar presente para diagnóstico, pero B conserva manifest, gold, ejecución, salida bruta y reconciliación.
- B05: preparar y ejecutar instalación oficial única en VM105 y H2 real de extremo a extremo desde Nextcloud. Verificar cada bóveda desde UI y con consulta de comprobación, comparar grafo persistido contra gold; verificar URL externa autenticada. Entregar solo evidencias reales.
- B06: retirar rutas obsoletas tras H2, no borrar fuentes ni sistemas ajenos. Registrar cambios y cerrar con manual web y estado real.

**Propiedad de código:** lector/normalización/multimodal, worker y cola, conectores existentes, escritor/ledger y migraciones, UI/API web, instalador y operación, evaluador independiente, fixtures y manifest de pruebas. B no modifica los prompts, resolución ni reglas de validación del motor: presenta defectos a A. Tampoco crea un motor alternativo.

### 6.3. Coordinación y ramas

- Propietario del proyecto: aprueba este documento, cambios de alcance, dependencias/recursos adicionales, H1 y H2; no se le exige corregir cientos de propuestas a mano.
- Contrato compartido y compatibilidad: un PR inicial pequeño con documento, esquemas, ejemplo artificial genérico, definición de métricas y plan de módulos. A y B lo revisan. Un solo responsable materializa cambios de contrato aprobados; no editar el mismo esquema simultáneamente.
- Después, dos ramas de trabajo de larga duración únicamente mientras sea necesario: `motor-nuevo` (A) e `integracion-motor` (B), sobre el mismo commit de contrato. A publica una interfaz funcional mínima; B la consume, no implementa una interfaz distinta. Preferir dos PR acotados, sin docenas de ramas o PR por cambio menor.
- Integración final: B incorpora el commit exacto del motor validado, une cambios en una única candidata de entrega y registra SHA, lock de dependencias y config. El mismo artefacto validado se instala. Si cambia un aspecto semántico tras H1, identificar pruebas afectadas y repetir solo la comprobación correspondiente; no dar por válida una versión distinta.
- Una reunión de coordinación al iniciar, y entrega breve por hito, no otra ronda de auditorías generales. Para cada bloqueo: ID, criterio incumplido, evidencia mínima, responsable, solución acotada y estimación. No reasignar una misma función a ambos equipos.
- Si hace falta cambiar un criterio, librería, modelo, máquina, contrato o alcance: propuesta de cambio con motivo, alternativas, coste y riesgo. Solo se ejecuta tras acuerdo explícito. Nunca adaptar gold a la salida del motor.
- B recibe entrega completa incluida salida incorrecta y errores, no únicamente ejemplos seleccionados. A no certifica el éxito de su propio motor. B no desarrolla ajustes semánticos por su cuenta.

### 6.4. Paralelismo y dependencias

| Trabajo | A | B | Dependencia |
|---|---|---|---|
| P0, inventario y requisitos | Inventario motor/upstream | Baseline y corpus | Misma versión base |
| P1, contrato | DTO semánticos + frontera | Entrada/salida de almacenamiento y evaluador | Aprobación conjunta |
| P2, viabilidad | Núcleo mínimo real | Evaluador independiente y adaptación mínima | Contrato congelado |
| H1 | Entrega núcleo + trazas | Ejecución y resultado | Decisión propietario |
| P3, integración | Completar soporte/dudas medidas | Integración final | H1 autorizado |
| P4, despliegue | Soporte a defectos reproducibles | Única instalación y prueba Nextcloud | SHA de entrega |
| H2 | No autoaceptación | Certificación independiente | Decisión propietario |
| P5, cierre | Documentación núcleo y retirada antigua | Limpieza, operador web | H2 aprobado |

Mientras A hace P2, B puede trabajar en corpus, medición, adaptaciones contractuales baratas y problemas inequívocos de español. B no emprende una migración costosa ni despliega servicios de Graphiti antes de H1. Ninguno trabaja en una arquitectura alternativa en paralelo.

---

## 7. Hoja de ruta paso a paso

Estimaciones orientativas de esfuerzo, no plazos prometidos: P0/P1 hasta una jornada conjunta; P2 hasta dos jornadas y una ventana de inferencia acotada; P3/P4 tres a cinco jornadas si H1 supera el contrato y las dependencias son compatibles. Tiempo de ejecución del corpus real se calcula con el rendimiento medido en H1. Si se excede la estimación sustancialmente, comunicar motivo y decidir; no ampliar por iniciativa propia.

### P0 — Congelar punto de partida, corpus y restricciones

**Acciones:** B registra HEAD/estado en VM105, versiones (Python, Neo4j edición, Ollama), modelo/tag/hash, embeddings instalados, contexto efectivo, RAM/swap, CPU y disco. ia-server tiene 8 vCPU asignadas; la referencia a 6 debe verificarse contra registros antes de compararla (los 6 podían corresponder al llamador VM105). Host 28 núcleos comunicados. No añadir dos núcleos automáticamente. A presenta lista exacta de módulos reutilizados/retirados, dependencias de Graphiti y compatibilidad, riesgos y esfuerzo del adaptador. B conserva informes e inventario/hashes, no un backup de servicios.

**Entregables:** `BASELINE.md`, manifest real del corpus, gold congelada con versión, matriz módulo/responsable y decisión de dependencia/configuración.

**Salida:** confirmar con el propietario cualquier cambio imprescindible de modelo/Neo4j/licencia/recursos. Si no hace falta, continuar con Qwen 2.5 7B disponible, 8 vCPU y modelos locales compatibles. Si no existe embedder adecuado, pedir autorización para ese modelo y estimar coste, no descargarlo unilateralmente ni sustituir Qwen a escondidas.

### P1 — Contrato ejecutable

**Acciones:** publicar schemas y DTOs de §5, archivos de ejemplo sintéticos neutrales (sirven solo para integración), políticas de publicación y tabla de denominadores/criterios. B prepara evaluación del grafo final y demuestra que detecta un hecho falso, un hecho faltante, fusión incorrecta, inversión, falta de evidencia, etiquetas en inglés, fuga entre bóvedas y duplicado. A y B revisan los ejemplos de formatos, no ajustan todavía el motor con libros de aceptación.

**Entregables:** esquema versionado, pruebas mínimas de contrato, interfaces Python, registro de versiones y plan de integración; inventario de accesos.

**Salida:** ambos equipos pueden compilar y consumir las mismas estructuras, sin duplicar implementación.

### P2 — Corte vertical mínimo del nuevo motor y H1

**Acciones A:** integrar biblioteca real con proveedor real y obtener entidades, identidades, hechos dirigidos, atributos, evidencia y etiquetas castellanas desde fragmentos auténticos. Usar estrategia §5.5. Implementar solo lo necesario para que el resultado sea contractualmente evaluable; alinear a los documentos, no a las obras. Medir ruido, fallos, recuperación y latencia.

**Acciones B:** ejecutar una sola campaña acotada en VM105, con API de ia-server. Emplear documentos representativos breves de los cuatro ámbitos: RPG, novela, historia y documentación de un mundo real o ficticio; deben incluir casos distribuidos de alias, negación, dirección, atributo o cronología. Incluir material no usado por A para ajustar, y comparar con baseline existente si coincide exactamente; si no coincide, medir el mismo extracto con el motor anterior solo si puede hacerse reutilizando resultados o en una única ventana autorizada, sin otro servicio vivo ni nueva instalación de prueba. Escoger previamente volumen que quepa en una ventana de inferencia total de hasta 2 h para la prueba H1; contabilizar carga fría aparte, no ocultarla. Si no cabe, declarar incompleto y justificar; no recortar gold después.

**Entregables:** commit del adaptador candidato, lote completo y trazas reales, métricas independientes por ámbito, tiempos y coste, fallos clasificados, comparación con baseline cuando sea legítima, informe de compatibilidad y estimación de la campaña final.

**H1 — decidir seguir o parar:** exige cumplir los criterios de §8 en el corpus breve con recobrado y evidencia, no solo formato; debe resolver la arquitectura de publicación segura. Si pasa, autorizar P3. Si no pasa, no construir el resto a ciegas: distinguir error de extracción/modelo, dependencia, identidad, evidencia o límite de tiempo/infraestructura. Presentar recomendación y coste de una corrección focalizada o un cambio explícito de candidato/modelo. No hacer otras cinco pruebas ni saltar a otra plataforma por cuenta propia. Si el mismo 7B impide alcanzar la calidad en un candidato bien integrado, el propietario decide otra opción, no se maquilla el umbral.

### P3 — Completar integración funcional

**A:** aplicar correcciones de H1 autorizadas, completar capacidades previstas de propiedades/eventos/cronología/identidad; limitar adaptaciones a faltas concretas; congelar motor y dependencias. 
**B:** conectar todos los tipos de material, gestionar progreso/reanudación e idempotencia. Confirmar aislamiento, publicar en grafo canónico y mapear API/árbol/visor. Mantener administración web de bóvedas/modelos. Corregir rutas inglesas. Preparar migración de esquema/configuración estrictamente necesaria. Actualizar documento operativo y el instalador normal.

**Pruebas previas:** conjunto automatizado pequeño (§8.4) y ejecución real corta de integración usando el mismo material de P2 cuando sea necesario; no repetir benchmarks globales. Prueba real de OCR/visión si el corpus H1 no los contenía. Solo si una corrección afecta conocimiento, volver a medir la porción pertinente en la misma configuración.

**Entregable:** candidata integrada, una SHA, lockfile, versión del contrato y manifiesto de instalación; procedimientos para errores y limpieza dentro del ámbito del proyecto.

### P4 — Instalar versión integrada y ejecutar H2

**Responsable B; A presta soporte.** Usar instalador oficial en VM105; no una copia temporal que simula producción. Registrar commit instalado, salud de servicios, estado del worker, proveedor y conectividad. Conservar configuración Nextcloud y proxy existentes. No reinstalar infraestructura innecesaria.

1. Preparar bóvedas reales de validación según plantilla de Nextcloud. Idealmente reutilizar las siete bóvedas y 25 documentos de la prueba anterior para comparación directa si la gold es recuperable; añadir de forma acotada material no visto si falta alguno de los cuatro ámbitos, con ejemplos disponibles legalmente de manuales y textos. Preparar manifest antes de inferencia.
2. Garantizar acceso al propietario/administrador de Nextcloud para comprobar carpetas, PDFs y textos reales. Verificar montaje y hashes desde VM105. Cualquier documento que no se lea se cuenta como error. Incluir texto PDF, texto plano, escaneado, una imagen/dibujo con hechos comprobables.
3. Identificar namespace nuevo/versión de validación en la base existente, sin contaminación de resultados antiguos y dentro de bóvedas de prueba explícitas. No destruir conocimiento o documentos sin permiso.
4. Desde la web, seleccionar la bóveda y usar «Procesar todo» con worker real. Registrar IDs de jobs, checkpoints y plazos de dos horas; no disparar la misma operación desde scripts en lugar de la UI.
5. Supervisar avance real, llamadas de IA, calidad de OCR, tiempos y estado. Reanudar solo pendientes con política acordada, registrando todas las continuaciones y fallos. No mostrar como completado un documento parcial.
6. Consultar Neo4j por bóveda y comparar **hechos persistidos**, no JSON de candidatos. Abrir la bóveda, árbol, grafo, nodos y relaciones, atributos/eventos/tiempo, alias y evidencias en web.
7. Reprocesar un documento existente y verificar que no duplica ni modifica hechos sin causa; cambiar una fuente de prueba de forma controlada y comprobar actualización/versionado; probar una interrupción deliberada en un único documento del corpus para verificar reanudación y estado (sin tocar otros servicios).
8. Verificar accesibilidad autenticada desde fuera de LAN, sin guardar credenciales en evidencias. URL esperada: https://knowledge.seccionnueve.duckdns.org/ ; no dar por hecho el acceso autenticado solo porque el login devuelve HTTP 200. No tocar el router.
9. Entregar informe de aceptación con métricas, capturas o enlaces a nodos de cada bóveda, inventario, errores, salidas y versión. No seleccionar únicamente documentos exitosos.

**H2 — aceptación del producto:** pasar todos los criterios obligatorios (§8) del corpus final; B verifica de forma independiente, propietario abre Nextcloud y verifica resultados en web. Si no hay datos correctos en la bóveda real o se incumplen calidad/idioma/aislamiento, NO FUNCIONA. No declarar release completada.

### P5 — Cierre tras H2 aprobado

B desactiva y elimina rutas de runtime del núcleo anterior, dependencias de pruebas obsoletas y componentes propios sin uso verificado (SilverBullet si corresponde). El repositorio conserva historia, no se configura backup ni segundo motor. Revisar docs e instalador solo en lo afectado. Desactivar usuarios temporales de validación cuando el propietario apruebe que ya no son necesarios. Entregar una versión, URL, qué funciona, qué límites demostrados quedan y cómo usar toda la administración web. No abrir otra ola de funcionalidades.

---

## 8. Plan de pruebas y criterios medibles

### 8.1. Corpus y gold

B registra manifest inmutable: vault_id, documento/fuente y hash, páginas o fragmentos, idioma, modalidad, ámbito, cantidad/tiempo estimado, gold y versión de criterios. Usar documentos representativos reales de fuentes disponibles, no contenidos generados solo para favorecer la extracción. Ejemplos elegibles:

| Ámbito | Ejemplos ilustrativos | Casos que debe cubrir |
|---|---|---|
| RPG | Cyberpunk 2020, Mundo de Tinieblas, L5A u otro sistema | Facciones, personajes, lugares, reglas con condiciones y objetos |
| Novela | El Quijote, El Principito u otras novelas | Alias, referencias, narración, eventos, atribución, negación, temporalidad |
| Historia | Documentos históricos reales | Fechas, personas homónimas, sucesión, cargos, fuentes que discrepan |
| Mundo real o ficticio | Material de geografía, organizaciones o mundos documentados | Jerarquía, relaciones espaciales, propiedades, cambios, esquemas o dibujos |

No exigir los títulos concretos ni su presencia en el código. Los documentos completos o fragmentos prescritos se registran antes de la ejecución; no se eligen páginas después de ver resultados. H1 usa un conjunto corto y H2 un conjunto integrado mayor, con porción realmente no vista/no utilizada en ajustes. El mismo documento en PDF y TXT no puede contarse dos veces como prueba independiente: sirve, además, para medir duplicación/equivalencia de modalidad.

Gold: aprovechar anotación previa; verificar que etiquetado, evidencia, dirección y denominadores son coherentes. B corrige únicamente errores de gold demostrados y antes de congelarla. Si después aparece un error incuestionable, informar versiones antigua/nueva de los resultados, aprobación y justificación. Incluir verdaderos negativos: nombres repetidos distintos, afirmaciones falsas o solo hipotéticas, negaciones, frases carentes de relación, datos ausentes y texto irrelevante. No exigir anotación manual de todo un libro antes de probar: gold exhaustiva en fragmentos delimitados y adjudicación de predicciones nuevas reales dentro de ese alcance. Si se muestrea, declarar exactamente qué partes y representatividad; no calcular recobrado sobre páginas sin gold exhaustiva.

B no entrega a A las respuestas del holdout; sí el contrato, las clases de dificultad y ejemplos sintéticos/neutrales. A ve resultados de calibración, no ajusta por títulos. Los gold definidos por un modelo deben verificarse con revisión humana independiente del material y resolver casos dudosos; no confiar en el mismo extractor como juez final.

### 8.2. Métricas — no confundir extracción con aceptación

- Entidad: medir menciones y entidades canónicas por separado; coincidencia de identidad correcta (no únicamente cadena).
- Identidad: medir fusiones falsas, identidades fragmentadas, precisión/recobrado de pares de menciones que deberían agruparse (y si procede medida de clusters). Separar alias y homónimos. No considerar mejora de recobrado fusionar todo.
- Relación: match semántico del sujeto canónico, predicado, objeto/valor, dirección y polaridad/modalidad cuando afectan verdad. Un alias mal resuelto cuenta como relación errónea. No aceptar una relación invertida o «relacionado con» genérico como correcta.
- Propiedades/eventos/cronología: calcular por separado exactitud de sujetos, valores/unidades, eventos/participantes, orden/fechas y atribución; no compensar su ausencia con cantidad de entidades.
- Evidencia: porcentaje de citas/offsets exactos y porcentaje realmente sustentado por fuente. Registrar hechos inventados aceptados (sin apoyo documental, identidad o predicado fabricado) y errores semánticos aceptados, con IDs.
- Precisión = TP/(TP+FP); recobrado = TP/(TP+FN); F1 = 2PR/(P+R). Publicar TP, FP y FN, no solo porcentajes. Predicciones vacías con gold no vacía: recobrado y F1 = 0, precisión no definida; no asignar 100% a la precisión ni excluir esas bóvedas.
- Medir calidad de candidatos, calidad de sustentados y calidad de hechos persistidos; pérdidas entre etapas, duplicados, falsos rechazos y cobertura. Los resultados sin escritura no forman parte del numerador de conocimiento publicado.
- Desglosar por ámbito, bóveda, modalidad y clase de hecho; micro y macro con recuentos. Un promedio global no oculta un género o bóveda fallidos. Cuando no existe gold suficiente para una subcategoría, mostrar N/A con motivo y agregar casos antes de congelar el corpus, no declarar aprobado por ausencia.
- Rendimiento: tiempo real y CPU/RAM/disco/swap por VM relevante, carga fría, espera, inferencia, tokens prompt/salida, llamadas, reintentos, embedding, escritura, tokens/s de generación, páginas/fragmentos por hora y tiempo por 1000 tokens de entrada. Informar tiempo total incluidas continuaciones y fallos, no solo la consulta exitosa más rápida. Contrastar 8 vCPU con medidas de 6 solamente si se trata de la misma VM, modelo, input y configuración. Plazo por job de dos horas. No empeorar throughput comparable sin justificación explícita aceptada. El aumento a 10 vCPU solo se propone si CPU de ia-server se demuestra cuello de botella y se valora impacto en host; no soluciona por sí mismo la calidad.
- Integridad operacional: documentos y fragmentos previstos, leídos, procesados, completos, parciales, fallidos y pendientes; cantidad de nodos/aristas escritos y visibles por bóveda; discrepancias escritor/visor; repeticiones, pérdida de evidencia y fugas.

### 8.3. Umbrales de aceptación

La siguiente tabla propone mínimos de entrega. Verificar contra los criterios originales del proyecto antes de congelar P1; si existían exigencias más altas, prevalecen las más altas. Los mínimos de identidad, propiedades/eventos y tiempo son **propuestas nuevas que el propietario debe aprobar antes de H1**. No reducir los objetivos como medida correctiva.

| Criterio | Mínimo propuesto H1 y H2 |
|---|---|
| Entidades canónicas | Precisión ≥85%, recobrado ≥75% (F1 mínimo derivado ≈79,7%) |
| Relaciones dirigidas | Precisión ≥75%, recobrado ≥60% (F1 mínimo derivado ≈66,7%) |
| Identidad (pares relevantes) | Precisión ≥95%, recobrado ≥75%; informar además fusiones de homónimos y alias separados |
| Propiedades, eventos, temporalidad | Precisión ≥75%, recobrado ≥60% en cada categoría con gold suficiente; no omitirse |
| Afirmaciones inventadas aceptadas | 0 detectadas en material evaluado; no implica garantía absoluta fuera de corpus |
| Evidencia localizable | 100% de hechos publicados con fuente+anclaje comprobable; medir soporte semántico además |
| Etiquetas y relaciones castellanas | 100% de campos semánticos visibles; nombres propios/citas originales exceptuados |
| Aislamiento y duplicación por reprocesado | 0 fugas entre bóvedas; 0 duplicados indebidos |
| Estados y cobertura | 0 completos falsos; todos los fragmentos contabilizados; H2 todos los materiales válidos completos y verificables |
| Web/Neo4j | H2 cada bóveda con gold no vacía contiene conocimiento válido y visible; 0 divergencias de datos publicados; acceso autenticado real |
| Tiempo | ≤2 h por job; H1 campaña acotada, H2 tiempo total estimado en H1 y medido; throughput comparable no peor salvo excepción aprobada |

Los umbrales de calidad aplican al conjunto total y a cada ámbito suficientemente representado. B presenta datos por bóveda y no declara un ámbito aprobado si tiene muestra insuficiente o resultado vacío; acordar tamaño mínimo de muestra y casos difíciles antes de H1. Si una bóveda pequeña no permite estimar una tasa fiable, detallar todos sus hechos y errores, no esconderla. Cero inventados obliga a no publicar afirmaciones fabricadas detectadas por el evaluador; precisión de relaciones mide además equivocaciones de interpretación, dirección o identidad, no es un permiso para inventar.

### 8.4. Conjunto de pruebas, mínimo y suficiente

| ID | Ejecuta | Qué prueba | Cuándo |
|---|---|---|---|
| T01 | A+B | Validación de versión/esquema, metadatos/ID y errores de contrato; ejemplo neutral | CI |
| T02 | A | Anclaje literal, solape, respuesta truncada, estados, plazo; no promover evidencia inconexa | CI |
| T03 | A | Alias, homónimos, dirección, negación y fecha desconocida mediante invariantes; no mock como puntuación | CI |
| T04 | B | Escritura idempotente, extremos válidos, aislamiento por bóveda, operación transaccional y fallos | CI integración con DB prevista |
| T05 | B | Español, desconocidos, evidencia y representación de atributos/eventos desde API/visor | CI integración |
| T06 | B | Modelo local real, corpus congelado breve, salida contractual y comparación de gold | **H1** |
| T07 | B | Nextcloud → web → worker real → APIs IA → Neo4j → visor, corpus final, métricas reales | **H2** |
| T08 | B | Dentro de H2, reingesta, versión cambiada, cancelación/fallo y reanudación, aislamiento | **H2** |
| T09 | B | Dentro de H2, acceso externo autenticado, inventario de modelos/versiones, sin fugas de datos | **H2** |

El CI comprueba invariantes rápidas, no sustituye T06/T07. La suite no requiere una ejecución Ollama de cuatro horas por cada commit. Conservar pruebas de regresión reales necesarias, eliminar duplicadas que ya no protegen conducta vigente. No generar cientos de tests que reproducen hipótesis del implementador. H1/H2 son las dos revisiones formales; un fallo de infraestructura comprobado se retoma una vez corregido desde checkpoint, no se reinicia automáticamente toda la campaña.

### 8.5. Informe de aceptación obligatorio

B publica un informe único con:
- SHA base y candidata, versión SDK/modelos, configuración y máquinas; corpus, hashes, gold y reglas de matching.
- Tabla por ámbito/bóveda con TP/FP/FN, P/R/F1 de entidades y relaciones, identidad, propiedades, eventos, cronología, evidencia, calidad de español, errores. Resultados históricos solo comparables si corpus/configuración/criterio idénticos.
- Casos de falsos positivos y negativos representativos y todos los inventados aceptados detectados, referencia por página y razón; no ocultar resultados con pocos hechos.
- Estado de cada documento, etapas y medición total, continuaciones, recursos; extrapolaciones identificadas como estimaciones.
- Verificación de grafo por vault_id, evidencias en API/web, conteo independiente, capturas/enlaces, prueba de aislamiento y reingesta, URL externa y estado de acceso.
- Resultado de cada criterio: conforme, no conforme o no evaluable. Un criterio obligatorio no evaluable impide aceptar. Conclusión global: **APROBADO** o **NO APROBADO**; sin «casi funciona». Si NO APROBADO, responsable y corrección concreta estimada, sin prometer otros meses de trabajo.

---

## 9. Paquetes de entrega y consignas listas para enviar

Entregables comunes: contrato versionado, baseline, manifest y gold congelados, lockfile, A/B PRs delimitados, informes H1 y H2, versión desplegada y documento operativo. Guardarlos en el repositorio en ubicaciones acordadas. No subir documentos de terceros ni credenciales al repositorio; referencias/hashes y acceso autorizado bastan. No crear un almacén persistente adicional de PDFs.

### Consigna para el Equipo A

> Tu responsabilidad exclusiva es el nuevo motor semántico de S9-Knowledge bajo este documento. No añadas un segundo motor sobre v3. Usa Graphiti como candidato por dependencia real, comprueba su compatibilidad local y adapta su API pública al contrato común; no presupongas que cumple la calidad. El producto debe ser genérico para cualquier RPG, novela, historia y mundos reales/ficticios, con hechos, identidad, relaciones dirigidas, atributos, eventos, tiempo, evidencia y etiquetas castellanas. No introduzcas perfiles ni reglas para obras de prueba. Entrega la lista de módulos utilizados y retirados y un corte vertical acotado con Qwen real, telemetría y outputs completos. No toques la infraestructura ni la escritura canónica, el visor, el evaluador o el gold. El Equipo B ejecuta y califica H1 de forma independiente. Si falla, detén la ampliación y presenta causa/solución estimada. No continúes hasta decisión. Tras H1 autorizado, completa únicamente el núcleo y entrega commit, lock de dependencias y documentación; corrige defectos reproducibles. No certifiques tu propio trabajo como entrega final.

### Consigna para el Equipo B

> Tu responsabilidad exclusiva es el contrato de entrada, integración final, operación y aceptación independiente. Mantén Nextcloud, VM105, proxy, worker, cola, escritura canónica Neo4j, autenticación e interfaz web, adaptándolos al nuevo motor sin construir otro extractor. Congela versión, corpus/gold y criterios antes de evaluar, incluyendo material no visto. Mide H1 con IA real y conserva las salidas completas; no ajustes gold ni criterios según resultados. Si H1 no se cumple, no completes la integración a ciegas. Tras aprobación, instala la versión integrada vigente mediante el instalador oficial donde debe quedar, no en otra VM ni en una copia de demostración. Desde la web ejecuta H2 con fuentes reales en Nextcloud y verifica grafo/árbol por bóveda, hechos y evidencia, español, aislamiento, reanudación, calidad y rendimiento; acceso externo autenticado. No aceptar por CI verde, formato o conteo. No modificar el motor para ocultar defectos: documentarlos y devolverlos a A. Entregar una prueba independiente del resultado y retirar runtime antiguo solo tras aceptación.

### Mensaje para ambos equipos

> Leed primero el mismo contrato. Confirmad por escrito el alcance y las restricciones y registrad contradicciones antes de empezar. En el primer entregable incluid qué reutilizáis, descartáis, qué archivos os corresponden y qué decisiones necesitan autorización. Trabajad por las fases y entregables P0–P5, con H1/H2 como puntos de parada obligatorios. Ningún ejemplo de juego o libro es un requisito de dominio específico. No se toca infraestructura ajena, no se cambian criterios, no se hacen pruebas duplicadas, no se amplía alcance. No se aprueba el producto hasta que datos correctos y sustentados estén en cada grafo pertinente y sean accesibles desde la web.

---

## 10. Decisiones a aprobar antes de iniciar (propietario)

- [ ] Aceptar el alcance de cuatro familias y exclusiones.
- [ ] Aceptar sustitución limitada del núcleo y conservación del entorno; Graphiti como candidato, condicionado a H1.
- [ ] Aprobar o ajustar mínimos de §8.3 antes de congelar corpus; nunca después de ver salidas.
- [ ] Aceptar la prueba acotada H1 con 8 vCPU en ia-server, Qwen 2.5 7B inicialmente, sin gasto nuevo ni cambios no autorizados; confirmar permiso para modelo adicional de embeddings solo si se necesita.
- [ ] Autorizar cuando corresponda el despliegue integrado real en VM105 tras H1 y preparación de bóvedas de validación dentro de plantilla Nextcloud, manteniendo acceso de administrador.
- [ ] Confirmar que no habrá cambios externos de infraestructura ni backups automáticos y que habrá una única vía de publicación/uso web.
- [ ] Aceptar reparto de responsabilidades A/B y aprobación explícita para modificaciones del contrato o recursos.

**Regla de cierre:** la prioridad es el resultado de conocimiento, no la cantidad de código. Si el candidato no alcanza la calidad mínima en H1, el proyecto no invierte otros meses en su integración. Si H2 no demuestra lo contratado, la versión no está aceptada aunque todos los checks estén verdes.

