# Plan de bloques y revisiones

**Única fuente normativa** de los bloques, su orden, sus entregables y sus revisiones (`CONTRATO.md` §1). Su estado vivo se refleja en [`ESTADO_DEL_PROYECTO.md`](ESTADO_DEL_PROYECTO.md).

Estados posibles: `no iniciado` · `autorizado` · `en curso` · `en revisión` · `aprobado` · `rechazado`. Un bloque solo empieza con estado `autorizado`.

## 1. Resumen

| Bloque | Objetivo | Responsable | Depende de | Estado |
|---|---|---|---|---|
| B00 | Archivo, documentación y preparación del CI | Organizador | — | aprobado |
| B01 | Contrato técnico compartido, línea base, metodología y encargos | Organizador (orden del propietario) | B00 | aprobado |
| B02 | Selección de la arquitectura del motor (B02.1-B02.3) e implementación única (B02.4) | A y B en paralelo | B01 | B02.3 cerrado (DO-12); B02.4 en curso |
| B03 | Evaluación independiente **H1** | B | B02 y la preparación paralela de B (corpus, gold y comparador congelados) | no iniciado |
| B04 | Extracción, identidad y relaciones | A | H1 aprobado | no iniciado |
| B05 | Atributos, eventos, cronología y evidencias | A | B04 | no iniciado |
| B06 | Integración con Nextcloud, worker y Neo4j | B | H1 aprobado, contrato | no iniciado |
| B07 | Web y administración | B | B06 | no iniciado |
| B08 | Instalación definitiva en VM110 (DO-13) | B | B05, B07; SHA candidato | no iniciado |
| B09 | Evaluación integral **H2**, solo sobre VM110 | B | B08 | no iniciado |
| B10 | Retirada del motor anterior, de los componentes anteriores y cierre | A y B | H2 aprobado | no iniciado |

**Infraestructura (DO-13, 19-12-2026).** VM110 («S9-Knowledge») es la única máquina del proyecto. Hasta el 19-12-2026 la instalación definitiva estaba prevista en VM105 (DO-04). La **preparación de VM110** (usuarios por equipo, directorios del instalador, entorno común según el lock, modelos de SD-05 y montaje de Nextcloud en solo lectura) está **autorizada** y no adelanta B08. Los criterios de aceptación no cambian.

## 2. Fichas

Cada ficha tiene: requisitos (IDs de `CONTRATO.md`), responsable, dependencias, archivos afectados, entregables, pruebas, criterios de aceptación, estado, commit o PR y resultado de la revisión. Los dos últimos campos se rellenan al cerrar.

### B00 — Archivo, documentación y CI
- **Requisitos:** REQ-23, REQ-24, REQ-25.
- **Responsable:** organizador. **Depende de:** —.
- **Archivos:** todo el árbol (movido a `legacy/v3/`), `README.md`, `LICENSE`, `AGENTS.md`, `docs/*`, `.github/*`.
- **Entregables:** archivo con etiqueta y manifiesto; documentación de §10 del encargo; CI nuevo; propuesta de protecciones; informe B00.
- **Pruebas:** CI nuevo en la PR (grupos 1 y 5, autopruebas incluidas); verificación del historial (`git log --follow`), del recuento de renombrados y de las etiquetas en el remoto.
- **Criterios:** nada perdido (todas las ramas con trabajo etiquetadas); `main` sin código activo de la V3; archivo inerte; todos los documentos enlazados desde el README; una fuente normativa por materia; infraestructura sin tocar.
- **Estado:** aprobado el 19-12-2026 (DO-07). **PR:** #321, merge commit `9cf0e98`. **Revisión:** independiente con 19 hallazgos, todos corregidos (`fdda38a`).

### B01 — Contrato técnico compartido
- **Requisitos:** REQ-02 a REQ-08, REQ-13, REQ-20, REQ-21 y REQ-26.
- **Responsable:** el organizador, por orden del propietario del 19-12-2026 (los equipos aún no existían). Desde la aprobación, cada parte de `contracts/` pasa a su dueño (`RESPONSABILIDADES.md` §2). **Depende de:** B00 aprobado.
- **Archivos:** `contracts/` (nuevo), `evaluation/BASELINE.md`, `evaluation/manifiestos/`, `docs/*` (decisiones, criterios ratificados, plan de pruebas, ficha de Graphiti, encargos y estado) y `.github/` (el grupo 2 prueba el contrato).
- **Entregables:**
  - contrato ejecutable v1: DTO, JSON Schema generados, ejemplos neutrales, validador, errores, interfaces y pruebas T01;
  - criterios ratificados;
  - metodología de evaluación: auditoría del gold de diciembre, partición, calendario de congelación, formato del gold, equivalencia y comparador;
  - línea base preservada en solo lectura;
  - ficha de viabilidad de Graphiti;
  - distribución de archivos y accesos;
  - encargos de A y B.
- **Movido, con su motivo:**
  - Congelar el gold y calibrar el comparador pasan a la preparación paralela de B. Exigen revisión humana del gold (DP-13) y material nuevo (DP-14), y se hacen siempre antes de recibir resultados de A (`PLAN_DE_PRUEBAS.md` §3.3).
  - La lista exacta de módulos reutilizados pasa a B02 (A).
- **Pruebas:** T01 en el grupo 2 del CI: 50 pruebas. 20 mutaciones del validador y de los DTO ponen la batería en rojo: aislamiento (también del hablante), soporte, anclaje de texto, de documento y de región visual, fragmento ausente, menciones, aceptación indebida, operaciones de identidad, extremos, predicado genérico por raíz, estados del lote y del trabajo, privacidad e idempotencia (también simétrica).
- **Criterios:**
  - ambos equipos importan el mismo paquete;
  - criterios ratificados;
  - ningún modelo descargado ni infraestructura tocada;
  - revisión independiente única conforme.
- **Estado:** aprobado el 19-12-2026. **PR:** #323, merge commit `ddc60b6`. **Revisión:** independiente única, NO CONFORME con 25 hallazgos, todos corregidos; CI ajustado a la orden de aprobación (grupo sin código = no aplicable).

### B02 — Selección de la arquitectura del motor e implementación única
- **Requisitos:** REQ-01 a REQ-07, REQ-13, REQ-15 y REQ-22.
- **Responsable:** A. **Depende de:** B01. **Encargo:** [`ENCARGO_EQUIPO_A_B02.md`](ENCARGO_EQUIPO_A_B02.md). En paralelo, B ejecuta [`ENCARGO_EQUIPO_B_B02.md`](ENCARGO_EQUIPO_B_B02.md).
- **Etapas** (un mismo desarrollo, una sola rama, sin un proyecto ni un motor por alternativa):

  | Etapa | Trabajo | Salida |
  |---|---|---|
  | B02.1 | Comparación técnica de las tecnologías (como mínimo las ocho de DO-10) y de las combinaciones razonables de dos bibliotecas; descarte de las incompatibles | Matriz en `SELECCION_MOTOR.md` |
  | B02.2 | Comprobaciones prácticas mínimas de como máximo dos finalistas, solo para resolver incertidumbres relevantes; presupuesto común de 60 min de inferencia para todo B02 | Resultados medidos en `SELECCION_MOTOR.md` |
  | B02.3 | Recomendación de **una** arquitectura y su plan de implementación | **Parada: aprobación del propietario** |
  | B02.4 | Implementación de la arquitectura de DO-12 según [`IMPLEMENTACION_MOTOR_INTEGRADO.md`](IMPLEMENTACION_MOTOR_INTEGRADO.md) §11 pasos 1-3: precondiciones y extensión mínima del contrato, integración de Stanza y LangExtract, identidades con Sentence Transformers, verificación y comprobación funcional conjunta | PR de A (motor) y PR de B (proveedores, embeddings, búsqueda de candidatos, procesamiento documental, corpus y comparador) |

- **Archivos:** en B02.4, A en `engine/` y B en `integration/` y `evaluation/`; la extensión del contrato, en una PR común coordinada por el organizador (`CONTRATO.md` §4).
- **Pruebas:** T01 a T03 en CI según la especificación §12; las métricas semánticas solo cuentan con modelos y documentos reales.
- **Criterios:** una sola arquitectura con responsabilidades exactas por biblioteca; capacidades nativas verificadas en código, separando lo medido de lo estimado; sin adaptaciones antes de aprobar B02.3; requisitos del producto intactos.
- **Estado:** B02.1-B02.3 terminados; propuesta de A (PR #327) sustituida por la decisión del propietario DO-12, que cierra B02.3. **B02.4 en curso** desde el 19-12-2026: contrato 1.1.0 integrado (PR #330, merge commit `eee0f85`), modelos aprobados (SD-05) y desarrollo y pruebas en VM110 (DO-13). **Revisión:** B02.1-B02.3, conforme con observaciones (12 hallazgos corregidos).

### B03 — Evaluación independiente H1
- **Requisitos:** REQ-20, REQ-21 y todos los de calidad.
- **Responsable:** B. **Depende de:** B02.4 (arquitectura aprobada e implementada).
- **Archivos:** `evaluation/` (código e informe; los datos reservados fuera del repo).
- **Entregables:** una única campaña en una ventana de inferencia de 2 h como máximo, con material de los cuatro ámbitos que incluya material no visto por A; métricas por ámbito con TP, FP y FN; tiempos y recursos, con la carga en frío aparte; fallos clasificados; comparación con la línea base solo si es legítima; estimación de la campaña de H2; informe H1 con veredicto.
- **Pruebas:** T06.
- **Criterios:** los de `CRITERIOS_DE_ACEPTACION.md`. Lo incompleto cuenta.
- **Parada:** decisión del propietario.
- **Estado:** no iniciado. **Commit/PR:** —. **Revisión:** —.

### B04 — Extracción, identidad y relaciones
- **Requisitos:** REQ-02, REQ-03, REQ-06, REQ-07. **Responsable:** A. **Depende de:** H1 aprobado.
- **Archivos:** `engine/`.
- **Entregables:** correcciones autorizadas tras H1 y capacidades completas de identidad y relaciones; motor y dependencias congelados con lock.
- **Pruebas:** T02, T03 y nueva medición **solo** de la porción afectada, con la misma configuración (v1 §7 P3).
- **Criterios:** sin regresión de calidad frente a H1; sin vocabulario por obra.
- **Estado:** no iniciado. **Commit/PR:** —. **Revisión:** —.

### B05 — Atributos, eventos, cronología y evidencias
- **Requisitos:** REQ-04, REQ-05. **Responsable:** A. **Depende de:** B04.
- **Archivos:** `engine/`.
- **Entregables:** capacidades completas de atributos, eventos, cronología y evidencias; entrega final de A con commit, lock, documentación del núcleo y lista de piezas antiguas que se desactivan.
- **Pruebas:** T02, T03 y nueva medición solo de la porción afectada, con la misma configuración.
- **Criterios:** sin regresión frente a H1; evidencia localizable en el 100 % de los hechos; sin fechas ni participantes fabricados.
- **Estado:** no iniciado. **Commit/PR:** —. **Revisión:** —.

### B06 — Integración con Nextcloud, worker y Neo4j
- **Requisitos:** REQ-08 a REQ-10, REQ-13, REQ-14, REQ-18. **Responsable:** B. **Depende de:** H1 aprobado y contrato.
- **Archivos:** `integration/`.
- **Entregables:** lector y normalizador hacia `SourceChunk`; handler del worker para el motor nuevo; puerto único de proveedor IA; escritor único idempotente y transaccional, aislado por bóveda, con migración mínima; progreso, checkpoints, reanudación y estados honestos.
- **Pruebas:** T04 (Neo4j efímero en CI); prueba real de OCR y visión si H1 no la incluyó.
- **Criterios:** sin heredar la semántica de aceptación de la V3; sin dos escritores.
- **Estado:** no iniciado. **Commit/PR:** —. **Revisión:** —.

### B07 — Web y administración
- **Requisitos:** REQ-06, REQ-11, REQ-12. **Responsable:** B. **Depende de:** B06.
- **Archivos:** `web/`.
- **Entregables:** árbol, grafo, ficha con alias, atributos, eventos, fechas, fuente y evidencia; etiquetas del vocabulario nuevo en castellano en todas las rutas; administración de bóvedas, modelos, cola, reintento y reprocesado.
- **Pruebas:** T05; contrato de login en navegador; métodos de escritura no aceptan GET.
- **Criterios:** 100 % de etiquetas visibles en castellano; ninguna divergencia entre Neo4j y la web; ningún candidato mostrado como hecho.
- **Estado:** no iniciado. **Commit/PR:** —. **Revisión:** —.

### B08 — Instalación definitiva en VM110
- **Requisitos:** REQ-16, REQ-17, REQ-19. **Responsable:** B. **Depende de:** B05 y B07, y un SHA candidato único. Ubicación según DO-13 (hasta el 19-12-2026, VM105).
- **Archivos:** `deploy/`.
- **Entregables:** instalación con el instalador oficial, que funciona en cualquier Linux compatible sin depender del VMID; registro del commit instalado, la salud de los servicios, el worker, el proveedor y la conectividad; conexión a Nextcloud y proveedores de IA configurados desde la web. Con la instalación verificada, cambio del destino de S9-Knowledge en el proxy de VM104 a VM110.
- **Autorización expresa del propietario antes de la instalación definitiva y antes de cambiar el proxy.** Antes de B08 se resuelve la excepción de SD-06 o se pide decisión expresa.
- **Pruebas:** verificación del instalador, salud de los servicios, Neo4j sin envío de estadísticas de uso (REQ-18, `ARQUITECTURA.md`), login autenticado por la URL externa (sin guardar credenciales).
- **Criterios:** instalado el mismo SHA candidato; servicios ajenos, router y Nextcloud intactos; sin backups automáticos.
- **Estado:** no iniciado. **Commit/PR:** —. **Revisión:** —.

### B09 — Evaluación integral H2
- **Requisitos:** todos. **Responsable:** B. **Depende de:** B08. Solo sobre la instalación de VM110.
- **Archivos:** `evaluation/` (código e informe; los datos reservados fuera del repo).
- **Entregables:** H2 según v1 §7 P4, pasos 1 a 9, iniciado desde la web; informe único de aceptación (v1 §8.5).
- **Pruebas:** T07, T08 y T09.
- **Criterios:** todos los de `CRITERIOS_DE_ACEPTACION.md`, por bóveda y por ámbito.
- **Parada:** decisión del propietario.
- **Estado:** no iniciado. **Commit/PR:** —. **Revisión:** —.

### B10 — Retirada del motor anterior y cierre
- **Requisitos:** REQ-15, REQ-17. **Responsable:** B (retirada y operación) y A (documentación del núcleo). **Depende de:** H2 aprobado.
- **Entregables:** desactivar las rutas de ejecución de la V3 en VM105 y retirar allí los restos exclusivos de S9-Knowledge, tras verificar su sustitución en VM110 (VM105 conserva sus servicios compartidos); retirar los componentes propios sin uso demostrado, SilverBullet incluido si procede, con autorización; manual web; versión, URL y límites demostrados. Sin una nueva ola de funcionalidades.
- **Archivos:** `deploy/` (retirada), `docs/` (manual y estado), `engine/` (documentación del núcleo).
- **Pruebas:** repetir solo las comprobaciones de H2 afectadas por la retirada; verificar que la web y el worker siguen sanos.
- **Criterios:** ningún runtime de la V3 activo; ningún servicio ajeno tocado; Git conserva la historia; sin backups ni segundo motor.
- **Estado:** no iniciado. **Commit/PR:** —. **Revisión:** —.

## 3. Procedimiento de trabajo en paralelo

1. Con B00 y B01 aprobados, el organizador crea **desde el mismo commit de `main`** (el del contrato) las ramas `equipo-a/motor` y `equipo-b/integracion` (DP-02), cada una con su propio worktree. A empieza B02 ([`ENCARGO_EQUIPO_A_B02.md`](ENCARGO_EQUIPO_A_B02.md)) y B, a la vez, su preparación ([`ENCARGO_EQUIPO_B_B02.md`](ENCARGO_EQUIPO_B_B02.md)).
2. Cada equipo trabaja **solo** en sus directorios (`RESPONSABILIDADES.md`). Un cambio en `contracts/` se pide al organizador y lo materializa un único responsable en un PR aparte a `main`; después cada rama incorpora `main`.
3. A publica pronto una interfaz funcional mínima del motor; B la consume y no implementa otra.
4. Preferencia por dos PR acotados por bloque, no docenas de ramas. Las ramas de equipo se integran en `main` por PR con «Control obligatorio» verde y revisión.
5. Integración final (antes de B08): B incorpora el commit exacto del motor validado en una única candidata y registra SHA, lock de dependencias y configuración.
6. Defecto semántico detectado por B: se abre un registro con ID, criterio incumplido, evidencia mínima, responsable (A), solución acotada y estimación. B no lo parchea.

## 4. Plan de revisiones

- **Cada bloque tiene una revisión independiente** antes de pasar a `aprobado`. Revisa alguien que no sea su autor: un revisor del organizador, sin contexto del implementador, más el otro equipo cuando el bloque produce algo que este consume.
- **Lista de comprobación (REQ-25):** (1) cumplimiento del contrato y de los REQ de la ficha; (2) corrección funcional; (3) calidad del código; (4) ausencia de desviaciones de arquitectura y alcance; (5) ausencia de duplicaciones; (6) pruebas necesarias, ni más ni menos; (7) documentación actualizada.
- **Alcance:** solo el diff del bloque y sus dependencias. **No** se audita el repositorio entero en cada bloque.
- **Ante un defecto:** se corrige y se repiten solo las pruebas afectadas y las regresiones necesarias. **Máximo dos rondas de revisión** por bloque; si a la segunda persiste un defecto, el organizador lo eleva al propietario con causa y coste.
- **Resultado:** una nota breve en la PR (conforme o no conforme, con IDs de hallazgos) y una línea en `ESTADO_DEL_PROYECTO.md`. No se producen informes repetitivos.
- **H1 y H2** son las dos revisiones formales de calidad del producto, y las ejecuta B.
