# Guía del Equipo B — integración, operación y aceptación independiente

Encargo operativo. Normas: [`CONTRATO.md`](CONTRATO.md), [`RESPONSABILIDADES.md`](RESPONSABILIDADES.md) y [`PLAN_DE_BLOQUES.md`](PLAN_DE_BLOQUES.md). La consigna original está en v1 §9 («Consigna para el Equipo B») y la misión detallada (B01 a B06) en v1 §6.2.

## 1. Misión

Garantizar que el conocimiento real sale de Nextcloud, pasa por el motor y termina **correctamente persistido y visible** en la bóveda correspondiente, y **medirlo sin depender del implementador**.

## 2. Qué te corresponde, por bloque

| Bloque | Tu entrega |
|---|---|
| B01 | `evaluation/BASELINE.md`, en solo lectura y sin tocar nada: VM105, ia-server, modelo, embeddings, contexto, recursos y commit instalado. Auditoría de la calidad del gold existente (validación de diciembre, ver `ESTADO_DEL_PROYECTO.md` §3). Manifiestos del corpus de calibración y del reservado, congelados con hashes **antes** de recibir resultados de A. Origen del contrato (`SourceChunk`) y recibo de escritura. Evaluador calibrado con los ocho errores de v1 §7 P1. |
| B02 (en paralelo) | Corpus, evaluador, adaptaciones contractuales baratas y correcciones inequívocas de castellano. **Nada** de migraciones costosas ni de desplegar Graphiti. |
| B03 | Ejecutar y calificar H1 (T06): una campaña de 2 h como máximo; informe con veredicto. |
| B06, B07 | Integración: lector → `SourceChunk` → motor → `KnowledgeBatch` → escritor → API y web. Reutilizar lo que el inventario marca como conservar o adaptar. |
| B08 | Instalación oficial en VM105, solo con autorización expresa. |
| B09 | H2 desde la web con fuentes reales en Nextcloud (T07, T08 y T09); informe único (v1 §8.5). |
| B10 | Retirar el motor antiguo de VM105 y los componentes sin uso, con autorización. |

## 3. Reglas específicas

- **Trabajas en** `integration/`, `web/`, `deploy/`, `evaluation/` y en la parte de origen y recibo de `contracts/`.
- **No modificas el motor** para ocultar defectos semánticos: los devuelves a A con ID, criterio incumplido, evidencia mínima y propuesta acotada.
- **No construyes otro extractor** ni otra interfaz para el motor distinta de la publicada por A.
- **El material reservado no llega a A.** A recibe el contrato, las clases de dificultad y ejemplos sintéticos.
- **Gold:** solo corriges errores demostrados y **antes** de congelarlo. Después, cualquier corrección se informa con resultados antiguos y nuevos y con aprobación.
- **Reutilización desde `legacy/v3/`:** se copia citando el origen y se eliminan los acoplamientos por `sys.path` y por rutas de fichero (`INVENTARIO_REUTILIZACION.md` §4).
- **Un único escritor** parametrizado, idempotente y aislado por bóveda; sin Cypher concatenado; sin resolver ids de otra bóveda.
- **Infraestructura:** hasta B08 solo lees (y solo si el bloque lo pide). Nada de backups, VMs, recursos, router ni servicios ajenos.
- **No aceptes por CI verde, por formato ni por recuento.**

## 4. Cómo entregar

PR desde `equipo-b/integracion` con: bloque, REQ cubiertos, commit, pruebas con su resultado real y, en H1 y H2, el informe completo con **todas** las salidas, también las incorrectas, y los documentos que fallaron.
