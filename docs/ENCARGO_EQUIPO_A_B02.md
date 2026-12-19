# Encargo del Equipo A — B02: selección de la arquitectura del motor e implementación única

**Estado:**
- B02.1 a B02.3 están autorizados (19-12-2026, DO-10).
- **B02.4 no** está autorizado: empieza solo cuando el propietario apruebe B02.3.

**Rama:** `equipo-a/motor`, con su propio worktree.

**Normas:** `AGENTS.md`, [`CONTRATO.md`](CONTRATO.md), [`GUIA_EQUIPO_A.md`](GUIA_EQUIPO_A.md) y la ficha B02 de [`PLAN_DE_BLOQUES.md`](PLAN_DE_BLOQUES.md).

**Consigna del propietario:** «Primero seleccionar la mejor arquitectura, utilizando una o dos bibliotecas complementarias si resulta conveniente. Después implementar una sola vez. Finalmente verificar que funciona.» No se repite el ciclo de desarrollar, probar, descartar y volver a empezar.

## 1. Objetivo de B02.1 a B02.3

Determinar con evidencia de código **qué arquitectura usar**, qué aporta cada biblioteca, cuánto desarrollo propio queda y con qué riesgos. El resultado se entrega en un único documento, [`SELECCION_MOTOR.md`](SELECCION_MOTOR.md).

La arquitectura puede usar una biblioteca o dos complementarias, pero siempre debe haber:
- un solo motor;
- un solo contrato;
- una sola canalización;
- un solo escritor canónico (el de B);
- un solo grafo publicado.

## 2. Qué leer antes de empezar

1. `contracts/README.md` y `contracts/s9k_contrato/`. El contrato **no** se adapta a ninguna tecnología.
2. [`CRITERIOS_DE_ACEPTACION.md`](CRITERIOS_DE_ACEPTACION.md).
3. [`VIABILIDAD_GRAPHITI.md`](VIABILIDAD_GRAPHITI.md): ficha ya hecha de Graphiti 1.0.1. No se repite; solo se completa lo que quede sin verificar.
4. Comparativas e investigaciones archivadas. Se reutilizan si siguen siendo válidas, comprobando la versión de lo que evaluaron:
   - `legacy/v3/docs/v3/S9_KNOWLEDGE_V3_DOSIER_REDISENO_INTEGRAL.md`
   - `legacy/v3/docs/archivados/S9_KNOWLEDGE_INFORME_MEJORA_MOTOR_CONSOLIDADO_V2.md`
   - `legacy/v3/docs/audits/AUDITORIA_GLOBAL_S9_KNOWLEDGE_2026-10-10.md`
   - `legacy/v3/docs/S9_KNOWLEDGE_DOCUMENTACION_CONSOLIDADA.md`
5. v1 §5 (contrato y presupuesto) y [`INVENTARIO_REUTILIZACION.md`](INVENTARIO_REUTILIZACION.md) §2 y §3.

## 3. B02.1 — Comparación técnica y descarte

**Tecnologías** (como mínimo):
- Graphiti;
- LightRAG;
- Google LangExtract;
- Neo4j GraphRAG (`neo4j-graphrag-python`);
- Neo4j LLM Graph Builder;
- TrustGraph;
- LlamaIndex Property Graph;
- Microsoft GraphRAG.

Otras alternativas solo si aportan una ventaja técnica relevante.

**Método.** Se revisa el **código fuente** de una versión concreta: interfaces públicas, prompts, modelo de datos, dependencias, telemetría, salidas de red e incidencias abiertas relevantes. No basta con el README.

**Clasificación.** Cada capacidad se clasifica como:
- nativa;
- por configuración;
- adaptación pequeña;
- desarrollo propio significativo;
- no disponible;
- incompatible;
- no verificada.

«Permite añadir código propio» **no** cuenta como cumplir un requisito.

**Capacidades que se comparan:**
- **Extracción:** extracción genérica sin perfiles de obra, tipos y relaciones descubiertos, entidades y conceptos, menciones, identidades, alias, correferencias, homónimos, relaciones dirigidas, atributos, eventos, cronología, reglas documentadas, negaciones, atribuciones, incertidumbres y contradicciones.
- **Calidad y evidencias:** procedencia, citas literales, localización, verificación semántica, prevención de lo inventado, identidad entre fragmentos y entre documentos, prevención de duplicados, actualización incremental, contexto, y corrección y retractación.
- **Idioma:** documentos en varios idiomas, etiquetas y relaciones en castellano, normalización de equivalentes, y nombres propios y citas intactos.
- **Arquitectura:** encaje con `SourceChunk` y `KnowledgeBatch`, Neo4j, Ollama, aislamiento por bóveda, separación entre candidatos y conocimiento publicado, escritor canónico único, proveedores configurables, dependencias, licencia, madurez, mantenimiento e infraestructura existente.
- **Rendimiento:** Qwen 2.5 7B en 8 vCPU sin GPU, RAM, modelos adicionales, llamadas por fragmento, tamaño de los prompts, tokens, fragmentación, recuperación de errores, modo incremental y servicios adicionales.
- **Coste:** funciones que aporta la biblioteca, código propio necesario, complejidad, esfuerzo, mantenimiento, componentes reutilizables y riesgo de reproducir los defectos de la V3.

**Combinaciones de dos bibliotecas.** Se analizan las que tengan sentido por revisión de código (hipótesis de partida: Graphiti + LangExtract, LightRAG + LangExtract, LangExtract + Neo4j GraphRAG y LangExtract + LlamaIndex PG). No se prueban todas. Una combinación solo es válida si cumple las 12 condiciones de la orden del propietario (§7). En particular:
- responsabilidades distintas;
- sin duplicar la extracción, la identidad, el almacenamiento ni las llamadas a la IA;
- interfaces públicas;
- menos código propio;
- una ventaja real frente a usar una sola biblioteca.

**Descarte.** Se descarta lo que:
- exija infraestructura incompatible o proveedores externos obligatorios;
- necesite modelos o recursos no autorizados;
- no permita aislamiento ni conocimiento estructurado;
- sea solo búsqueda;
- obligue a construir otro motor completo alrededor o a mantener un fork;
- no cubra requisitos esenciales;
- tenga un coste desproporcionado.

## 4. B02.2 — Comprobaciones prácticas mínimas

- **Como máximo dos arquitecturas finalistas.** Si una es claramente superior y está bien fundamentada, no hace falta probar la segunda.
- Solo para resolver **incertidumbres relevantes** que el código no resuelve.
- Mismo modelo local (`qwen2.5:7b`), mismos fragmentos de calibración (los entrega B; mientras tanto, fragmentos sintéticos o los ejemplos de `contracts/ejemplos/v1/`), mismas condiciones y mismos criterios.
- **Permitido:** API públicas, configuraciones oficiales, ejemplos ejecutables existentes y el código mínimo para invocarlas y recoger resultados. Todo ello en entornos virtuales aislados de desarrollo, fuera del repositorio.
- **Prohibido:**
  - implementar `KnowledgeEngine` o adaptadores definitivos;
  - modificar bibliotecas;
  - crear extractores complementarios o sistemas propios de identidad;
  - reescribir prompts internos para tapar deficiencias;
  - integrar candidatos en S9-Knowledge;
  - desplegar plataformas;
  - tocar máquinas virtuales.
- **Presupuesto común de 60 min de inferencia real para todo B02** (B02.2 y la comprobación mínima de B02.4). Se reparte **antes** de empezar y se registra el consumo en `SELECCION_MOTOR.md`. Condiciones de uso del modelo:
  - una petición simultánea;
  - fuera de la franja 01:30-03:45;
  - coordinado con B;
  - registrando llamadas, tokens, tiempos, errores, carga en frío y tiempo total.

  No se hacen campañas largas para que funcione un candidato incompatible.
- **Embeddings:** `qwen3-embedding:0.6b` solo si un finalista lo necesita de verdad (DP-11). Se registra su versión, hash, dimensión, memoria, rendimiento y si provoca recargas del generativo.
- **Almacenamiento:** según DP-12 (embebido y aislado; nunca el Neo4j de VM105). Para un servicio temporal hay que pedir autorización.
- **Dependencias:** SD-02 y SD-03, con versiones fijadas, telemetría desactivada y sin clientes externos ni descargas automáticas de modelos. Al terminar se eliminan los entornos experimentales.

## 5. B02.3 — Selección: qué entregar

Se completa `docs/SELECCION_MOTOR.md` con todas sus secciones:
- una **única matriz** comparativa, con versiones concretas, que separe lo medido de lo estimado;
- motivos de descarte;
- resultados de las comprobaciones;
- **una arquitectura recomendada**. Si usa dos bibliotecas, hay que precisar qué hace cada una en extracción, identidad, consolidación, evidencias, atributos, eventos y fechas, qué datos e interfaces intercambian, el almacenamiento de cada una, qué funciones se desactivan para no duplicar, el código propio y la ventaja frente a usar una sola;
- flujo de datos, componentes reutilizados y por desarrollar, dependencias, esfuerzo, rendimiento esperado y riesgos;
- el plan de implementación de B02.4.

Si ninguna alternativa cumple razonablemente el contrato, se presenta **una** propuesta de núcleo simplificado con su coste.

## 6. Archivos

| Puedes crear o modificar | No puedes modificar |
|---|---|
| En B02.1-B02.3: `docs/SELECCION_MOTOR.md` (único archivo de `docs/` que es tuyo). Código de comprobación desechable **fuera** del repositorio | `engine/` (hasta aprobar B02.3), `contracts/` (solo por petición, `CONTRATO.md` §4), `integration/`, `web/`, `deploy/`, `evaluation/`, el resto de `docs/`, `.github/`, `legacy/` (solo lectura) |

## 7. Cuándo detenerse

- Al entregar `SELECCION_MOTOR.md` (PR de `equipo-a/motor` a `main`): **parada obligatoria** hasta que el propietario apruebe B02.3.
- Si hace falta un modelo distinto de los autorizados, un servicio temporal, superar el presupuesto, tocar infraestructura o el Neo4j de VM105, o cambiar el contrato o los criterios.
- Si la mejor opción exige más de dos bibliotecas principales de conocimiento.

## 8. B02.4 — Implementación (solo tras aprobar B02.3)

Se implementa en `engine/` **exclusivamente** la arquitectura aprobada:
- `KnowledgeEngine` y la integración de la biblioteca o bibliotecas elegidas;
- extracción, identidades, relaciones, atributos, eventos, cronología y evidencias;
- verificación semántica, castellano y rendimiento.

No se duplican funciones que ya den las bibliotecas, ni se añade otra biblioteca principal sin autorización.

**Pruebas:** T02 y T03 en `engine/tests/`, pocas y útiles. El grupo 2 del CI debe quedar verde.

**Entrega:** PR con lock de dependencias, informe y la entrega de AGENTS.md §5. Después le corresponde a H1, que hace B. Esta sección se concretará con el plan aprobado en B02.3.
