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
| `s9k_evaluacion/reanclaje.py`, `calibracion_reanclaje.py` | Reanclaje del gold OCR al texto OCR del producto y su calibración (`OCR_GOLD.md`). |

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

**Calibración de diciembre** (6 bóvedas, 1348 hechos): 739 verificados, 181 corregibles (128 tipos en inglés, 40 páginas, 14 offsets y 3 espaciados) y 428 que requieren juicio. Estos últimos son sobre todo defectos de formato de aquel gold: 275 hechos sin cita (atributos y negativos de diciembre), 77 citas no localizables (en su mayoría las del escaneado, anotadas en diciembre sin transcripción de referencia) y 54 negativos sin estructura. H1 no se califica sobre la calibración (PLAN §3.2), así que su adjudicación **no está en el camino crítico de H1**.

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

El resultado de lo anterior es `reservado-3-candidato` (compromiso depositado). No es el gold final: lo será `reservado-3`, tras aplicar las decisiones humanas.

### 4.1 Gold OCR (escaneado, imágenes con texto y diagrama; DO-14)

El gold OCR (`OCR_GOLD.md`) siguió el mismo método:

- **Segunda anotación:** independiente y a ciegas, por un modelo (Claude, Equipo B) que solo vio las transcripciones de referencia, la guía y el esquema. Se hizo sobre **todo** el fragmento, porque el material OCR es pequeño.
- **Acuerdo:** medido con el comparador (etapa E1).
- **Clasificación de las discrepancias:** con `adjudicacion.py`.

Acuerdo (TP / FP / FN; FP = solo en la 2.ª, FN = solo en la 1.ª):

| Ámbito/modalidad | Entidades | Pares de identidad | Relaciones | Atributos | Eventos | Cronología |
|---|---|---|---|---|---|---|
| historia/pdf_escaneado | 42 / 7 / 0 | 75 / 1 / 6 | 31 / 28 / 10 | 15 / 1 / 1 | 22 / 6 / 1 | 12 / 11 / 4 |
| historia/imagen | 20 / 10 / 7 | — | — | — | — | — |
| mundo/diagrama | 10 / 68 / 57 | 84 / 6 / 1 | 5 / 97 / 58 | 0 / 7 / 13 | — | — |
| mundo/imagen | 11 / 3 / 3 | 1 / 0 / 0 | 0 / 11 / 9 | 1 / 4 / 1 | 1 / 3 / 0 | 0 / 3 / 0 |

Lectura honesta:

- **Escaneado:** concuerda como el texto.
- **Diagrama:** el acuerdo en entidades y relaciones es **bajo**. Los dos anotadores segmentan de otra forma los conceptos de un texto divulgativo («agua dulce» como entidad propia o como mención de «agua»; procesos como entidades o como relaciones). Casi no hay contradicciones (13): son diferencias de granularidad. Según la regla común, lo que solo vio el anotador 2 entra como `menor` y lo que solo vio el 1 sigue obligatorio. Por tanto, el recobrado del motor en el diagrama depende de la segmentación del anotador 1. Queda declarado como límite de ese gold y se mira en la muestra humana.

Clases de discrepancia:

| Clase | Casos |
|---|---:|
| Contradicción | 19 |
| Solo del anotador 2 (pasa a `menor`) | 250 |
| Solo del anotador 1 (sigue obligatorio) | 164 |
| Equivalencia añadida por evidencia | 6 |
| Coincidencias de relación | 34 |

Resultado: `reservado-ocr-candidato`, fuera del repositorio. Los obligatorios no cambian respecto a la anotación 1, y por eso el §5 vale tal cual.

### 4.2 Paquete de revisión humana (versión 2, 20-12-2026)

El paquete está fuera del repositorio, en el almacén de B. La versión 1 (69 casos, ≈ 63 min) se conserva. La versión 2 tiene **79 casos y la declaración de exhaustividad en bloque, ≈ 91 minutos**:

- **Se retira la antigua sección H** (18 atributos de historia, ≈ 9 min). El mínimo de historia/atributos lo cubre ya el gold OCR obligatorio (§5), así que confirmar esos atributos deja de ser imprescindible.
- **Se añaden 2 lecturas dudosas de la transcripción OCR** que deciden un hecho (≈ 3 min): un año con un dígito dañado y una letra cursiva ambigua en un rótulo. Las otras 5 dudas de transcripción se resuelven por regla o no afectan a ningún hecho, y no se preguntan.
- **Se añaden 26 casos del gold OCR** (≈ 33,5 min): las 19 contradicciones y una muestra de 1 por ámbito y clase. Es más pequeña que la del texto (2 por estrato) porque las reglas de resolución son las mismas que ya se muestrean allí.
- **La declaración de exhaustividad gana las 4 filas de los fragmentos OCR** (+1 min).

Lo que queda para la persona es el mínimo de PLAN §4.2: las contradicciones, una muestra de lo resuelto automáticamente y las lecturas que solo se deciden mirando la imagen. Ninguna anotación automática se presenta como revisión humana.

## 5. Cobertura frente al mínimo de H1 (15 por ámbito y categoría)

Hechos obligatorios en fragmentos exhaustivos (los `menor` no cuentan). Texto: `reservado-3-candidato`. OCR: el gold OCR de `OCR_GOLD.md` §5, es decir, escaneado, imágenes con texto y diagrama, con la adjudicación del §4.1.

| Ámbito | Entidades | Relaciones | Pares de identidad | Atributos | Eventos | Cronología |
|---|---:|---:|---:|---:|---:|---:|
| rol | 41 | 74 | 973 | 41 | 27 | 19 |
| novela | 48 | 55 | 942 | 28 | 45 | 42 |
| historia (texto + OCR) | 26 + 63 = 89 | 27 + 39 = 66 | 210 + 81 = 291 | 12 + 16 = **28** | 26 + 23 = 49 | 22 + 16 = 38 |
| mundo (texto + OCR) | 61 + 81 = 142 | 70 + 72 = 142 | 942 + 86 = 1028 | 43 + 15 = 58 | 22 + 1 = 23 | 16 |

- **El hueco de H1 en historia/atributos (12 < 15) queda cerrado con el gold OCR obligatorio**: los atributos del escaneado de historia suman 28. Ya no hace falta pedir a la persona que confirme atributos que solo halló el anotador 2, y la antigua sección H del paquete (18 casos) desaparece. Esos atributos siguen como `menor`, con la misma regla que el resto de lo que solo vio el anotador 2.
- **Modalidades.** El PDF escaneado, las dos imágenes con texto y el diagrama **tienen gold y entran en H1** (DO-14). Su texto se obtiene con el OCR del producto y el gold se reancla sobre él (`OCR_GOLD.md` §3). Por modalidad, los mapas dan sobre todo entidades (rótulos); las relaciones, eventos y cronología OCR vienen del escaneado y del diagrama. **No hay ninguna modalidad «no aplicable».** Solo se aplaza la interpretación visual que necesita un modelo de visión (`OCR_GOLD.md` §1).
- **H2 (30 por categoría): faltan**
  - cronología de rol (19) y atributos de novela (28);
  - atributos de historia (28);
  - eventos y cronología de mundo (23, 16).

  Para H2 hace falta material o fragmentos nuevos.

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

1. **La persona revisa el paquete** (versión 2, §4.2): 79 casos y la declaración de exhaustividad en bloque, unos 91 minutos.
2. **B aplica sus decisiones y congela `reservado-3`**: aplica las decisiones; si en la muestra revisada aparecen errores en lo resuelto automáticamente, revisa la clase entera afectada. Después deposita el compromiso.
3. Fuera del gold quedan, y no dependen de este trabajo: la línea base de rendimiento V3 medida (CA-09), el contexto efectivo y los datos de VM105 de BASELINE.md, y la ejecución de H1.
4. Modalidades escaneado, imagen y diagrama: **entran en H1** con su gold (`reservado-ocr-candidato`, que pasa a congelado junto con `reservado-3`). En la campaña, el gold se reancla sobre el texto OCR del producto y el informe de reanclaje acompaña al resultado (`OCR_GOLD.md` §3).
