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

## 4. Paquete humano v3

| | v1 | v2 | **v3** |
|---|---:|---:|---:|
| Casos | 69 | 79 | **12** |
| Minutos (incluida la declaración de exhaustividad) | ≈ 63 | ≈ 91 | **≈ 15** |

Contenido de la v3:

- **8 coincidencias**, 2 por ámbito, al azar con la semilla 20261220. Es la muestra aleatoria de coincidencias que exige `PLAN_DE_PRUEBAS.md` §4.2.2.
- **4 controles de la regla «solo anotador 1 se mantiene obligatorio»**, 1 por ámbito. §4.2.2 pide adjudicar las discrepancias; esta regla las sustituye y la muestra comprueba que no introduce errores.
- **La declaración de exhaustividad en bloque** (§4.1), ≈ 6 minutos.

Si la muestra encuentra un error en lo resuelto por regla, se revisa la clase entera afectada y se informa con resultados antiguos y nuevos (§4.2.3).

## 5. Congelación

- **`reservado-3`** (texto): **congelado** el 20-12-2026. Su compromiso está en `manifiestos/reservado-compromiso.sha256` §5. Puede usarse ya para validar el motor textual: la muestra humana mínima no lo bloquea.
- **`reservado-ocr-3`** (OCR): congelado con el mismo criterio (§6 del compromiso). Antes de comparar se reancla al texto OCR del producto.
