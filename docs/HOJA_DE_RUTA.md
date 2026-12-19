# Hoja de ruta

Documento explicativo. Las acciones de cada fase están en v1 §7; los bloques, sus fichas y su estado, en [`PLAN_DE_BLOQUES.md`](PLAN_DE_BLOQUES.md). Aquí se muestra el orden, las dependencias y los puntos de parada.

## 1. Fases de v1 y bloques del encargo

| Fase v1 | Bloques | Contenido | Responsable |
|---|---|---|---|
| (preparación) | B00 | Archivo de la V3, documentación, CI | Organizador |
| P0 y P1 | B01 | Línea base, inventarios, contrato ejecutable, criterios ratificados, metodología de evaluación y encargos | Organizador, por orden del propietario |
| P2 | B02.1-B02.3 | Selección de la arquitectura del motor: comparación técnica, comprobaciones mínimas de como máximo dos finalistas y aprobación de **una** arquitectura (`SELECCION_MOTOR.md`) | A (B prepara el corpus en paralelo) |
| P2 | B02.4 | Implementación de la arquitectura de DO-12 (Stanza + LangExtract + Sentence Transformers), una sola vez, según [`IMPLEMENTACION_MOTOR_INTEGRADO.md`](IMPLEMENTACION_MOTOR_INTEGRADO.md) | A (motor) y B (proveedores, embeddings, búsqueda de candidatos, procesamiento documental, corpus y comparador) |
| P2 y **H1** | B03 | Evaluación independiente H1 | B |
| P3 | B04, B05 | Motor completo: extracción, identidad y relaciones; atributos, eventos, cronología y evidencias | A |
| P3 | B06, B07 | Integración Nextcloud, worker y Neo4j; web y administración | B |
| P4 | B08 | Instalación definitiva en VM110 (DO-13; hasta el 19-12-2026, VM105) | B |
| P4 y **H2** | B09 | Evaluación integral H2, solo sobre VM110 | B |
| P5 | B10 | Retirada del motor anterior y de los componentes anteriores (VM105), y cierre | A y B |

## 2. Dependencias

```text
B00 ──► B01 ──┬──► B02.1-3 (A) ─► B02.4 (A) ─► B03 = H1 ─┬─► B04 (A) ─► B05 (A) ─┐
              │                            │                           ├──► B08 ──► B09 = H2 ──► B10
              └──► preparación de B ───────┴──► B06 (B) ──► B07 (B) ───┘
                   (corpus, gold, evaluador,      ▲
                    adaptaciones sin coste)       └── consume el motor de A por el contrato
```

- **B00 y B01 aprobados** antes de abrir las ramas de los equipos (ramas creadas desde `main`, ver `ESTADO_DEL_PROYECTO.md`).
- **Primero seleccionar, después implementar una sola vez y finalmente verificar.** Ninguna adaptación ni implementación antes de aprobar B02.3. Arquitectura decidida (DO-12): Stanza, LangExtract y Sentence Transformers, con una sola arquitectura, un solo motor, un solo contrato, una sola canalización, un solo escritor canónico y un solo grafo publicado (DO-10).
- **Contrato congelado (B01)** antes de que nadie desarrolle contra él.
- **Criterios ratificados (B01)** antes de evaluar nada.
- **H1 aprobado** antes de cualquier integración costosa (B04-B07 en su parte dependiente del motor). Durante B02 y B03, B solo prepara corpus, evaluador, adaptaciones contractuales baratas y lo que no dependa de H1 (v1 §6.4).
- **Un solo SHA candidato** entra en B08; el mismo artefacto se instala y se evalúa en H2.
- **Infraestructura (DO-13):** VM110 es la única máquina del proyecto. Su **preparación** (usuarios, directorios, entorno común, modelos y montaje de Nextcloud en solo lectura) está autorizada desde el 19-12-2026 y no adelanta B08: la instalación definitiva, el cambio de destino del proxy de VM104 y la retirada de VM105 siguen en B08 y B10, con sus autorizaciones.

## 3. Puntos de parada obligatorios

| Hito | Decide | Si no se supera |
|---|---|---|
| Aprobación B00 | Propietario | Se corrige B00; no empieza nada más |
| Aprobación B01 (contrato y criterios) | Propietario | No se abren las ramas de los equipos |
| **Aprobación B02.3** (arquitectura del motor) | Propietario | No empieza ninguna implementación; A corrige la propuesta de selección |
| **H1** (fin de B03) | Propietario | Se para el avance. B presenta las causas medidas y A presenta la causa y la solución estimada en el motor (v1 §9); juntas, clasifican las causas (extracción o modelo, dependencia, identidad, evidencia, tiempo o infraestructura), alternativas y coste de una corrección acotada. Sin otras cinco pruebas ni cambio de plataforma por iniciativa propia (v1 §7 P2). H1 no es otra ronda de selección: los defectos se clasifican como implementación, configuración, limitación del modelo o incompatibilidad de la arquitectura, con causa, evidencia y solución propuesta (DO-10) |
| **H2** (fin de B09) | Propietario | NO FUNCIONA; corrección concreta con responsable y estimación; sin declarar la versión entregada |

## 4. Esfuerzo orientativo (v1 §7)

B01: hasta una jornada conjunta. B02.1-B02.3: revisión de código y como máximo dos comprobaciones mínimas. B02.4-B03: hasta dos jornadas más una ventana de inferencia de 2 h como máximo. B04-B08: de tres a cinco jornadas si H1 se supera y las dependencias son compatibles. El tiempo del corpus de H2 se estima con el rendimiento medido en H1. Un exceso sustancial se comunica y se decide; no se amplía por iniciativa propia.
