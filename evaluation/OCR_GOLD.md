# Gold de OCR: escaneado, imágenes con texto y diagrama (Equipo B)

Orden del propietario del 20-12-2026 (DO-14): el OCR es obligatorio desde H1. El PDF escaneado, las imágenes con texto y la parte textual de un diagrama **no son «no aplicables»**. Solo se aplaza la interpretación semántica de imágenes y dibujos que necesite un modelo de visión.

Este documento describe el gold de esas modalidades y la regla con la que se compara contra el texto OCR que produce el producto. El gold, las transcripciones, las imágenes y los informes de calibración están **fuera** del repositorio (DT-08). Aquí solo hay cifras agregadas, y los documentos se nombran por ámbito y modalidad.

## 1. Qué es OCR (obligatorio) y qué es interpretación visual (aplazada)

| Material | OCR, obligatorio en H1 | Aplazado (necesita un modelo de visión) |
|---|---|---|
| PDF escaneado | Todo el texto impreso: cuerpo, notas al pie, cabeceras | — |
| Mapa (imagen) | Cartelas (título, dedicatoria) y rótulos legibles a la resolución de la fuente | Posición relativa de los lugares, costa, ríos y símbolos. No se anotan como hechos |
| Diagrama | Cuerpo de texto, leyenda y rótulos | Qué conecta cada flecha, iconos y recuadros gráficos |

Las cartelas y rótulos que no se leen a la resolución de la fuente (un poema en letra minúscula, rótulos menores) quedan fuera del fragmento como **límite de la fuente**. No es un aplazamiento ni un N/A: quedan declarados en el bloque `ocr.bloques` de cada gold.

## 2. Formato (`documento.ocr`, esquema `gold-v1.schema.json`)

El gold se anota sobre una **transcripción de referencia** verificada contra la imagen, nunca sobre el texto del producto, que puede cambiar. El bloque `ocr` (versión `s9k-gold-ocr/1`) lleva:

- **`transcripcion`**: el texto, su método de obtención y los tramos por página.
- **`bloques`**: páginas, cartelas, leyendas y grupos de rótulos, con su clase y si entran en el fragmento.
- **`aplazado_visual`**: lo que necesita visión, con su motivo.
- **`casos_transcripcion`**: lecturas dudosas. Cada una lleva su lectura, las alternativas y cómo se resuelve:
  - `regla_objetiva`: se decide por una regla objetiva;
  - `sin_efecto_en_hechos`: la duda no afecta a ningún hecho;
  - `revision_humana`: se decide en la revisión humana.

`fragmento.tramos` admite un fragmento no contiguo (el reanclado) y `gold.py` lo respeta en el alcance.

### Cómo se obtuvo cada referencia

| Documento (ámbito/modalidad) | Método |
|---|---|
| historia / pdf_escaneado (3 páginas completas) | Borrador de Tesseract 5 (spa, 300 ppp), corregido **línea a línea contra la imagen de cada página**. Las discrepancias con la capa de texto que trae el PDF se revisaron una a una. |
| mundo / diagrama | Cuerpo y leyenda: transcripción contra la imagen a resolución completa, contrastada con Tesseract (psm 3): 2 discrepancias, ambas por rótulos mezclados en el cuerpo. Rótulos: transcritos contra la imagen. |
| mundo / imagen (mapa) | Cartelas y rótulos transcritos contra la imagen, ampliada por zonas. Tesseract no sirve de borrador: lee casi nada. |
| historia / imagen (mapa) | Rótulos de una zona rectangular declarada, transcritos contra la imagen ampliada. |

El transcriptor es un modelo (Equipo B) que verificó visualmente cada línea. **No es una revisión humana.** Las lecturas que no se pueden decidir sobre la imagen están en `casos_transcripcion` y las dos que afectan a hechos van a la persona (§5).

## 3. Reanclaje al texto OCR del producto (`s9k_evaluacion/reanclaje.py`)

Antes de comparar, `reanclar_gold(gold, {sha: (texto_producto, tramos_por_página)})` traslada cada posición del gold (citas, menciones y fragmento) al texto OCR del producto. Es determinista, no usa modelos y **falla cerrado**. La regla completa está en la cabecera del módulo. En resumen:

1. **Normalización:** NFKD; solo letras y dígitos, en minúsculas; cada carácter conserva su posición original. Los cortes de palabra, la puntuación y los diacríticos desaparecen.
2. **Búsqueda aproximada:** distancia de edición semiglobal (Myers bit-paralelo; una prueba la contrasta con la programación dinámica) dentro de la página que declara el gold. Similitud = 1 − distancia / longitud.
3. **Patrones cortos:** las menciones y citas de menos de 24 caracteres se buscan **con su contexto** (±30 caracteres, ceñido a su bloque, ampliable hasta 240 si hay ambigüedad). Después se ubica el propio tramo alrededor de esa aparición.
4. **Rótulos sueltos de un mapa:** sin contexto, porque el orden de lectura del OCR no es el del mapa. Ante varias apariciones, gana la única que ocupa su propia línea.
5. **Ambigüedad:** si otra aparición queda a menos de **0,10** de similitud de la mejor, no se ancla.
6. **Umbral por longitud del patrón normalizado:** ≥ 24 caracteres: **0,70**; 12-23: **0,80**; < 12: **0,90**.

**Lo no anclado no se descarta.** El hecho sigue siendo obligatorio: si el motor no lo da, es un fallo del producto. Su evidencia queda sin posición y se marca `reanclaje_ocr` en pendientes.

Limitación declarada del comparador: una mención no anclada queda con posición −1 y **no cuenta para los pares de identidad**. El recobrado de identidad se mide solo sobre las menciones que el OCR conserva. El de entidades, relaciones y demás no se ve afectado.

### 3.1 Calibración del umbral (medida, `s9k_evaluacion/calibracion_reanclaje.py`)

Método:

- **Positivos:** cada cita y mención del gold se reancla sobre variantes de OCR que no son las de la transcripción:
  - escaneado: Tesseract a 300, 200, 150 y 100 ppp, y la capa de texto que trae el PDF;
  - diagrama: psm 3 y 11, a resolución completa, a la mitad y a un cuarto;
  - mapas: psm 3 y 11, a resolución original y doble.
- **Verdad, obtenida por otro método:** alineamiento global con `difflib` de la página de referencia con la página OCR. Un anclaje es correcto si solapa la verdad con IoU ≥ 0,5.
- **Negativos:** mejor similitud de cada patrón (con su contexto, como lo busca la regla) en páginas OCR donde no está: otras 14 páginas del mismo libro y los otros documentos.

Resultados por documento y variante (1 = el texto de la transcripción; hechos anclables = citas + menciones):

| Documento | Variante de OCR | Anclables | Anclados | Correctos según la verdad | Sin verdad (difflib no alinea) | Discrepan de la verdad | Ambiguos | No localizados |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| historia/pdf_escaneado | Tesseract 300 ppp | 231 | 231 | 231 | 0 | 0 | 0 | 0 |
| | Tesseract 200 ppp | 231 | 231 | 231 | 0 | 0 | 0 | 0 |
| | Tesseract 150 ppp | 231 | 231 | 231 | 0 | 0 | 0 | 0 |
| | Tesseract 100 ppp | 231 | 231 | 231 | 0 | 0 | 0 | 0 |
| | capa de texto del PDF | 231 | 224 | 217 | 7 | 0 | 0 | 7 |
| mundo/diagrama | psm 3 | 293 | 290 | 271 | 19 | 0 | 0 | 3 |
| | psm 11 | 293 | 217 | 18 | 195 | 4 | 3 | 73 |
| | mitad, psm 3 | 293 | 211 | 12 | 195 | 4 | 3 | 79 |
| | cuarto, psm 3 | 293 | 219 | 20 | 199 | 0 | 3 | 71 |
| mundo/imagen (mapa) | psm 11 | 43 | 8 | 6 | 2 | 0 | 0 | 35 |
| | psm 3 | 43 | 0 | — | — | — | 0 | 43 |
| | doble, psm 11 | 43 | 4 | 0 | 4 | 0 | 0 | 39 |
| historia/imagen (mapa) | psm 11 | 60 | 8 | 6 | 0 | 2 | 0 | 52 |
| | psm 3 | 60 | 0 | — | — | — | 0 | 60 |
| | doble, psm 11 | 60 | 5 | 4 | 1 | 0 | 0 | 55 |

Similitud de los positivos correctos sin contexto, frente a la mejor similitud de los negativos:

| Longitud normalizada | Umbral | Positivos: n / mín / p05 / mediana | Negativos de otros documentos: n / máx | Negativos de otras páginas del mismo libro: máx |
|---|---:|---|---|---|
| < 12 | 0,90 | 12 / 1,00 / 1,00 / 1,00 | 53 / 0,857 | — |
| 12-23 | 0,80 | 4 / 0,80 / 0,80 / 0,87 | 18 / 0,733 | — |
| ≥ 24 | 0,70 | 498 / 0,714 / 0,881 / 1,00 | 329 / 0,600 | 0,80 |

Lectura:

- **FAR medido = 0 entre documentos:** ningún negativo de otro documento alcanza su umbral.
- **Dentro del mismo libro**, 7 patrones superan el umbral en otra página. Son frases casi repetidas del propio texto en otras páginas. Por eso la búsqueda se restringe a la página que declara el gold. Hay una prueba que lo fija y una mutación que lo rompe.
- **FRR medido en el escaneado = 0** con Tesseract a cualquier resolución entre 100 y 300 ppp. Con la capa de texto del PDF, 7 de 231 no se localizan: es un OCR de peor calidad (CER 4-15 %, §4).
- **Diagrama y mapas.** Los «no localizados» corresponden casi todos a rótulos que el OCR no lee o lee destrozados. Es un fallo del OCR, no de la regla, y así es como debe contar.
- **Discrepancias con la verdad:** 10 casos, todos con un texto anclado **idéntico** al patrón. Son 8 palabras repetidas del diagrama, en salidas de OCR que reordenan los bloques, y un rótulo de mapa cuya verdad por `difflib` cae sobre basura. Una verdad por alineamiento global no es fiable cuando el OCR reordena el texto, y por eso quedan 195-199 «sin verdad» en psm 11 y a resoluciones reducidas. No se declaran correctos: quedan como límite de la medición.
- **Margen de seguridad.** El mínimo de los positivos largos (0,714) queda cerca del umbral de 0,70. Bajar el umbral acercaría la regla a los negativos (0,60 máx. entre documentos); subirlo perdería positivos verdaderos. Se mantiene 0,70.
- **Ambigüedad:** la búsqueda devolvió 9 casos ambiguos (3 por variante del diagrama), que no se anclan. Es lo esperado con rótulos repetidos.

No medido: la calibración no incluye el texto OCR **del producto**, que aún no existe en una campaña. Cuando exista, `reanclar_gold` informa de cuántos hechos ancla, cuántos son ambiguos y cuántos no localiza, por documento. Ese informe acompaña al resultado de H1.

## 4. Diagnóstico de OCR (sin umbral)

`tasa_error_caracteres` (CER sobre texto normalizado) y `rotulos_encontrados` son **diagnósticos**: CRITERIOS no fija umbral de CER y aquí no se inventa ninguno. La calidad del OCR se juzga por los criterios de siempre (recobrado de entidades, relaciones…) sobre el gold reanclado. Medido sobre la referencia, a título informativo:

- **Escaneado, CER por página** (las cabeceras y los números de página del OCR cuentan como error):

  | Variante | CER |
  |---|---|
  | Tesseract 300 ppp | 1,3-2,0 % |
  | Tesseract 200 ppp | 1,4-2,2 % |
  | Tesseract 150 ppp | 1,8-2,7 % |
  | Tesseract 100 ppp | 2,5-4,5 % |
  | Capa de texto del PDF | 3,9-14,5 % |

- **Rótulos leídos:**

  | Documento | psm 3 | psm 11 | Otras variantes |
  |---|---|---|---|
  | Diagrama | 60/65 | 60/65 | mitad: 56/65 |
  | Mapa de mundo | — | 6/13 | doble: 5/13 |
  | Mapa de historia | — | 7/33 | doble: 5/33 |

  Los mapas antiguos son el caso difícil del OCR: la medida lo hará visible.

## 5. Recuento del gold OCR y casos para la persona

Hechos obligatorios dentro del fragmento, sobre la transcripción (los pares de identidad, por mención):

| Documento | Entidades | Relaciones | Pares de identidad | Atributos | Eventos | Cronología | Negativos |
|---|---:|---:|---:|---:|---:|---:|---:|
| historia/pdf_escaneado | 38 | 39 | 81 | 16 | 23 | 16 | 7 |
| historia/imagen (mapa) | 25 | 0 | 0 | 0 | 0 | 0 | 0 |
| mundo/diagrama | 67 | 63 | 85 | 13 | 0 | 0 | 3 |
| mundo/imagen (mapa) | 14 | 9 | 1 | 2 | 1 | 0 | 2 |

Casos de transcripción: 7 en total.

- **3 se resuelven por regla objetiva:**
  - una llamada de nota, por la secuencia de las notas;
  - dos rótulos partidos en varias líneas.
- **2 no afectan a ningún hecho.**
- **2 deciden un hecho.** Ya no van a la persona: los resuelve la regla R9, descrita al final de esta sección.
  - un año con un dígito dañado en la impresión: es el tiempo de un evento y de dos relaciones;
  - una letra cursiva ambigua en un rótulo: decide el nombre de una entidad.

El gold OCR lo anotó un modelo. Como exige PLAN §4.2, se hizo una segunda anotación independiente; el acuerdo está en `VERIFICACION_Y_ADJUDICACION.md` §4.1.

Las discrepancias se resolvieron con las reglas de `RESOLUCION_AUTOMATICA.md`. Los dos casos de transcripción que antes iban a la persona se resuelven por regla (R9):

- El nombre dudoso conserva las dos lecturas como alias.
- El año dudoso deja **no adjudicados** los hechos que dependen de él, porque las lecturas OCR a varias resoluciones no coinciden.

En el diagrama, por su bajo acuerdo, solo cuenta lo coincidente o confirmado por regla. El resultado es `reservado-ocr-3`.

## 6. Pruebas

`tests/test_reanclaje_ocr.py` (16 casos, sin modelos) cubre:

- Myers frente a la programación dinámica;
- la normalización;
- el anclaje con errores de OCR sembrados;
- la cita que el OCR ha perdido;
- la cita repetida, con contexto y sin él;
- la restricción a la página;
- los rótulos sueltos;
- la basura intercalada por el OCR;
- el umbral por longitud;
- el fragmento no contiguo;
- el gold OCR completo reanclado, que valida el esquema;
- el comparador sobre el gold reanclado: el lote correcto queda perfecto, y sin reanclar pierde identidades;
- una prueba con **Tesseract y poppler reales** sobre un PDF sintético. Se omite limpiamente si no están instalados.

Calibración con mutaciones del reanclaje y de `gold.py`: **10 de 10 en rojo**:

- sin umbral;
- sin ambigüedad;
- umbrales laxos;
- umbral único;
- sin contexto;
- rótulo aislado invertido;
- página ignorada;
- ambiguo, que toma la primera aparición;
- sin ventana al ubicar el tramo;
- tramos ignorados.

Dos mutaciones de la normalización (no unir cortes de palabra, no quitar diacríticos) resultaron **equivalentes**: el filtro de alfanuméricos ya las cubría. Se eliminó ese código redundante.
