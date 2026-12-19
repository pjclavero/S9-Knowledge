# Criterios de aceptación

Concreción operativa de v1 §8.3 (`CONTRATO.md` §1). **Estado: RATIFICADOS por el propietario el 19-12-2026 (DP-04 resuelta). Congelados: no se modifican** (orden de ratificación: «No modificar estos criterios posteriormente»; REQ-20). Si algo diverge, prevalecen v1 y la orden de ratificación.

Cómo se cuentan TP, FP y FN, qué es una coincidencia y cómo se forma el corpus: [`PLAN_DE_PRUEBAS.md`](PLAN_DE_PRUEBAS.md) §3-§5.

## 1. Umbrales de calidad

| Métrica | Precisión mínima | Recobrado mínimo | F1 derivado (informativo) |
|---|---:|---:|---:|
| Entidades canónicas | 85 % | 75 % | ≈ 79,7 % |
| Relaciones dirigidas | 75 % | 60 % | ≈ 66,7 % |
| Identidades (pares de menciones) | 95 % | 75 % | ≈ 83,8 % |
| Atributos | 75 % | 60 % | ≈ 66,7 % |
| Eventos | 75 % | 60 % | ≈ 66,7 % |
| Cronología | 75 % | 60 % | ≈ 66,7 % |
| Conocimiento aceptado automáticamente | **98 %** | se mide la **cobertura final** (§2) | — |

- Se aplican **al conjunto y a cada uno de los cuatro ámbitos** de v1 §1.4 suficientemente representado (rol, novela, historia y documentación de mundos reales o ficticios). Un promedio global no aprueba un ámbito fallido.
- Una categoría sin gold suficiente es **N/A con motivo**, y se completa el corpus antes de congelarlo. Un criterio obligatorio no evaluable **impide aceptar**.
- **No se acepta una precisión elevada obtenida descartando casi todo o enviándolo a revisión humana** (DO-06, orden de ratificación). Por eso los mínimos de recobrado se exigen sobre el conocimiento **finalmente publicado** (§2).

## 2. Etapas que se miden por separado

Cada métrica se calcula en cada etapa. Así se ve dónde se pierde el conocimiento.

| Etapa | Qué contiene | Fuente de la medida | Uso |
|---|---|---|---|
| E1 · Extraído | Todo lo que propone el motor (`KnowledgeBatch`, cualquier estado) | Lote del motor | Diagnóstico: techo de recobrado |
| E2 · Resuelto y validado | Objetos `sustentado` del lote, con identidad resuelta y evidencia comprobada | Lote del motor | Diagnóstico: coste de la validación |
| E3 · Aceptado automáticamente | Subconjunto de E2 con `auto_accepted = true` | Lote del motor y recibo del escritor | **Precisión ≥ 98 %** y cobertura |
| E4 · Persistido en Neo4j | Lo que el escritor canónico confirma (`PublicationReceipt`): solo lo que cumple `es_publicable` (sustentado y aceptado automáticamente o confirmado por una persona) | Consulta al grafo canónico | **Umbrales del §1** (H2) |
| E5 · Disponible en la web | Lo que muestran las vistas de la web (`EntityCard`, `GraphView`…) | Vistas de la web | **Umbrales del §1** (H2) y 0 divergencias con E4 |

- **H1** mide E1, E2 y E3, y calcula E4 como «lo que se publicaría»: los objetos que cumplen `es_publicable` en lotes sin violaciones de `validar_lote`, sin escribir en el Neo4j de producción. Como en H1 no hay revisión humana, E4 de H1 coincide con E3.
- **H2** mide las cinco etapas sobre la instalación real.
- **Cobertura final del conocimiento aceptado automáticamente** = hechos gold encontrados en E3 / hechos gold. Se informa siempre, por categoría y ámbito, junto con la fracción de E4 que procede de la aceptación automática.
- Lo que queda **en revisión humana pendiente cuenta como no publicado** (FN si está en el gold). En la medición no se simula una revisión humana.

## 3. Condiciones absolutas

| ID | Condición | Mínimo |
|---|---|---|
| CA-01 | Etiquetas, tipos y relaciones visibles en castellano | 100 % (nombres propios y citas originales exceptuados) |
| CA-02 | Hechos publicados con fuente y evidencia anclada; se mide además que la evidencia sustente el hecho completo | 100 % |
| CA-03 | Afirmaciones inventadas aceptadas | 0 |
| CA-04 | Fugas entre bóvedas | 0 |
| CA-05 | Duplicados, también tras reprocesar | 0 |
| CA-06 | Documentos incompletos marcados como completos; fragmentos sin contabilizar | 0 y 0; en H2, todos los materiales válidos completos y verificables |
| CA-07 | Tiempo por trabajo | ≤ 2 h por trabajo; lo demás queda como continuación contabilizada. En H2, tiempo total estimado en H1 y medido |
| CA-08 | H2: cada bóveda con gold no vacía tiene conocimiento válido visible en la web; 0 divergencias entre Neo4j y la web; acceso externo autenticado real | Obligatorio |
| CA-09 | Rendimiento comparable no peor que la línea base (`evaluation/BASELINE.md`) salvo excepción aprobada | Obligatorio en H1 y H2 |

## 4. Precisiones de aplicación (concreción del organizador; no cambian umbrales)

1. **Tamaño mínimo de muestra** para que una tasa cuente: 30 hechos gold por categoría y ámbito en H2 y 15 en H1. Por debajo se listan todos los hechos y errores, y la categoría es N/A con motivo, lo que obliga a completar el corpus (§1).
2. **Exigencias anteriores.** La V3 ya exigía a la aceptación automática una precisión ≥ 0,98 y falsas aceptaciones ≤ 0,02 (`legacy/v3/docs/coordination/sequential-program/block-8-review-policy-report.md`). Ahora la exigencia está en la tabla del §1.
3. **Referencias históricas.** El F1 de 84,6 % (entidades) y 16,3 % (relaciones) procede de otras pruebas; la última validación real dio 63,2 % y 7,3 %. Son contexto y no umbrales: ninguna es comparable salvo con el mismo corpus, modelo y método (v1 §2.1).

## 5. Veredicto

Cada criterio se informa como **conforme**, **no conforme** o **no evaluable**. Conclusión única: **APROBADO** o **NO APROBADO**. Un hito con cualquier criterio obligatorio no conforme o no evaluable es NO APROBADO, aunque el CI esté verde.
