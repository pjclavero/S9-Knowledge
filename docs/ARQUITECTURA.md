# Arquitectura

Documento explicativo. Texto normativo: v1 §5 (canalización, contrato de datos, identidad, adaptación de Graphiti, fragmentación, publicación). Aquí se explica el diseño y cómo se proyecta sobre el repositorio.

## 1. Flujo de datos (canalización única, v1 §5.1)

```text
Nextcloud (bóveda según plantilla, solo lectura)              [B]
  → lectura: texto, PDF, OCR, visión                          [B]
  → normalización y fragmentos con id, hash y offsets  ──►  SourceChunk v1
  → Stanza: entidades, menciones y correferencias              [A]
  → LangExtract, pasada E: entidades, conceptos, tipos y alias [A]
  → Sentence Transformers: candidatos contextuales por bóveda  [B]
  → resolución de identidades: confirmar, separar, vincular    [A]
  → LangExtract, pasada R: relaciones, atributos, eventos,
    fechas, reglas, negaciones y atribuciones                  [A]
  → verificación semántica y consolidación                     [A]
  → lote canónico + estados + métricas                 ──►  KnowledgeBatch v1
  → escritor único Neo4j, aislado por bóveda, idempotente      [B]
  → API web: árbol, grafo, evidencias, progreso, administración [B]
```

**Frontera entre equipos:** B entrega `SourceChunk` y consume `KnowledgeBatch`. A no controla Nextcloud, la interfaz ni la publicación canónica; B no decide la semántica de las afirmaciones.

## 2. Componentes y su destino

| Capa | Componente | Equipo | Origen |
|---|---|---|---|
| Fuente | Montaje rclone de Nextcloud en lectura, detección de bóvedas y plantilla | B | Se conserva de la V3 |
| Lectura | PDF, OCR (Tesseract), imagen y visión, normalización e ids/hashes | B | Se adapta de la V3 (`multimodal/`) |
| Orquestación | Cola SQLite, worker, límites, progreso y checkpoints | B | Se conserva y se registra un handler nuevo |
| Motor | Extracción, identidad, relaciones, atributos, eventos, tiempo, evidencia, castellano | A | **Nuevo**, sobre la arquitectura aprobada en B02.3 |
| Proveedor IA | Un solo puerto hacia Ollama (generación y embeddings), configurable desde la web | B; A define necesidades | Se adapta (hoy hay tres capas solapadas) |
| Publicación | Escritor Neo4j único, ledger e idempotencia | B | Se adapta, sin la identidad ni la aceptación de la V3 |
| Presentación | API, árbol, grafo, ficha, evidencias, administración, autenticación | B | Se conserva y adapta (etiquetas nuevas, sin `sys.path` cruzados) |
| Operación | Instalador, migraciones, systemd, VM105 y proxy en VM104 | B | Se conserva y adapta |
| Evaluación | Evaluador independiente, manifiestos, comparador y gold | B | Nuevo; el gold reservado queda fuera del repo |

Detalle por componente: [`INVENTARIO_REUTILIZACION.md`](INVENTARIO_REUTILIZACION.md).

## 3. Decisiones de diseño que condicionan el trabajo

- **Una arquitectura de tres bibliotecas (DO-12): Stanza, LangExtract y Sentence Transformers.** Detalle de implementación, interfaces y reparto: [`IMPLEMENTACION_MOTOR_INTEGRADO.md`](IMPLEMENTACION_MOTOR_INTEGRADO.md). Responsabilidades funcionales de referencia: procesamiento documental, OCR y visión → `SourceChunk` → extracción semántica y evidencias → identidades y consolidación → relaciones, atributos, eventos y temporalidad → validación semántica y castellano → `KnowledgeBatch` → escritor canónico → Neo4j → web. Son responsabilidades, no llamadas al modelo ni capas obligatorias: se agrupan cuando es más eficiente y no se crean capas sin responsabilidad necesaria. Dos bibliotecas se reparten responsabilidades distintas, sin duplicar extracción, identidad, almacenamiento ni conocimiento publicado. Otra biblioteca principal de conocimiento requiere autorización expresa.
- **Estado interno de candidatos.** Si una biblioteca guarda estado propio, es estado interno del motor, aislado por bóveda y versión; **solo el escritor canónico de B publica hechos** y hay un solo grafo publicado (DT-12, DP-12). Si el aislamiento es lógico, se demuestra; no se finge (v1 §5.5.4).
- **Identificadores y métricas deterministas los calcula el código**, no el LLM (v1 §5.3).
- **Un único presupuesto de concurrencia hacia Ollama**; plazo de 2 h por trabajo con checkpoint por fragmento y continuación (v1 §5.6).
- **Etiquetas:** código de relación estable más etiqueta en castellano, normalizadas en el lote y controladas por el escritor y la API (v1 §5.4, §5.7).
- **Sin escrituras Cypher con etiquetas o predicados concatenados.**
- **No entran:** RAG, chat, agentes, plataformas desplegadas aparte, una segunda canalización, SilverBullet, ni un segundo visor o motor (v1 §1, §2.2). Una segunda biblioteca solo entra como parte de la arquitectura aprobada en B02.3, nunca como canalización paralela (DO-10).

## 4. Estructura del repositorio (DT-07, aprobada; ubicación del motor según DP-03)

```text
contracts/       paquete s9k_contrato (DTO, interfaces, validador y errores),
                 JSON Schema generados y ejemplos neutrales. Reparto por
                 archivo en RESPONSABILIDADES.md §2
engine/          motor de conocimiento (A). Un paquete Python; solo consume
                 contracts/ y el puerto de proveedor IA
integration/     lectura y normalización, worker y cola, puerto IA, escritor
                 Neo4j, migraciones (B)
web/             API, árbol, grafo, autenticación, administración (B)
deploy/          instalador, systemd, configuración de ejemplo (B)
evaluation/      evaluador independiente y manifiestos con hashes (B); sin
                 documentos de terceros ni gold reservado
docs/            documentación (organizador)
legacy/v3/       archivo inerte de la versión anterior
```

v1 §6.1 proponía `data-engine/app/knowledge_engine/`, que suponía mantener la estructura de la V3. Al archivarse esa estructura, el propietario aprobó `engine/` en la raíz (DP-03). El CI ya está preparado para estas rutas (`PLAN_DE_CI.md`).

Reglas de dependencia: `engine/`, `integration/`, `web/` y `evaluation/` importan el contrato como paquete instalado (`s9k_contrato`), nunca lo copian; `engine/` no importa `integration/` ni `web/`; `web/` no importa `engine/` (lee Neo4j y la API de B); nada importa `legacy/`; no se usan `sys.path.insert` entre componentes (era un defecto de la V3).
