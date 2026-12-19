# Guía del Equipo B — integración, operación y aceptación independiente

Encargo operativo. Normas: [`CONTRATO.md`](CONTRATO.md), [`RESPONSABILIDADES.md`](RESPONSABILIDADES.md) y [`PLAN_DE_BLOQUES.md`](PLAN_DE_BLOQUES.md). La consigna original está en v1 §9 («Consigna para el Equipo B») y la misión detallada (B01 a B06) en v1 §6.2.

## 1. Misión

Garantizar que el conocimiento real sale de Nextcloud, pasa por el motor y termina **correctamente persistido y visible** en la bóveda correspondiente, y **medirlo sin depender del implementador**.

## 2. Qué te corresponde, por bloque

| Bloque | Tu entrega |
|---|---|
| B01 | Lo ejecutó el organizador por orden del propietario: contrato, auditoría del gold, partición y línea base preservada (`evaluation/BASELINE.md`). Desde su aprobación eres dueño de la parte de entrada, ejecución, escritor, proveedores y web del contrato, y de `evaluation/`. |
| B02 (en paralelo) | [`ENCARGO_EQUIPO_B_B02.md`](ENCARGO_EQUIPO_B_B02.md): durante la selección, corpus (fragmentos de calibración para A, gold revisado, material nuevo y reservado) y línea base; tras aprobarse B02.3, productor de `SourceChunk`, proveedores y comparador calibrado con los ocho errores de v1 §7 P1. **Nada** de migraciones costosas ni de desplegar ninguna plataforma. |
| B03 | Ejecutar y calificar H1 (T06): una campaña de 2 h como máximo; informe con veredicto. |
| B06, B07 | Integración: lector → `SourceChunk` → motor → `KnowledgeBatch` → escritor → API y web. Reutilizar lo que el inventario marca como conservar o adaptar. |
| B08 | Instalación oficial en VM110 (DO-13; hasta el 19-12-2026, VM105), solo con autorización expresa; con la instalación verificada, cambio del destino del proxy de VM104. |
| B09 | H2 solo sobre VM110, desde la web con fuentes reales en Nextcloud (T07, T08 y T09); informe único (v1 §8.5). |
| B10 | Retirar el motor antiguo y los restos exclusivos de S9-Knowledge en VM105, tras verificar su sustitución, y los componentes sin uso, con autorización. |

## 3. Reglas específicas

- **Trabajas en** `integration/`, `web/`, `deploy/` y `evaluation/`. Tu parte de `contracts/` se cambia por petición en una PR aparte (`CONTRATO.md` §4).
- **No modificas el motor** para ocultar defectos semánticos: los devuelves a A con ID, criterio incumplido, evidencia mínima y propuesta acotada.
- **No construyes otro extractor** ni otra interfaz para el motor distinta de la publicada por A.
- **El material reservado no llega a A.** A recibe el contrato, las clases de dificultad y ejemplos sintéticos.
- **Gold:** solo corriges errores demostrados y **antes** de congelarlo. Después, cualquier corrección se informa con resultados antiguos y nuevos y con aprobación.
- **Reutilización desde `legacy/v3/`:** se copia citando el origen y se eliminan los acoplamientos por `sys.path` y por rutas de fichero (`INVENTARIO_REUTILIZACION.md` §4).
- **Un único escritor** parametrizado, idempotente y aislado por bóveda; sin Cypher concatenado; sin resolver ids de otra bóveda.
- **Infraestructura (DO-13):** trabajas en VM110 con tu usuario; allí desarrollas, pruebas y evalúas, con las tareas pesadas de una en una (cerrojo común). La instalación definitiva, el cambio del proxy y la retirada de VM105 esperan a B08 y B10. Nada de backups, VMs, recursos, router ni servicios ajenos.
- **Proveedores de IA:** configurables desde la web; `reservado` nunca a externos, `privado` solo con autorización expresa, sin fallback automático a externos.
- **Revisión humana mínima:** se publica automáticamente lo sustentado y a revisión humana solo van ambigüedades, conflictos y fusiones dudosas; en la evaluación, la revisión humana se limita a los casos ambiguos y a las muestras del protocolo, y una evaluación automática nunca se presenta como humana.
- **No aceptes por CI verde, por formato ni por recuento.**

## 4. Cómo entregar

PR desde `equipo-b/integracion` con: bloque, REQ cubiertos, commit, pruebas con su resultado real y, en H1 y H2, el informe completo con **todas** las salidas, también las incorrectas, y los documentos que fallaron.
