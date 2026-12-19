# Verificación del gold, segunda anotación y revisión humana mínima (Equipo B, B02.4)

Orden del propietario §22: automatizar todo lo verificable y llevar a la persona solo los casos realmente ambiguos más la muestra que exige `docs/PLAN_DE_PRUEBAS.md` §4.2. Nada de lo descrito aquí es revisión humana. El gold, los documentos, la segunda anotación y el paquete de revisión están **fuera** del repositorio (DT-08). Del reservado, aquí solo hay cifras agregadas por ámbito y hashes.

## 1. Herramientas (sin modelos ni servicios)

| Módulo | Qué hace |
|---|---|
| `s9k_evaluacion/documentos.py` | Texto de referencia de un documento: el del lector de fuentes del producto (`integration/s9k_integracion/documentos.py`), es decir, el texto que recibe el motor. No reimplementa el lector. |
| `s9k_evaluacion/verificacion.py` | Comprueba cada hecho del gold contra ese texto y lo clasifica (§2). `python -m s9k_evaluacion.verificacion --gold … --documentos … --salida informe.json [--corregido carpeta --version v]` |
| `s9k_evaluacion/muestra.py` | Elige la muestra de la segunda anotación (§3). |
| `s9k_evaluacion/acuerdo.py` | Mide el acuerdo entre dos anotaciones **con el comparador**: la segunda se convierte en un `KnowledgeBatch` válido y se compara como un lote del motor. |
| `s9k_evaluacion/adjudicacion.py` | Clasifica las discrepancias, aplica solo lo resoluble por regla y elige la muestra humana (§4). |
| `s9k_evaluacion/rendimiento.py` | CA-07 y CA-09 a partir de `BatchMetrics` (§6). |

## 2. Verificación automática de cada hecho

Cada entidad (y todas sus menciones), relación, atributo, evento, par de cronología y negativo se clasifica así:

- **verificado**: la cita y las menciones están literalmente en sus posiciones, dentro del fragmento, y sus referencias existen.
- **corregible**: el defecto es objetivo y tiene una única corrección, que se aplica y se registra con el valor antiguo y el nuevo. Casos: offset desplazado (misma cita en otra posición, única o la más cercana a la posición declarada corregida con el desplazamiento local de las citas largas inequívocas), página, cita con otros espacios o cortes de palabra que la extracción une, fragmento anotado en coordenadas de otra extracción y tipo en inglés de una lista cerrada.
- **requiere juicio**: no hay corrección objetiva. Casos: cita no localizable, cita con varias apariciones equidistantes, cita fuera del fragmento, referencia inexistente, predicado genérico, hecho sin cita o fecha normalizada sin tiempo en el texto.

Además emite **avisos** heurísticos que nunca corrigen nada: polaridad que no casa con una negación explícita de la cita, y valor o tiempo que no aparecen en la cita.

**Resultado sobre el gold del reservado** (`reservado-1`, 1196 hechos de los cuatro ámbitos):

| Clase | Hechos |
|---|---:|
| Verificado | 1107 |
| Corregible (corregido, 151 correcciones registradas) | 89 |
| Requiere juicio | 0 |
| Con avisos heurísticos | 52 (6 de polaridad) |

Todos los corregibles proceden de **un documento PDF anotado sobre otra extracción** (otra versión de pypdf y otra unión de páginas que las del lector del producto). Sin la corrección, ninguna cita de ese documento casaría con las posiciones del motor. El resultado es `reservado-2` (compromiso en `manifiestos/reservado-compromiso.sha256`).

**Calibración de diciembre** (6 bóvedas, 1348 hechos): 739 verificados, 181 corregibles (128 tipos en inglés, 40 páginas, 14 offsets y 3 espaciados) y 428 que requieren juicio. Estos últimos son sobre todo defectos de formato de aquel gold: 275 hechos sin cita (atributos y negativos de diciembre), 77 citas no localizables (en su mayoría el escaneado, sin OCR) y 54 negativos sin estructura. H1 no se califica sobre la calibración (PLAN §3.2), así que su adjudicación **no está en el camino crítico de H1**.

## 3. Segunda anotación independiente del reservado

- **Muestra** (`muestra.py`, semilla 20261219, fijada antes de anotar y mirando solo posiciones, nunca contenido): por ámbito, los fragmentos se ordenan al azar y se toman prefijos cortados en límite de párrafo hasta que la primera anotación tenga dentro 15 elementos obligatorios de cada categoría. Es el mínimo de CRITERIOS §4.1 para que una tasa cuente en H1, y el acuerdo es una tasa por ámbito y categoría. Si un ámbito no llega en una categoría, entra todo su material. Resultado: 7 ventanas de los cuatro ámbitos. Dos fragmentos entran enteros y el resto como prefijo.
- **Anotador 2**: un modelo (Claude, Equipo B) por ventana. Trabajó a ciegas, sin acceso a la primera anotación, con la misma guía única y el mismo formato `s9k-gold/1`. Ninguno de los dos anotadores es el modelo del motor. **Limitación declarada:** los dos anotadores son modelos del mismo proveedor, así que su acuerdo puede sobrestimar la fiabilidad. Por eso la persona revisa también una muestra de las coincidencias.

Acuerdo en la muestra, en etapa E1 del comparador. La primera anotación hace de gold y la segunda de predicción. Se muestran TP / FP / FN, donde FP = solo en la 2.ª y FN = solo en la 1.ª.

| Ámbito | Entidades | Pares de identidad | Relaciones | Atributos | Eventos | Cronología |
|---|---|---|---|---|---|---|
| rol | 47 / 25 / 2 | 654 / 57 / 34 | 35 / 77 / 36 | 10 / 71 / 26 | 26 / 5 / 3 | 15 / 6 / 4 |
| novela | 42 / 16 / 0 | 611 / 2 / 7 | 25 / 20 / 10 | 10 / 24 / 9 | 30 / 13 / 2 | 19 / 17 / 9 |
| historia | 39 / 4 / 1 | 139 / 0 / 56 | 15 / 33 / 13 | 14 / 19 / 6 | 18 / 10 / 6 | 9 / 12 / 14 |
| mundo | 86 / 24 / 10 | 678 / 3 / 43 | 53 / 74 / 20 | 13 / 42 / 26 | 22 / 0 / 0 | 14 / 0 / 8 |

Lectura honesta: las entidades y la identidad concuerdan mucho. Las relaciones y los atributos discrepan sobre todo por **redacción** (predicado o valor dichos de otra forma) y por **exhaustividad** (cada anotador ve hechos que el otro omite), no por contradicción.

## 4. Resolución automática y lo que queda para la persona

| Clase | Casos | Tratamiento |
|---|---:|---|
| Contradicción (polaridad, modalidad, dirección, valor del mismo atributo con ambos literales, orden invertido, identidad de menciones, tipo incompatible agrupado por par de tipos) | 16 | **Todas a la persona** |
| Valor no literal del anotador 2 (traducción o paráfrasis; la guía exige el literal) | 6 | Se mantiene el literal (regla objetiva); muestra a la persona |
| Misma relación sobre la misma cita con otra redacción | 64 | La redacción se añade a los equivalentes; muestra a la persona |
| Hecho solo del anotador 2, sin contradicción | 419 | Entra como `menor`: es acierto si el motor lo da y no es fallo si no lo da. No castiga la precisión del motor por una omisión del gold ni rebaja ni infla el recobrado exigido. Muestra a la persona |
| Hecho solo del anotador 1, sin contradicción | 205 | Se mantiene como obligatorio; muestra a la persona |
| Coincidencias | 222 | Muestra aleatoria a la persona |

El paquete de revisión humana (fuera del repositorio, en el almacén de B) tiene **69 casos**, cada uno con su cita, su contexto y una pregunta cerrada, y la declaración de exhaustividad por fragmento para confirmar en bloque. Se estima en **≈ 63 minutos**. Contiene: las 16 contradicciones; 1 aviso de polaridad fuera de la muestra; 2 casos por ámbito de cada clase resuelta y de las coincidencias (34); y 18 atributos de historia que solo halló el anotador 2, que cierran el hueco de cobertura del §5.

El resultado es `reservado-3-candidato` (compromiso depositado). No es el gold final: lo será `reservado-3`, tras aplicar las decisiones humanas.

## 5. Cobertura frente al mínimo de H1 (15 por ámbito y categoría)

Hechos obligatorios en fragmentos exhaustivos (`reservado-3-candidato`; los `menor` no cuentan):

| Ámbito | Entidades | Relaciones | Pares de identidad | Atributos | Eventos | Cronología |
|---|---:|---:|---:|---:|---:|---:|
| rol | 41 | 74 | 973 | 41 | 27 | 19 |
| novela | 48 | 55 | 942 | 28 | 45 | 42 |
| historia | 26 | 27 | 210 | **12** | 26 | 22 |
| mundo | 61 | 70 | 942 | 43 | 22 | 16 |

- **Hueco de H1: historia/atributos, 12 < 15.** Se cierra sin material nuevo: el anotador 2 halló 18 atributos más en el mismo fragmento, que hoy son `menor`. Bastan 3 confirmados por la persona (sección H del paquete). Alternativa, si se rechazan: ampliar el fragmento de historia al capítulo siguiente del mismo documento, ya en el reservado, con las dos anotaciones.
- **Modalidades sin gold** (obligatorias en H2; en H1 «si caben»): PDF escaneado, dos imágenes y un diagrama del reservado. Exigen OCR o transcripción visual, que hoy no están instalados ni autorizados, y su gold.
- **H2 (30 por categoría)**: faltan, además, cronología de rol (19), novela/atributos (28), historia en entidades, relaciones, atributos, eventos y cronología, y mundo en eventos y cronología (22, 16). Para H2 hace falta material o fragmentos nuevos.

## 6. Rendimiento (CA-07, CA-09): preparado, sin inferencia

`rendimiento.py` agrega los `BatchMetrics` de los lotes por `job_id` (continuaciones incluidas) y calcula, por trabajo y en total:

- tiempo total;
- **carga en frío por separado** (`cold_load_seconds`, que el proveedor local toma de `load_duration`);
- espera, tokens de entrada y de salida, llamadas, reintentos y fallos;
- tokens/s = salida / inferencia;
- fragmentos por hora = fragmentos / (tiempo total − carga en frío);
- segundos por 1000 tokens de entrada.

Criterios:

- **CA-07** es conforme si el tiempo total de cada trabajo, con la carga en frío incluida, es ≤ 7200 s.
- **CA-09** compara esos totales con la línea base V3, medida con el mismo método sobre la calibración (BASELINE.md §4). Es «no peor» si fragmentos/h y tokens/s no bajan y s/1000 tokens no sube. Sin línea base medida, CA-09 es «no evaluable».
- No hay tolerancia: añadirla sería un umbral nuevo.

En la campaña de H1 falta registrar, por VM: CPU, RAM, disco y swap; lo hace el ejecutor de la campaña.

## 7. Qué falta exactamente para que H1 sea evaluable (gold y comparador)

1. **La persona revisa el paquete**: 69 casos y la declaración de exhaustividad en bloque, unos 63 minutos.
2. **B aplica sus decisiones y congela `reservado-3`**: aplica las decisiones; promueve a obligatorios los atributos de historia confirmados (al menos 3 para llegar a 15); si en la muestra revisada aparecen errores en lo resuelto automáticamente, revisa la clase entera afectada. Después deposita el compromiso.
3. Fuera del gold quedan, y no dependen de este trabajo: la línea base de rendimiento V3 medida (CA-09), el contexto efectivo y los datos de VM105 de BASELINE.md, y la ejecución de H1.
4. Modalidades escaneado, imagen y diagrama: N/A en H1 con motivo (sin OCR autorizado), obligatorias en H2.
