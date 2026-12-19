# Hoja de ruta

Documento explicativo. Las acciones de cada fase están en v1 §7; los bloques, sus fichas y su estado, en [`PLAN_DE_BLOQUES.md`](PLAN_DE_BLOQUES.md). Aquí se muestra el orden, las dependencias y los puntos de parada.

## 1. Fases de v1 y bloques del encargo

| Fase v1 | Bloques | Contenido | Responsable |
|---|---|---|---|
| (preparación) | B00 | Archivo de la V3, documentación, CI | Organizador |
| P0 y P1 | B01 | Línea base, inventarios, contrato ejecutable, criterios ratificados, metodología de evaluación y encargos | Organizador, por orden del propietario |
| P2 | B02 | Corte vertical mínimo del motor real | A |
| P2 y **H1** | B03 | Evaluación independiente H1 | B |
| P3 | B04, B05 | Motor completo: extracción, identidad y relaciones; atributos, eventos, cronología y evidencias | A |
| P3 | B06, B07 | Integración Nextcloud, worker y Neo4j; web y administración | B |
| P4 | B08 | Instalación definitiva en VM105 | B |
| P4 y **H2** | B09 | Evaluación integral H2 | B |
| P5 | B10 | Retirada del motor anterior y cierre | A y B |

## 2. Dependencias

```text
B00 ──► B01 ──┬──► B02 (A) ──► B03 = H1 ──┬──► B04 (A) ──► B05 (A) ──┐
              │                            │                           ├──► B08 ──► B09 = H2 ──► B10
              └──► preparación de B ───────┴──► B06 (B) ──► B07 (B) ───┘
                   (corpus, gold, evaluador,      ▲
                    adaptaciones sin coste)       └── consume el motor de A por el contrato
```

- **B00 y B01 aprobados** antes de abrir las ramas de los equipos.
- **Contrato congelado (B01)** antes de que nadie desarrolle contra él.
- **Criterios ratificados (B01)** antes de evaluar nada.
- **H1 aprobado** antes de cualquier integración costosa (B04-B07 en su parte dependiente del motor). Durante B02 y B03, B solo prepara corpus, evaluador, adaptaciones contractuales baratas y lo que no dependa de H1 (v1 §6.4).
- **Un solo SHA candidato** entra en B08; el mismo artefacto se instala y se evalúa en H2.

## 3. Puntos de parada obligatorios

| Hito | Decide | Si no se supera |
|---|---|---|
| Aprobación B00 | Propietario | Se corrige B00; no empieza nada más |
| Aprobación B01 (contrato y criterios) | Propietario | No se abren las ramas de los equipos |
| **H1** (fin de B03) | Propietario | Se para el avance. B presenta las causas medidas y A presenta la causa y la solución estimada en el motor (v1 §9); juntas, clasifican las causas (extracción o modelo, dependencia, identidad, evidencia, tiempo o infraestructura), alternativas y coste de una corrección acotada. Sin otras cinco pruebas ni cambio de plataforma por iniciativa propia (v1 §7 P2) |
| **H2** (fin de B09) | Propietario | NO FUNCIONA; corrección concreta con responsable y estimación; sin declarar la versión entregada |

## 4. Esfuerzo orientativo (v1 §7)

B01: hasta una jornada conjunta. B02-B03: hasta dos jornadas más una ventana de inferencia de 2 h como máximo. B04-B08: de tres a cinco jornadas si H1 se supera y las dependencias son compatibles. El tiempo del corpus de H2 se estima con el rendimiento medido en H1. Un exceso sustancial se comunica y se decide; no se amplía por iniciativa propia.
