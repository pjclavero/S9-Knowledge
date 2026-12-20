# Resolución automática de discrepancias y revisión humana mínima (Equipo B)

Orden del propietario del 20-12-2026, §8. Todo lo verificable se resuelve por regla, y a la persona solo llegan los casos imprescindibles y la muestra mínima del protocolo. **Nada de lo que hace este módulo es revisión humana**, y cada decisión queda registrada con su regla. El registro y el paquete están fuera del repositorio (DT-08); aquí solo hay cifras agregadas.

Módulo: `s9k_evaluacion/resolucion.py` (versión 1.0.0). Pruebas: `tests/test_resolucion.py`.

## 1. Errores objetivos y discrepancias interpretativas

| Regla | Qué decide | Con qué | Clase |
|---|---|---|---|
| R1 | Dos valores que son el mismo número, con o sin unidad, en cifra o en letra | El propio valor | objetivo |
| R2 | De dos valores, prevalece el único que aparece literalmente en las citas | El texto original | objetivo |
| R4 | Entidades de la primera anotación con el mismo nombre y sin declarar homónimas: se fusionan | Coherencia | objetivo |
| R5 | Tipo de entidad distinto entre los dos anotadores: se aceptan los dos (`tipos_aceptados`) | Dos anotaciones independientes | objetivo (tolerancia) |
| R8a | Diagrama: la entidad de la primera anotación se confirma si la segunda anotó el mismo tramo | Posiciones | objetivo |
| R9 (nombre) | Una lectura dudosa de la transcripción que solo toca un nombre: las alternativas pasan a alias | Imagen original y lecturas OCR | objetivo (tolerancia) |
| R6 | Identidad, polaridad, modalidad, dirección, valor u orden disputados sin regla que decida | — | interpretativo: **no adjudicado** |
| R7 | Hecho de un solo anotador con aviso heurístico de polaridad | — | interpretativo: **no adjudicado** |
| R8 | Diagrama, bajo acuerdo: un hecho que solo vio la primera anotación y que ninguna regla confirma | — | interpretativo: **no adjudicado** |
| R9 (valor) | Una lectura dudosa que decide un valor o una fecha: los hechos que dependen de ella | Lecturas OCR que discrepan entre sí | interpretativo: **no adjudicado** |

**No adjudicado** significa `peso: "menor"` más `pendientes: ["no_adjudicado"]`. El hecho:

- queda **fuera del cómputo de recobrado**;
- no se acepta como verdadero;
- no se decide a favor de ningún anotador.

Si el motor lo da, no cuenta como falso positivo, igual que cualquier `menor`. Una persona puede adjudicarlo más adelante para recuperarlo. Es opcional y no bloquea nada.

Dos reglas, R5 y R9 (nombre), **toleran** las dos lecturas de dos fuentes independientes sin decidir cuál es la verdadera. No cambian ningún umbral ni la definición de acierto: se limitan a no castigar al motor por elegir una de dos lecturas que el texto no permite separar.

Las clases que ya resolvía `adjudicacion.aplicar` siguen igual:

- **Solo anotador 2:** pasa a `menor`.
- **Solo anotador 1:** sigue obligatorio, salvo en el diagrama (R8).
- **Equivalencia por evidencia:** se añade a los equivalentes.
- **Valor no literal del anotador 2:** se mantiene el literal.

## 2. Resultado (gold del reservado, 20-12-2026)

| Regla | Texto | OCR |
|---|---:|---:|
| R1 | 1 | 0 |
| R5 | 6 grupos de tipo | 13 grupos de tipo |
| R6 (no adjudicado) | 9 | 6 |
| R7 (no adjudicado) | 1 | 0 |
| R8a (confirmados) | — | 56 |
| R8 (no adjudicado) | — | 72 |
| R9 | — | 1 alias y 1 lectura no adjudicada |

R2 y R4 no se aplicaron a ningún caso de este corpus. Están probados con casos sintéticos.

Las 35 contradicciones del paquete v2 (16 de texto y 19 de OCR), el aviso de polaridad y las 2 lecturas de transcripción quedan así: **21 resueltas por regla objetiva** (R1 1, R5 19, R9 1) y **17 no adjudicadas** (R6 15, R7 1, R9 1).

Hechos no adjudicados:

- **Texto:** 10 entidades, 3 relaciones y 1 atributo.
- **OCR:** 9 entidades, 60 relaciones, 14 atributos y 1 evento.

Casi todo lo del OCR es del diagrama.

**Diagrama.** Su gold solo anota texto (cuerpo y leyenda). Lo que exigiría interpretación visual (qué conectan las flechas, los iconos y los recuadros) **no forma parte del gold obligatorio**: es una limitación registrada en `ocr.aplazado_visual` (`OCR_GOLD.md` §1), a la espera de un modelo de visión autorizado. Su bajo acuerdo entre anotadores **no se acepta como prueba**. Del diagrama solo cuenta lo que coincide entre los dos anotadores o confirma una regla objetiva (R8a).

## 3. Cobertura tras la resolución (mínimo de H1: 15)

Hechos obligatorios en fragmentos exhaustivos, texto y OCR:

| Ámbito | Entidades | Relaciones | Pares de identidad | Atributos | Eventos | Cronología |
|---|---:|---:|---:|---:|---:|---:|
| rol | 36 | 72 | 805 | 41 | 27 | 19 |
| novela | 46 | 55 | 936 | 27 | 45 | 42 |
| historia | 87 | 64 | 282 | 27 | 48 | 38 |
| mundo | 134 | 84 | 1021 | 45 | 23 | 16 |

Ninguna categoría queda bajo el mínimo, así que **no hay ningún caso imprescindible** por cobertura.

Con solo los documentos de texto, la única celda bajo el mínimo es **historia/atributos, con 12**. Si el motor textual se valida antes de incluir el OCR, esa celda se informa como «muestra insuficiente» y no se califica (CRITERIOS §4.1). El resto se califica normalmente. Esto no bloquea la validación.

## 4. Paquete humano v3: casos de control que se mantienen

Orden del propietario del 20-12-2026, §5: solo los casos de control que aporten una comprobación independiente imprescindible, presentados juntos y de forma sencilla, sin nuevas rondas de revisión masiva.

| | v1 | v2 | **v3** |
|---|---:|---:|---:|
| Casos | 69 | 79 | **12** |
| Minutos (incluida la declaración de exhaustividad) | ≈ 63 | ≈ 91 | **≈ 15** |

Se revisaron los 12 casos de la v3 frente al protocolo (`PLAN_DE_PRUEBAS.md` §4.2.2) y **se mantienen los 12**. Ninguno es redundante:

| Casos | Qué comprueban | Por qué son imprescindibles |
|---|---|---|
| 8 coincidencias, 2 por ámbito, al azar con la semilla 20261220 | Que lo que anotaron igual los dos anotadores es cierto | Es la «revisión humana de una muestra aleatoria de las coincidencias» que exige §4.2.2. Sin ella no hay comprobación humana de ningún hecho del gold |
| 4 controles «solo anotador 1», 1 por ámbito | Que los hechos que solo vio el anotador 1, y que siguen siendo **obligatorios**, son ciertos | §4.2.2 exige adjudicar las discrepancias; la regla «solo anotador 1 se mantiene obligatorio» las sustituye. Esta población (la de un solo anotador) no aparece en la muestra de coincidencias, así que quitar los controles dejaría sin ninguna comprobación independiente a hechos que cuentan como fallo si el motor no los da |

La presentación es **un solo documento** en el almacén de B: cada caso con su hecho, su cita y su contexto, y una pregunta de sí o no («¿La cita sustenta este hecho tal cual?»), más una única pregunta para la declaración de exhaustividad de los 11 fragmentos (§4.1), ≈ 6 minutos. En total, **12 preguntas de sí o no y 1 declaración, ≈ 15 minutos**. Los casos son los mismos que en la v3 anterior; solo cambia la forma.

Si la muestra encuentra un error en lo resuelto por regla, se revisa la clase entera afectada y se informa con resultados antiguos y nuevos (§4.2.3).

## 5. Congelación y uso provisional

> **`reservado-3` y `reservado-ocr-3` son «referencia provisional (no apto para declarar H1)»** hasta que se cumpla el protocolo de aceptación (`PLAN_DE_PRUEBAS.md` §4.2.2: respuestas al paquete del §4 registradas en `procedencia.revisiones` del gold, que produce un compromiso nuevo sin borrar este).

Orden del propietario del 20-12-2026, §5: el gold congelado automáticamente se usa como referencia provisional para desarrollar y comprobar el motor. No se considera validado ni sirve para declarar H1 superado.

- **`reservado-3`** (texto): congelado el 20-12-2026. Compromiso en `manifiestos/reservado-compromiso.sha256` §5.
- **`reservado-ocr-3`** (OCR): congelado con el mismo criterio (§6 del compromiso). Antes de comparar se reancla al texto OCR del producto.
- **El comparador lo hace visible en cada informe.** Cada gold lleva `referencia`: «validada» o «provisional (no apto para declarar H1)». El informe lleva `apto_para_declarar_h1`, que solo es verdadero si **todos** los golds usados tienen una revisión humana que los confirma o corrige y ninguna que deje una discrepancia pendiente o los rechace (`gold.revisado_por_humano`). Hoy es falso para los dos.

## 6. Hechos excluidos del cómputo y cobertura evaluada

Orden del propietario del 20-12-2026, §5: los excluidos se identifican, se justifican y se cuentan, y no se quita ningún hecho difícil para mejorar las métricas. Cifras generadas por programa a partir de los golds congelados y del registro de reglas (almacén de B). Cada hecho excluido queda en el gold con `peso: "menor"` y `pendientes: ["no_adjudicado"]` (en cronología, solo `peso`), y su regla en el registro.

### 6.1 No adjudicados por discrepancia (fuera del cómputo)

| Ámbito | Categoría | Motivo (regla) | Hechos |
|---|---|---|---:|
| rol | entidades | discrepancia entre anotadores sin regla objetiva (R6) | 5 |
| rol | relaciones | discrepancia entre anotadores (R6) | 2 |
| novela | entidades | discrepancia entre anotadores (R6) | 2 |
| novela | relaciones | aviso de polaridad sin segunda anotación (R7) | 1 |
| novela | atributos | discrepancia entre anotadores (R6) | 1 |
| historia | entidades | discrepancia entre anotadores (R6) | 2 |
| historia | relaciones | lectura dudosa de la transcripción OCR (R9) | 2 |
| historia | atributos | discrepancia entre anotadores (R6) | 1 |
| historia | eventos | lectura dudosa de la transcripción OCR (R9) | 1 |
| mundo | entidades | discrepancia entre anotadores (R6) | 9 |
| mundo | entidades | bajo acuerdo en el diagrama (R8) | 1 |
| mundo | relaciones | bajo acuerdo en el diagrama (R8) | 58 |
| mundo | atributos | bajo acuerdo en el diagrama (R8) | 13 |
| **Total** | | | **98** |

Por categoría: 19 entidades, 63 relaciones, 15 atributos, 1 evento y 0 de cronología. Por origen: 14 de texto y 84 de OCR (72 del diagrama).

Un hecho no adjudicado no penaliza: si el motor lo da, cuenta como acierto (`menor`); si no lo da, no es fallo.

### 6.2 Interpretación visual aplazada (no son hechos del gold)

Lo que exigiría interpretar la imagen (qué conectan las flechas, iconos, recuadros) **no se anotó como hecho**: está en `ocr.aplazado_visual` del gold, a la espera de un modelo de visión autorizado (`OCR_GOLD.md` §1). Son **8 elementos**: 2 en la imagen de historia, 3 en el diagrama de mundo y 3 en la imagen de mundo. No entran en ninguna tabla de hechos y **no son exclusiones por discrepancia**. El OCR de esos documentos sí se evalúa: su texto tiene gold obligatorio.

### 6.3 Comprobación de que nada se excluyó por difícil

Comprobado por programa sobre los dos golds congelados:

- **Los 98 no adjudicados tienen su regla** de discrepancia (R6, R7, R8 o R9) en el registro: ninguno sin regla.
- **Ningún hecho obligatorio de la anotación 1 se rebajó a `menor` sin regla**: 0 casos. La comparación se hace contra `reservado-2` y la anotación 1 del OCR, antes de resolver.
- Los demás `menor` no son exclusiones:
  - **402** los marcó `menor` el anotador 1 al anotar (entidades marginales y similares, guía de anotación), antes de toda evaluación y sin ver ningún resultado del motor;
  - **667** solo los vio el anotador 2 y entraron como `menor` (cuentan como acierto si el motor los da).

### 6.4 Cobertura evaluada frente a no evaluable

| Ámbito | Hechos obligatorios evaluados | No adjudicados | Cobertura evaluada | Pares de identidad evaluados |
|---|---:|---:|---:|---:|
| rol | 195 | 7 | 96,5 % | 805 |
| novela | 215 | 4 | 98,2 % | 936 |
| historia | 264 | 6 | 97,8 % | 282 |
| mundo | 302 | 81 | 78,9 % | 1021 |
| **Total** | **976** | **98** | **90,9 %** | **3044** |

Hechos evaluados: entidades, relaciones, atributos, eventos y cronología (desglose por categoría en §3). Cobertura evaluada = evaluados / (evaluados + no adjudicados). La baja cobertura de mundo es la del diagrama.
