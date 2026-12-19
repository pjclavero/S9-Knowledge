# Encargo del Equipo B — B02.4: proveedores, búsqueda de identidades, procesamiento documental y evaluación

**Estado:** autorizado (19-12-2026, DO-12). Se continúa el trabajo de la PR #325; no se rehace.

**Rama:** `equipo-b/integracion`.

**Normas:** `AGENTS.md`, [`CONTRATO.md`](CONTRATO.md), [`GUIA_EQUIPO_B.md`](GUIA_EQUIPO_B.md), [`PLAN_DE_PRUEBAS.md`](PLAN_DE_PRUEBAS.md) y [`CRITERIOS_DE_ACEPTACION.md`](CRITERIOS_DE_ACEPTACION.md).

**Referencia de implementación obligatoria** (léela entera antes de empezar): [`IMPLEMENTACION_MOTOR_INTEGRADO.md`](IMPLEMENTACION_MOTOR_INTEGRADO.md).

## 1. Objetivo

Que el motor de A funcione sobre interfaces reales de B sin tocar Neo4j ni servicios externos. Para ello B prepara:
- los proveedores;
- los embeddings y la búsqueda de candidatos con Sentence Transformers;
- el procesamiento documental recuperado de la V3.

En paralelo, B completa el corpus y el comparador independiente para H1.

## 2. Qué te toca

| Tarea | Contenido | Especificación |
|---|---|---|
| B0 | Precondiciones, junto con A: lock común y la **solicitud única de modelos** (SD-05): paquetes de Stanza por idioma y un modelo de embeddings, con versión, licencia, tamaño, memoria estimada y finalidad. Propuesta inicial: `intfloat/multilingual-e5-small`. Solo metadatos, sin descargar nada. Inventario de RAM, swap, disco y presión real del anfitrión | §1.1, §5.3, §14 |
| B1 | Contrato y proveedores: PR común coordinada para la búsqueda contextual en `CandidateLookup`, el proveedor local de embeddings en proceso (`ProviderKind`) y los metadatos de versiones. Tú implementas `proveedores.py`; A define la necesidad en `motor.py` | §7 |
| B2 | `EmbeddingModel` con `SentenceTransformer.encode()`, y `CandidateLookup` con coincidencia textual más `semantic_search()` y `pairwise_cos_sim()`, **filtrando por bóveda antes de buscar**. Almacenamiento de evaluación aislado, nunca el Neo4j de VM105. Sin otro algoritmo de similitud ni agrupación usada como confirmación | §5.1 a §5.3 |
| B3 | Procesamiento documental: recuperar de `legacy/v3/` los lectores de PDF, el OCR, la normalización, la fragmentación, los offsets, las regiones visuales, la detección de bóvedas, los proveedores, la seguridad, la cola y el worker. Se adaptan para producir `SourceChunk` y `ProviderSet` (Ollama local, `puede_enviar`, concurrencia 1, `num_ctx` explícito y `finish_reason` honesto). Se copian solo las funciones necesarias, citando su origen | §8, §9 |
| B4 | Corpus y comparador: continuar la PR #325 con el gold del reservado, la adjudicación pendiente y la línea base; comparador independiente calibrado con los ocho errores sembrados. Corpus y comparador se **congelan antes de recibir resultados de A** | §12, §13 |
| B5 | Preparar la ruta `SourceChunk → motor real → KnowledgeBatch` para la comprobación conjunta, sin escritor de producción ni despliegue | §11, pasos 2 y 3 |

## 3. Archivos

| Puedes crear o modificar | No puedes modificar |
|---|---|
| `integration/**` y `evaluation/**` (esquemas, manifiestos, comparador y `BASELINE.md`). En `contracts/`, `proveedores.py`, `fuente.py`, `ejecucion.py`, `publicacion.py` y `web.py`, solo mediante la PR común | `engine/`, `web/` y `deploy/` (B07 y B08), `docs/`, `.github/` y `legacy/` (solo lectura) |

El corpus, el gold, el reservado y los documentos de terceros quedan **fuera** del repositorio. Al equipo A no se le entregan el gold ni el reservado.

## 4. Límites

- Ningún modelo se descarga sin la autorización de SD-05. Las pruebas de CI usan vectores simulados deterministas; las métricas reales llegan después.
- Nada de despliegue, escritura en el Neo4j de producción ni modificación de VM105 antes de superar H1 y recibir autorización expresa.
- No se envía material reservado ni privado a proveedores externos.
- El equipo B detecta errores del motor; no corrige sus resultados.

## 5. Entrega

PR de `equipo-b/integracion` con la entrega de AGENTS.md §5. Incluye el estado del corpus, los componentes recuperados (con su origen), los proveedores, la búsqueda de candidatos, el comparador y el estado de preparación de H1.
