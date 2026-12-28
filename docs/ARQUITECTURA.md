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
| Fuente | Montaje rclone de Nextcloud en lectura, detección de bóvedas y plantilla. La subida desde la web (DO-18) crea ficheros nuevos por WebDAV, con otra credencial, y nunca toca los existentes | B | Se conserva de la V3 |
| Lectura | PDF, OCR (Tesseract), imagen y visión, normalización e ids/hashes | B | Se adapta de la V3 (`multimodal/`) |
| Orquestación | Cola SQLite, worker, límites, progreso y checkpoints | B | Se conserva y se registra un handler nuevo |
| Motor | Extracción, identidad, relaciones, atributos, eventos, tiempo, evidencia, castellano | A | **Nuevo**, sobre la arquitectura aprobada en B02.3 |
| Proveedor IA | Un solo puerto (`ProviderSet`): generativo configurable desde la web (inicialmente Ollama en ia-server; también OpenAI, Anthropic, Gemini, NVIDIA y compatibles con OpenAI, con la política de privacidad de DO-13) y embeddings locales en proceso (`multilingual-e5-small`) | B; A define necesidades | Se adapta (hoy hay tres capas solapadas) |
| Publicación | Escritor Neo4j único, ledger e idempotencia | B | Se adapta, sin la identidad ni la aceptación de la V3 |
| Presentación | API, árbol, grafo, ficha, evidencias, administración, autenticación | B | Se conserva y adapta (etiquetas nuevas, sin `sys.path` cruzados) |
| Operación | Instalador portable, migraciones, systemd; instalación definitiva en VM110 y proxy en VM104 (§5) | B | Se conserva y adapta (hasta el 19-12-2026 el destino era VM105) |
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

## 5. Distribución y despliegue (DO-13)

Desde el 19-12-2026, **VM110 («S9-Knowledge») es la única máquina del proyecto**: desarrollo, pruebas, evaluación e instalación definitiva. Hasta esa fecha el destino previsto era VM105 (antecedente; DO-04).

```text
Nextcloud (NextS9, sin cambios)
  → rclone en solo lectura, usuario de servicio, sin --allow-other  (VM110)
  → procesamiento documental: texto, PDF, OCR, visión               (VM110)
  → SourceChunk
  → Stanza (incluida la correferencia)                              (VM110)
  → LangExtract, pasada E                                           (VM110)
  → Sentence Transformers, multilingual-e5-small                    (VM110)
  → resolución de identidades                                       (VM110)
  → LangExtract, pasada R                                           (VM110)
  → verificación y consolidación                                    (VM110)
  → KnowledgeBatch
  → escritor canónico → Neo4j                                       (VM110)
  → API y web, administración                                       (VM110)
  → proxy HTTPS                                                     (VM104)

Generación (LangExtract y verificación) por ProviderSet
  → inicialmente Ollama con Qwen 2.5 7B en ia-server (VM102), por su API
```

- **Lo que no se traslada:** Ollama sigue en ia-server como servidor de IA compartido (no se duplica Qwen); Nextcloud sigue en NextS9; VM104 sigue de proxy y su destino para S9-Knowledge cambia a VM110 solo cuando la instalación esté verificada (B08). VM105 conserva sus servicios compartidos y deja de alojar S9-Knowledge; sus restos exclusivos se retiran en B10, tras verificar la sustitución.
- **Independencia:** el producto no depende de máquinas concretas. La conexión a Nextcloud y los proveedores de IA se configuran desde la web, y la identidad de bóvedas y documentos no depende de IP, host, dominio, URL ni ruta de montaje. El instalador funciona en cualquier Linux compatible, sin depender del VMID.
- **Privacidad de proveedores:** `reservado` nunca a externos; `privado` solo con autorización expresa; `publico` a los externos habilitados; sin fallback automático a externos (DO-13, DT-15).
- **Privacidad de Neo4j:** todo Neo4j del proyecto, también los efímeros de pruebas, lleva desactivado el envío de estadísticas de uso al fabricante (`dbms.usage_report.enabled=false`; en contenedor, `NEO4J_dbms_usage__report_enabled: "false"`), por REQ-18. Se comprueba preguntándoselo al servidor (`SHOW SETTINGS 'dbms.usage_report.enabled'`), no leyendo la configuración. La instalación de B08 lo pone y lo comprueba antes de guardar ningún dato.
- **Recursos:** VM110 tiene 8 GB de RAM. Stanza con correferencia alcanza unos 4,3 GB de memoria residente, así que las tareas pesadas (modelos, pruebas con modelos reales, evaluación) se ejecutan de una en una.
