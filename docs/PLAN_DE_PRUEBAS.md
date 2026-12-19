# Plan de pruebas

**Única fuente normativa** de la metodología de prueba, del corpus y del gold (`CONTRATO.md` §1). Los umbrales están en [`CRITERIOS_DE_ACEPTACION.md`](CRITERIOS_DE_ACEPTACION.md). Base: v1 §8.

## 1. Principio

Las pruebas automáticas protegen **invariantes rápidas**; la calidad del producto se demuestra **solo** con H1 y H2, con IA real y material real. No se generan cientos de pruebas que reproducen hipótesis del implementador, ni respuestas grabadas que pasen por medición. Cada prueba existe porque protege una conducta vigente.

## 2. Niveles y dónde corre cada uno

Resumen de v1 §8.4; en caso de diferencia, prevalece v1.


| ID | Ejecuta | Qué prueba | Dónde | Grupo de CI |
|---|---|---|---|---|
| T01 | A y B | Versión y validación de esquema, ids y metadatos, errores de contrato, con un ejemplo neutral | CI | 2 y 3 |
| T02 | A | Anclaje literal, solape, respuesta truncada, estados y plazo; no promover evidencia inconexa | CI | 2 |
| T03 | A | Alias, homónimos, dirección, negación y fecha desconocida como invariantes; un mock no es una puntuación | CI | 2 |
| T04 | B | Escritura idempotente, extremos válidos, aislamiento por bóveda, transacciones y fallos (Neo4j efímero) | CI | 3 |
| T05 | B | Castellano, tipos desconocidos, evidencia, atributos y eventos visibles desde la API y el visor | CI de integración | 3 y 4 |
| T06 | B | Modelo local real, corpus breve congelado, salida contractual frente al gold | **H1** (B03) | — |
| T07 | B | Nextcloud → web → worker → IA → Neo4j → visor con el corpus final | **H2** (B09) | — |
| T08 | B | Reingesta, versión cambiada, cancelación o fallo y reanudación, aislamiento | **H2** | — |
| T09 | B | Acceso externo autenticado, inventario de modelos y versiones, sin fugas de datos | **H2** | — |

Un fallo comprobado de infraestructura durante H1 o H2 se retoma desde el checkpoint una vez corregido; la campaña no se reinicia entera de forma automática.

## 3. Corpus

- **Manifiesto inmutable** (B, en B01): `vault_id`, documento y hash, páginas o fragmentos, idioma, modalidad, ámbito, volumen y tiempo estimados, versión del gold y de los criterios.
- **Cuatro ámbitos** con casos difíciles repartidos: alias, homónimos, negación, dirección, atributos, cronología, discrepancia entre fuentes y reglas con condiciones (tabla de v1 §8.1).
- **Modalidades:** texto, PDF con texto, PDF escaneado e imagen o dibujo con hechos comprobables (H2 obligatoriamente; H1 si cabe).
- **Dos particiones:** calibración (visible para A) y **reservada** (solo B). H2 tiene una porción realmente no vista.
- Las páginas se fijan **antes** de ejecutar, nunca después de ver resultados. El mismo documento en PDF y en TXT no cuenta dos veces.
- Solo documentos disponibles legalmente. **Los documentos no se suben al repositorio**: en él van solo manifiestos y hashes (DT-08).
- Punto de partida recomendado: las siete bóvedas y 25 documentos de la validación del 17-18 de diciembre de 2026, si su gold resulta recuperable y coherente (v1 §7 P4.1).

## 4. Gold

- Exhaustivo dentro de fragmentos delimitados, con adjudicación de las predicciones nuevas reales dentro de ese alcance. Si se muestrea, se declara qué y su representatividad; no hay recobrado sobre páginas sin gold exhaustivo.
- Incluye verdaderos negativos: nombres repetidos distintos, afirmaciones falsas o hipotéticas, negaciones, frases sin relación y datos ausentes.
- Un gold generado por un modelo se verifica con revisión humana independiente; el extractor nunca es el juez final.
- Manifiesto, gold y comparador se congelan con versión y hash **en B01, antes de recibir ningún resultado de A** (v1 §6.2 B01). Correcciones posteriores: solo errores incuestionables, informados con resultados antiguos y nuevos y con aprobación.

## 5. Cómputo

Concreción de v1 §8.2; en caso de diferencia, prevalece v1.


- P = TP/(TP+FP); R = TP/(TP+FN); F1 = 2PR/(P+R). Se publican siempre TP, FP y FN.
- Predicción vacía con gold no vacío: R = F1 = 0 y P no definida. Esas bóvedas no se excluyen.
- **Entidad:** identidad canónica correcta, no solo la cadena; menciones y entidades por separado.
- **Identidad:** pares de menciones que deben agruparse, fusiones falsas y fragmentación; alias y homónimos por separado. Fusionarlo todo no cuenta como mejora.
- **Relación:** sujeto canónico, predicado, objeto o valor, dirección y polaridad o modalidad cuando cambian la verdad. Una relación invertida o un «relacionado con» genérico es incorrecta; un alias mal resuelto la hace incorrecta.
- **Atributos, eventos y cronología:** sujeto, valor y unidad, participantes, orden y fechas, y atribución, por separado.
- **Evidencia:** porcentaje de citas y offsets exactos y porcentaje realmente sustentado; inventadas y erróneas aceptadas listadas por ID.
- **Etapas:** calidad de los candidatos, de lo sustentado y de lo persistido, con pérdidas entre etapas. Lo no escrito no cuenta como conocimiento publicado.
- **Desglose:** por ámbito, bóveda, modalidad y clase de hecho; micro y macro con recuentos.
- **Rendimiento:** tiempo real y CPU, RAM, disco y swap por VM; carga en frío; espera; tokens de entrada y salida; llamadas y reintentos; embeddings; escritura; tokens/s; fragmentos por hora; tiempo por 1000 tokens. Se cuenta el total con continuaciones y fallos.

## 6. Reglas de ejecución

- H1: una sola campaña, de 2 h de inferencia como máximo, con Qwen 2.5 7B en ia-server (8 vCPU). La carga en frío se mide aparte y no se oculta. Si no cabe, se declara incompleto; el gold no se recorta después.
- H2: instalación oficial en VM105 e ingesta lanzada **desde la web** con «Procesar todo»; ni scripts que la sustituyan, ni inserciones manuales en Neo4j, ni mocks.
- Durante H1 y H2 no se toca la infraestructura salvo lo autorizado. Las credenciales no aparecen en las evidencias.
- Informe: v1 §8.5, con un veredicto APROBADO o NO APROBADO.
