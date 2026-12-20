# Plan de pruebas

**Única fuente normativa** de la metodología de prueba y de evaluación, del corpus y del gold (`CONTRATO.md` §1). Los umbrales están en [`CRITERIOS_DE_ACEPTACION.md`](CRITERIOS_DE_ACEPTACION.md). Base: v1 §8.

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

- **Manifiesto inmutable** por partición: `vault_id`, documento y hash, páginas o fragmentos delimitados, idioma, modalidad, ámbito, volumen y tiempo estimados, versión del gold, del comparador y de los criterios.
- **Cuatro ámbitos** (v1 §1.4 y §8.1): rol, novela, historia y documentación de mundos reales o ficticios, con casos difíciles repartidos: alias, homónimos, negación, dirección, atributos, cronología, discrepancia entre fuentes y reglas con condiciones (tabla de v1 §8.1).
- **Modalidades:** texto, PDF con texto, PDF escaneado e imagen o dibujo con hechos comprobables (obligatorias en H2; en H1, si caben). Con el OCR disponible desde el inicio (DO-14), el PDF escaneado, el mixto y las imágenes con texto entran en H1; no se declaran «no aplicables» por falta de preparación del entorno. Solo la interpretación visual que requiera un modelo de visión queda aplazada.
- Las páginas se fijan **antes** de ejecutar, nunca después de ver resultados. El mismo documento en PDF y en TXT no cuenta dos veces.
- Solo documentos disponibles legalmente. **Los documentos no se suben al repositorio**: en él van solo manifiestos y hashes (DT-08).
- La corrección del corpus nunca se hace para favorecer al motor.

### 3.1 Material existente: auditoría de B01

Material de la validación del 17-18 de diciembre (7 bóvedas, 25 documentos), sellado en `evaluation/manifiestos/linea-base-2026-12-17.sha256`. Lo auditó el organizador el 19-12-2026, en solo lectura. Resultado:

- **Los siete gold los anotó un modelo y ninguna persona los ha revisado.** Los juicios de la evaluación también los emitió un modelo. Ningún gold declara ser exhaustivo.
- Faltan campos que el contrato exige medir: polaridad, página de la evidencia y negativos estructurados. Las «trampas» son frases libres.
- Hay predicados vagos («pertenece a», «opera en», «tiene conexión con»). Un gold tiene predicados en inglés y 23 relaciones genéricas heredadas de la ontología de la V3.
- **Ámbitos sin cubrir:** rol real (manuales, módulos, fichas o notas de partida; los textos de «mundo ficticio» son artículos enciclopédicos), documentación de mundo real no histórica e imagen suelta. El único escaneado tiene 2 páginas.
- Todo el material ya pasó por una ejecución del motor anterior y por un evaluador IA, cuyos emparejamientos y juicios están guardados con él. **Ningún documento de diciembre es «no visto» en sentido estricto.**

| Bóveda | Ámbito | Veredicto |
|---|---|---|
| corona-de-aragon | Historia, mundo real; incluye el único escaneado | Reutilizable con revisión humana, también de la transcripción del escaneado |
| don-quijote | Novela (es) | Reutilizable con revisión humana |
| los-tres-mosqueteros | Novela (fr); menciones exhaustivas y negativos tipados | Reutilizable con revisión humana, traduciendo predicados y rehaciendo las 23 relaciones genéricas |
| mundo-de-tinieblas | Mundo ficticio (enciclopédico) | Reutilizable con revisión humana, depurando antes las relaciones vagas |
| cyberpunk-2020 | Mundo ficticio (enciclopédico) | Reutilizable con revisión humana, con poco peso |
| cyberpunk-2077 | Mundo ficticio (enciclopédico) | No reutilizable sin reanotar |
| el-principito | Novela (fr); obra protegida | Fuera del reservado por riesgo legal; como mucho, calibración interna |

### 3.2 Particiones

Todo el material de diciembre ya está expuesto: lo procesó el motor anterior, lo juzgó un evaluador IA y sus nombres de documento figuran en el repositorio público (manifiesto de la línea base). Por eso **no puede ser el reservado**.

- **Calibración (visible para A):** el material de diciembre que tras la revisión humana resulte válido, con prioridad para `los-tres-mosqueteros` (menciones exhaustivas y negativos tipados), `don-quijote`, `corona-de-aragon` (único escaneado) y `mundo-de-tinieblas`. `cyberpunk-2077` solo tras reanotarla; `el-principito`, solo como calibración interna, fuera de cualquier entrega, por ser obra protegida.
- **Diciembre de control (solo B):** B puede reservarse parte del material de diciembre para detectar sobreajuste a la calibración. Se informa aparte y **nunca cuenta como material no visto**.
- **Reservada (solo B):** **material nuevo** que no ha visto ningún motor ni evaluador, que cubra los cuatro ámbitos y las modalidades que faltan (DP-14): rol real, documentación de mundo real no histórica, un escaneado de más páginas e imagen o dibujo. H1 y H2 se califican sobre ella.
- El manifiesto de calibración puede versionarse en `evaluation/`. Del reservado, en el repositorio solo figura su **compromiso**: el SHA-256 del manifiesto y del gold. Ni los nombres ni los documentos ni el gold se publican, así que A no sabe qué documentos son y nadie puede cambiarlos sin que se note.
- **Ningún gold se versiona** en el repositorio, tampoco el de calibración: contiene citas de obras de terceros (DT-08). En el repositorio van su formato y sus hashes.
- Los emparejamientos y juicios de diciembre (`evaluacion/` de aquella carpeta) quedan fuera del alcance del Equipo A.

### 3.3 Calendario de congelación

v1 §6.2 B01 exige fijar manifiesto y comparador **antes de recibir resultados de A**. Con la orden de B01 §17, B prepara el corpus en paralelo con B02:

1. **B01 (este bloque):** auditoría, partición, formato del gold, método de anotación y especificación del comparador.
2. **Antes de que A entregue resultados de B02:** B congela la calibración (manifiesto, gold y comparador, con versión y hash) y deposita el compromiso de lo que ya tenga del reservado.
3. **Antes de H1:** reservado completo y revisado. Si falta, H1 no se ejecuta con ese ámbito y lo declara N/A con motivo (`CRITERIOS_DE_ACEPTACION.md` §1).

## 4. Gold

### 4.1 Contenido

- **Exhaustivo dentro de fragmentos delimitados.** Cada fragmento declara `exhaustivo: true` o, si se muestrea, qué se muestreó y por qué es representativo. No se calcula recobrado sobre fragmentos sin gold exhaustivo.
- Por fragmento: entidades con tipo en castellano, alias y menciones con posiciones; identidades, separando homónimos; relaciones dirigidas con sujeto, predicado en castellano y sus equivalentes aceptados, objeto o valor, polaridad, modalidad, atribución, tiempo y evidencia (cita y página); atributos con valor y unidad; eventos con participantes, lugar y tiempo; cronología.
- **Negativos estructurados** (verdaderos negativos): homónimos distintos, afirmaciones falsas, hipotéticas o atribuidas a un personaje, negaciones, frases sin relación y datos ausentes. Cada uno indica qué salida sería un error.
- Cada elemento marca su peso (`obligatorio` o `menor`). Un `menor` no cuenta como FN, pero sí como TP si aparece.
- Procedencia: quién anotó (`humano` o `modelo`, con su identificador), quién revisó, cuándo y con qué decisión.

### 4.2 Método de anotación

1. Una guía de anotación única, genérica y en castellano. Sin ontología cerrada: el tipo y el predicado se escriben en castellano y se fijan equivalentes razonables.
2. **Ningún gold anotado por un modelo se usa sin revisión humana independiente.** Opción recomendada (DP-13): segunda anotación independiente con otro modelo o agente que no sea el del motor evaluado, adjudicación humana de todas las discrepancias y revisión humana de una muestra aleatoria de las coincidencias. Se informa el acuerdo entre anotadores.
3. Solo se corrigen errores demostrados y **antes** de congelar. Después, cualquier corrección se informa con resultados antiguos y nuevos y requiere aprobación.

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
- **Etapas del criterio:** E1 a E5 de `CRITERIOS_DE_ACEPTACION.md` §2.
- **Rendimiento:** tiempo real y CPU, RAM, disco y swap por VM; carga en frío; espera; tokens de entrada y salida; llamadas y reintentos; embeddings; escritura; tokens/s; fragmentos por hora; tiempo por 1000 tokens. Se cuenta el total con continuaciones y fallos.

### 5.1 Equivalencia semántica

- **Entidades:** coincide si una predicción y el gold denotan la misma entidad, por nombre o alias documentado tras normalizar (NFKC, mayúsculas y acentos) y con tipo compatible. Un homónimo con la misma cadena y distinta identidad es FP más FN.
- **Predicados:** coincide si el predicado predicho está entre los equivalentes del gold, o si un juez lo declara equivalente en ese contexto. Un predicado genérico nunca es equivalente.
- **Dirección:** una relación invertida es FP más FN, salvo que el gold la marque como simétrica.
- **Valores y tiempo:** igualdad tras normalizar número y unidad, y respetando la precisión documentada. Una fecha inventada donde el gold dice «desconocida» es FP.
- **Juez:** los casos que no resuelve la regla los decide un juez que **no es el modelo del motor evaluado**. Sus veredictos se guardan, y una persona revisa una muestra aleatoria y todos los que deciden el veredicto de un criterio.

### 5.2 Comparador

B lo implementa en `evaluation/`. Es determinista salvo el juez, que queda registrado. Antes de congelarse, demuestra con casos sembrados que detecta los ocho errores de v1 §7 P1: hecho falso, hecho faltante, fusión incorrecta, relación invertida, falta de evidencia, etiqueta en inglés, fuga entre bóvedas y duplicado. Consume el `KnowledgeBatch` (E1-E3), el grafo canónico (E4) y las vistas de la web (E5).

## 6. Reglas de ejecución

- H1: una sola campaña, de 2 h de inferencia como máximo, con Qwen 2.5 7B en ia-server (8 vCPU). La carga en frío se mide aparte y no se oculta. Si no cabe, se declara incompleto; el gold no se recorta después.
- H2: solo sobre la instalación oficial en VM110 (DO-13; hasta el 19-12-2026, VM105) e ingesta lanzada **desde la web** con «Procesar todo»; ni scripts que la sustituyan, ni inserciones manuales en Neo4j, ni mocks.
- Ejecución de las pruebas y de la evaluación: en la máquina del proyecto (VM110), con las tareas pesadas de una en una por la memoria disponible; la generación se consume por la API de Ollama en ia-server.
- **Intervención humana mínima (DO-13):** la evaluación se automatiza y la revisión humana se concentra en los casos ambiguos y en las muestras y adjudicaciones que exige este plan (§3 y §5.1). Una evaluación automática nunca se presenta como humana.
- Durante H1 y H2 no se toca la infraestructura salvo lo autorizado. Las credenciales no aparecen en las evidencias.
- Informe: v1 §8.5, con un veredicto APROBADO o NO APROBADO.
