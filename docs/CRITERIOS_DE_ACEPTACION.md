# Criterios de aceptación

Concreción operativa de v1 §8.3 (`CONTRATO.md` §1): si algo diverge, prevalece v1. **Estado: PROPUESTOS; el propietario debe ratificarlos antes de congelar el corpus en B01** (v1 §10; DP-04). Una vez ratificados quedan congelados: no se rebajan para aprobar un resultado (REQ-20).

Origen: v1 §8.3 y el encargo de dirección del 19-12-2026, que coinciden en todas las cifras. El encargo separa atributos, eventos y cronología; v1 los agrupa con el mismo mínimo.

## 1. Calidad del conocimiento (H1 y H2)

Se mide sobre los **hechos publicados** (en H1, sobre el lote que se publicaría; en H2, sobre lo persistido en Neo4j), no sobre los candidatos.

| Métrica | Precisión mínima | Recobrado mínimo | F1 mínimo derivado |
|---|---:|---:|---:|
| Entidades canónicas | 85 % | 75 % | ≈ 79,7 % |
| Relaciones dirigidas | 75 % | 60 % | ≈ 66,7 % |
| Identidades (pares de menciones) | 95 % | 75 % | ≈ 83,8 % |
| Atributos | 75 % | 60 % | ≈ 66,7 % |
| Eventos | 75 % | 60 % | ≈ 66,7 % |
| Cronología | 75 % | 60 % | ≈ 66,7 % |

- Se aplican **al conjunto y a cada ámbito** suficientemente representado (rol, novela, historia, mundo). Un promedio global no aprueba un ámbito fallido.
- Una categoría sin gold suficiente es **N/A con motivo**, y se completa el corpus antes de congelarlo. Un criterio obligatorio no evaluable **impide aceptar**.
- No se acepta subir la precisión a costa del recobrado (DO-06).
- Cómo se cuentan TP, FP y FN y qué es una coincidencia: [`PLAN_DE_PRUEBAS.md`](PLAN_DE_PRUEBAS.md) §5.

## 2. Condiciones absolutas

| ID | Condición | Mínimo |
|---|---|---|
| CA-01 | Etiquetas y relaciones semánticas visibles en castellano | 100 % (nombres propios y citas exceptuados) |
| CA-02 | Hechos publicados con fuente y anclaje comprobable; además se mide su soporte semántico | 100 % |
| CA-03 | Afirmaciones inventadas aceptadas detectadas en el material evaluado | 0 |
| CA-04 | Fugas entre bóvedas | 0 |
| CA-05 | Duplicados indebidos, también tras reprocesar | 0 |
| CA-06 | Estados y cobertura: documentos incompletos marcados como completos; todos los fragmentos contabilizados; en H2, todos los materiales válidos completos y verificables | 0 completos falsos; 100 % contabilizado |
| CA-07 | Tiempo por trabajo; en H1, campaña acotada; en H2, tiempo total estimado en H1 y medido | ≤ 2 h por trabajo; el resto queda como continuación contabilizada |
| CA-08 | H2: cada bóveda con gold no vacía tiene conocimiento válido visible en la web; 0 divergencias entre Neo4j y la web; acceso externo autenticado real | Obligatorio |
| CA-09 | Rendimiento comparable no peor que la línea base, salvo excepción aprobada | Obligatorio en H1 y H2 |

## 3. Puntos que el propietario debe decidir al ratificar (DP-04)

1. **Exigencias anteriores más altas.** v1 §8.3 manda que prevalezcan si existían. La documentación archivada fijaba para la **aceptación automática** una precisión ≥ 0,98 y una tasa de falsas aceptaciones ≤ 0,02 (`legacy/v3/docs/coordination/sequential-program/block-8-review-policy-report.md`, `legacy/v3/docs/v3/00-audit-current-system.md`). Es una métrica distinta (la calidad de lo que se acepta sin humano), más exigente que el 75 % de relaciones. **Propuesta del organizador:** mantenerla como criterio adicional de la decisión automática, medida en H1. Para entidades, el criterio anterior era R ≥ 0,70; el nuevo, 0,75, ya es más alto.
2. **Tamaño mínimo de muestra** por ámbito y categoría para que una tasa cuente (v1 §8.3). Propuesta: al menos 30 hechos gold por categoría y ámbito en H2, y al menos 15 en H1; por debajo, se listan todos los hechos y errores y la categoría es N/A con motivo.
3. **Referencias históricas.** F1 84,6 % (entidades) y 16,3 % (relaciones) proceden de otras pruebas; la última validación real dio 63,2 % y 7,3 %. Ninguna es comparable salvo con el mismo corpus, modelo y método (v1 §2.1). Son contexto, no umbrales.

## 4. Veredicto

Cada criterio se informa como **conforme**, **no conforme** o **no evaluable**. Conclusión única: **APROBADO** o **NO APROBADO**. Un hito con cualquier criterio obligatorio no conforme o no evaluable es NO APROBADO, aunque el CI esté verde.
