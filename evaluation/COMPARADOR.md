# Comparador independiente del Equipo B (versión 1.2.0; contrato 1.2.0)

Implementa `docs/PLAN_DE_PRUEBAS.md` §5 y `docs/CRITERIOS_DE_ACEPTACION.md` §1-§3 sin cambiar ningún umbral. Código: `s9k_evaluacion/`. Dependencias: solo el contrato (`contracts/`) y las fijadas en `requirements.txt`. No llama a ningún modelo ni servicio.

## Uso

```
python -m pytest evaluation -q -p no:cacheprovider          # calibración (errores sembrados)
cd evaluation && PYTHONPATH=.:../contracts python -m s9k_evaluacion \
   --gold <gold>.json ... --lote <lote>.json ... [--chunks <chunks>.json] [--texto <documento> ...] \
   [--asignar <vault_lote>=<vault_gold>] [--minimo 15] --salida <informe>.json
```

El gold, los documentos y los informes con citas quedan **fuera** del repositorio (DT-08).

## Qué mide

- **Etapas** E1 (todo lo extraído), E2 (`sustentado` con toda su evidencia anclada), E3 (E2 con `auto_accepted`) y E4 (H1: `es_publicable` en lotes sin violaciones de `validar_lote`; sin escribir en Neo4j).
- **Categorías**: entidades, relaciones dirigidas, identidades (pares de menciones), atributos, eventos (con detalle de participantes, lugar y tiempo inventado), cronología y «aceptado automáticamente» (E3: precisión ≥ 98 % y cobertura final).
- **Agregación**: por bóveda, por ámbito y conjunto, con TP, FP, FN, P, R, F1 y `n_gold`. Por debajo de 15 hechos gold (H1; 30 en H2) la categoría es «no evaluable» con motivo.

## Reglas de coincidencia (deterministas)

| Caso | Regla |
|---|---|
| Salida vacía | P = None (nunca 100 %); con gold no vacío R = F1 = 0 |
| Entidad | Nombre, alias o texto de mención del gold tras normalizar (NFKC, sin acentos, minúsculas) **y** tipo compatible. Si hay menciones con posición, mandan: el nombre de un homónimo con las menciones de otro no coincide (FP + FN, marca `identidad_incorrecta`) |
| Fusión | Una entidad cuyas menciones caen en varias entidades del gold se marca `fusion_incorrecta`; los pares de menciones mal agrupados son FP de identidades |
| Duplicado | Segunda predicción de la misma entidad o del mismo hecho: FP (y CA-05) |
| Relación | Sujeto y objeto alineados, predicado entre los equivalentes del gold, polaridad y carácter de hecho (frente a atribuido o hipotético) iguales. Invertida: FP + FN salvo simetría o equivalente «(inversa)» |
| Atributo | Sujeto alineado, nombre igual o contenido, valor igual tras normalizar número y unidad. Las relaciones del gold con `valor` se evalúan como atributos |
| Evento | Evidencia que solapa la del gold y participantes en común (o descripción idéntica) |
| Cronología | Precisión contra la clausura transitiva del orden del gold; recobrado de los pares del gold en la clausura de lo predicho |
| Alcance | Solo fragmentos `exhaustivo: true` cuentan; lo que cae fuera es «fuera de alcance», sin TP ni FP |
| `menor` | No cuenta como FN; sí como TP |

## Versiones

| Comparador | Contrato | Semántica |
|---|---|---|
| 1.0.0 (B02.4) | 1.0.0-1.1.0 | Reglas de la tabla anterior. Dos predicciones alineadas con el mismo gold: la segunda es FP (`relacion_duplicada` / `atributo_duplicado`). |
| 1.1.0 | 1.2.0 (también lee 1.0.0-1.1.0) | Lo de 1.0.0 más los campos opcionales de 1.2.0 descritos abajo. **Un lote 1.1.0 sin campos nuevos frente a un gold sin campos nuevos da exactamente el informe de 1.0.0**, salvo `comparador.version` y el bloque nuevo `clave_logica` (prueba `test_c10`, con la referencia de `tests/datos/`). Única diferencia posible en un lote 1.1.0: si publica la misma proposición con dos códigos de predicado, el error se llama `defecto_canonizacion_motor` en vez de `relacion_duplicada`; las cifras (FP, CA-05) no cambian. |
| 1.2.0 | 1.2.0 | Decisión de método del 23-12, antes de cualquier resultado de er10: código de calificador con equivalencia y visibilidad puntuada aparte (sección «Código de calificador y visibilidad»). Sin calificadores ni visibilidad, el informe es el de 1.1.0 más los bloques `calificador_codigo` y `visibilidad` (`test_c10`). |

### Gold: campos opcionales 1.2.0 (`esquemas/gold-v1.schema.json`)

En relaciones y atributos, todos opcionales; si faltan, no se comprueban y la clave interna del gold es la de 1.0.0:

- `vigencia`: `TemporalValue` del contrato con `original_text` obligatorio (vigencia explícita en la fuente).
- `calificadores`: lista de `{code, entity_id}` (id de entidad **del gold**) o `{code, valor[, unidad]}`.
- `postura`: `afirma`, `cree`, `sospecha`, `rumorea` o `supone`.
- `atribucion`: sigue admitiendo el texto libre de v1 (no se interpreta) o un objeto `{tipo, hablante}` con `tipo` ∈ `narrador`, `personaje`, `fuente`, `documento`, `rumor` (un rumor no lleva hablante).

Un gold con atribución a `personaje`, `fuente` o `rumor`, o con postura distinta de `afirma`, no es un hecho establecido, sea cual sea su `modalidad`. Dos relaciones del gold que solo difieren en vigencia, calificadores, postura o tipo de atribución son dos hechos distintos.

### Emparejamiento 1.2.0

Se comprueba, por este orden, solo lo que el gold anota; el primer fallo da la marca:

| Campo | Regla | Marca |
|---|---|---|
| Postura | Postura efectiva del lote (`atribucion_canonica`: sin atribución o narrador/documento sin postura = `afirma`; personaje, fuente o rumor sin postura = ninguna) igual a la del gold | `postura_incorrecta` |
| Hecho | `_factual`: modalidad `hecho`, atribución que no sea `personaje`, `fuente` ni `rumor` y postura `afirma` o ausente | `modalidad_incorrecta` |
| Vigencia | Si el lote o el gold no la tienen, no se exige (gold v1 o subsunción). `periodos_comparables` = `disjuntos`: incorrecta sin consultar a nadie. Iguales en `tiempo_canonico` (o mismos extremos si `solapan`, o misma expresión original si no son disjuntas): correcta. Lo demás va al juez (`vigencia`); sin juez, incorrecta | `vigencia_incorrecta` |
| Calificadores | Multiconjunto ordenado de `calificador_canonico`; la entidad del calificador predicho se traduce a su pareja del gold. No depende del orden; `label_es` no cuenta | `calificador_incorrecto` |

En atributos se aplican postura, vigencia y calificadores (no la factualidad, como en 1.0.0). Una relación de un rumor o con postura distinta de `afirma` no es factual: **no viola un negativo factual** (`negativo_violado`).

### Correcciones declaradas del comparador 1.1.0 (antes de ver resultados de la parte B)

- **Atributos negados.** Una relación del gold con `valor` y `polaridad: negativa` («no es X») se evalúa como atributo NEGADO: coincide con una afirmación negativa del mismo nombre y valor; una afirmativa es FP + FN con la marca `polaridad_incorrecta`. Antes ninguna afirmación podía coincidir con ella (el comparador solo emparejaba atributos afirmativos), y el propio gold contaba como FP frente a sí mismo. Los atributos del gold y las relaciones con valor sin polaridad negativa siguen siendo afirmativos, con la misma clave interna. Prueba `test_c11`.
- **CA-04 con documentos compartidos.** Un documento puede pertenecer a varias bóvedas (la variante «por obra» repite los documentos de las bóvedas por documento). Solo hay fuga si el documento citado no es de la bóveda del lote; antes ganaba la última bóveda que lo declaraba. Prueba `test_ca04_documento_compartido_por_dos_bovedas_no_es_fuga`.

- **Validación humana del gold** (2026-12-23). `revisado_por_humano` exige que la confirmación o corrección venga de un revisor `humano`; antes valía un «corregido» de un modelo. Ni el gold de desarrollo ni el de diciembre cambian de estado. Prueba `test_revision_de_un_modelo_no_valida_el_gold`.

- **Informe de medición: fragmentos repetidos** (2026-12-23, corregido ANTES de ver ningún resultado). Una bóveda cuyos fragmentos repiten todos los de otra (la variante «por obra», p. ej. cal-obra-3 frente a cal-13 y cal-14) ya no suma en los totales: se informa en su propia sección (13). Una repetición parcial es un error que hay que separar a mano. Con el conjunto de 13 fragmentos de la parte B, el n por categoría (entidades / relaciones / pares de identidad / atributos / eventos / cronología) pasa de **95 / 77 / 396 / 18 / 7 / 2** a **81 / 60 / 288 / 17 / 6 / 2**. Prueba `test_boveda_que_repite_fragmentos_va_aparte_y_no_suma`.

La regresión del lote 1.1.0 congelado (`test_c10`) no cambia con ninguna de estas correcciones.

### Clave lógica: dos afirmaciones alineadas con el mismo gold

La clave y su material se calculan **siempre** con el contrato: `clave_logica_afirmacion(claim, lote.ambito.ambito_id)` (raíz de la bóveda si el lote no declara ámbito) y `material_clave_logica`; el comparador no los reimplementa. Cada afirmación que se alinea con un gold ya tomado se clasifica frente a las anteriores (gana la más grave):

| Clasificación | Condición | Efecto |
|---|---|---|
| `relacion_duplicada` / `atributo_duplicado` | Misma clave (o cualquier otra diferencia no listada) | FP; CA-05 |
| `fallo_clave` | Material idéntico, clave distinta | FP; CA-05; defecto del contrato |
| `defecto_canonizacion_motor` | Material igual salvo `p` (dos códigos para la misma proposición) | FP del motor; CA-05 |
| `subsuncion_temporal` | Material igual salvo `vig`, y una de las dos sin vigencia | No es duplicado: predicción correcta, sin TP de recobrado adicional |
| `otro_ambito` | Ámbitos distintos (`a`) | No es duplicado: el mismo hecho en otro ámbito es otro hecho del grafo |

`colision_clave`: afirmaciones alineadas con golds **distintos** que comparten clave. Debe ser 0; no cambia TP/FP (es un defecto de la clave, no del motor) y se marca. El informe lo da en `clave_logica` (por etapa) y en `por_boveda.<b>.clave_logica`, con los recuentos de cada clasificación. La subsunción se limita a `vig` (campo 1.2.0): si dos afirmaciones solo difieren en `valid_time`, siguen siendo duplicado, como en 1.0.0.

CA-05 dentro del lote añade a su clave vigencia, calificadores y postura canónicos solo si la afirmación los usa; sin ellos, la clave es la de 1.0.0.

## Juez de equivalencia (DP-16)

`juez.py` define la interfaz `JuezEquivalencia.decidir(ConsultaJuez) -> VeredictoJuez`. Se consulta solo cuando la regla no decide (predicado fuera de los equivalentes, tipo fuera de los grupos generales, valor con otra redacción, evento sin participantes comunes). Sin juez, el caso queda **pendiente** y no cuenta como coincidencia. Todo veredicto queda en el informe. Un juez cuyo modelo coincide con un modelo del lote se rechaza (`JuezNoIndependiente`). Solo hay `JuezNulo` y `JuezRegistrado` (decisiones ya tomadas, p. ej. por una persona); **no se implementa con ningún modelo** hasta que se autorice.

## Condiciones (comprobaciones propias, no se fían del lote)

CA-01 etiquetas no castellanas (heurística léxica independiente), CA-02 evidencia ausente, no localizable o cita que no está en sus posiciones (recomprobada contra el texto si se proporciona), CA-03 aceptadas sin pareja (para adjudicar) y negativos del gold violados (invención demostrada), CA-04 ids de otra bóveda y citas de documentos de otra bóveda, CA-05 duplicados, CA-06 falsos completos y fragmentos sin contabilizar. CA-07 a CA-09 quedan fuera del comparador. El soporte completo del hecho (CA-02, segunda parte) queda pendiente de juez.

## Calibración

`tests/test_calibracion_comparador.py`, con textos sintéticos neutros (`tests/sintetico.py`): el lote correcto da P = R = 1 en todas las etapas y categorías sin marcas; cada uno de los ocho errores sembrados (hecho falso, faltante, fusión incorrecta, relación invertida, falta de evidencia, etiqueta inglesa, fuga y duplicado) se detecta, más variantes (negación publicada como afirmación, homónimo mal resuelto, cita desplazada con `anchor_verified` falso, cronología invertida, salida vacía, bóveda sin lote, muestra insuficiente, juez registrado e independencia del juez). Seis mutaciones manuales del comparador ponen la suite en rojo (ver la entrega). Las pruebas `test_c1`…`test_c10` calibran el contrato 1.2.0 sobre `TEXTO_C` (`gold_c`, `lote_c`): vigencias disjuntas, vigencia y calificador incorrectos, orden de calificadores, creencia de personaje como hecho, rumor, defecto de canonización, dos ámbitos, subsunción temporal, colisión de clave y regresión del lote 1.1.0 congelado; cada una tiene su mutación de control (ver la entrega).

## Límites conocidos

- La heurística de CA-01 no sustituye a un juicio de idioma: detecta códigos e inglés evidente.
- Las menciones pronominales no se evalúan (el gold solo anota menciones nominales).
- El emparejamiento de eventos depende de que la evidencia solape; un evento sin evidencia solo coincide por descripción idéntica o por juez.
- Sin `textos`, CA-02 queda «pendiente» (citas no recomprobadas).

## Verificación del gold, acuerdo entre anotadores y rendimiento (B02.4)

Ver `VERIFICACION_Y_ADJUDICACION.md`: verificador del gold contra el texto de referencia (`verificacion.py`, con `documentos.py`, que usa el lector de fuentes de `integration/`), muestra de la segunda anotación (`muestra.py`), acuerdo medido con este comparador (`acuerdo.py`), resolución automática y muestra humana (`adjudicacion.py`) y CA-07/CA-09 (`rendimiento.py`). `pytest.ini` añade `../integration` al `pythonpath` por ese lector.

## Documentos con OCR (DO-14)

El gold de un escaneado, una imagen con texto o un diagrama se anota sobre una transcripción de referencia. Antes de comparar, `reanclaje.reanclar_gold` traslada sus posiciones al texto OCR del producto: citas, menciones y fragmento, este último en `fragmento.tramos`, que `gold.py` respeta en el alcance. La regla, los umbrales medidos y sus límites están en `OCR_GOLD.md`. Al comparador le llegan, por tanto, golds en coordenadas del producto, como los de texto.

Límite declarado: una mención que el OCR destroza queda con posición −1 y no entra en los pares de identidad. Los hechos no anclados siguen siendo obligatorios.

## Informe de medición de una selección (parte B)

`python -m s9k_evaluacion.informe_medicion` (con `PYTHONPATH=.:../contracts`) produce `informe.json` e `informe.md` a partir de los resultados del motor (`--resultados`: `01_fragmentos.jsonl` y `lote_fase*.json`; o `--lote`), el directorio del gold (`--gold-dir`, solo `*.gold.json`) y la selección prevista (`--fragmentos`). La salida debe quedar fuera del repositorio (lo comprueba: el informe cita documentos).

- El gold se carga con el esquema actual. Solo cuentan los fragmentos gold que los fragmentos procesados del mismo documento cubren entero; los demás («no procesado», «parcial») se listan como huecos y no suman FN.
- Comprueba que los ids de fragmento del motor coinciden con los de la selección (y avisa si el mismo rango llega con otro id).
- Cada lote se asigna al gold de su bóveda; con `--asignar BOVEDA_LOTE=GOLD1,GOLD2` se combinan varios golds con ids prefijados.
- Secciones: documentos y fragmentos; entidades, relaciones, identidades, atributos, eventos y cronología (esperadas, extraídas, correctas, en E1 y E4); P, R y F1 con n por etapa; información inventada (negativos violados y aceptadas sin pareja); información correcta descartada (encontrada en E1 y ausente en E4, por etapa de pérdida); pérdidas por anclaje (contrafactual con las evidencias marcadas como ancladas, solo E2); castellano (CA-01 y etiquetas sospechosas); umbrales de `CRITERIOS_DE_ACEPTACION.md` y condiciones.
- Cada cifra lleva «provisional (gold de desarrollo sin revisión humana)» o «con referencia validada»; con n < 15, «no evaluable». El informe declara siempre que la selección de desarrollo NO sirve para superar H1.
- Formatos de salida: el de la comprobación (`01_fragmentos.jsonl`, `lote_fase*.json`) y el del ejecutor por bóveda (`resumen.json` y `<CONFIG>/<bóveda>/lote.json` con `llamadas.jsonl`); con varias configuraciones se elige una con `--configuracion`. Una salida parcial (bóveda sin `lote.json`, fragmentos pendientes o fallidos) deja lo no procesado como hueco, nunca como FN.
- Sección 12, tiempo y rendimiento: por documento y por hora (fragmentos y documentos), con tokens, inferencia declarada por el servidor (`llamadas.jsonl`, `total_s`) y espera de la guarda (`resumen.guarda.espera_s`) por separado; base pared, pared sin espera e inferencia. Son tiempos del ejecutor, no del comparador.
- Huecos que detecta además: fragmentos procesados sin gold y referencias del gold a entidades que ningún fragmento evaluado declara (FN inevitable).

## Informe completo (16 puntos) — versión aparte del informe congelado (2026-12-23)

`s9k_evaluacion/informe_completo.py` usa `informe_medicion.medir` sin cambios (congelado en b55305e5) y añade:

- los intervalos de Wilson al 95 % con su n en cada P y R;
- el punto 14, reanudación real: llamadas reproducidas, fragmentos pendientes o fallidos, selección sin procesar (una parada antes de escribir el lote) y, con `--reanudacion-de`, fragmentos rehechos o perdidos y afirmaciones duplicadas por clave lógica entre ejecuciones;
- el punto 15, criterios originales (CRITERIOS §1 y §3) con los históricos de §4.3 solo como contexto;
- el punto 16, estimación para H1 (fragmentos en 2 h de inferencia, rango por documento y horas para N caracteres).

`--rotulo ENSAYO` rotula el informe entero. Cada cifra conserva su referencia (provisional o validada).

## Comparación pareada de configuraciones (er9 frente a er10): regla fijada antes de ver resultados

`s9k_evaluacion/comparacion_pareada.py`, con la regla en el docstring del módulo:

- **Validez:** mismo gold, mismos fragmentos evaluados y mismo n. Si no, el resultado es «no comparable».
- **Métrica que decide:** el recobrado de relaciones en E4, pareado por hecho gold, con la prueba exacta de McNemar (α = 0,05).
- **Salvaguardas obligatorias:**
  - CA-01..06 no empeoran;
  - la precisión de relaciones en E4 no baja más de 0,02;
  - la precisión de lo aceptado automáticamente no cae por debajo de 0,98;
  - el recobrado de atributos no baja de forma significativa.
- **Veredicto:** «B mejor», «B no peor» o «B peor». Con n < 15, «no evaluable».

Tamaño de muestra (hechos gold de relaciones, potencia 0,8), según la proporción discordante esperada:

| Discordantes | d = 0,10 | d = 0,15 | d = 0,20 |
|---|---:|---:|---:|
| 10 % | 77 | 33 | 18 |
| 20 % | 155 | 68 | 37 |
| 30 % | 234 | 103 | 57 |

Las 60 relaciones de desarrollo solo detectan diferencias de unos 16 puntos, con un 20 % de discordantes.

**Presupuesto de la pareja.** `16_estimacion_h1.presupuesto_pareada` lo recalcula con los tiempos reales del informe, para d = 0,10 y un 10 %, 20 % o 30 % de discordantes. Da:

- las relaciones gold necesarias y los fragmentos con gold que hacen falta, según la densidad medida de relaciones por fragmento;
- los fragmentos con gold que faltan;
- las horas de inferencia y de pared, sumando las dos configuraciones;
- el exceso sobre las 2 h autorizadas.

Si solo se midió una configuración, la otra se supone tan lenta como la más lenta medida (queda declarado). El orden fijado es medir primero er9 en los 13 fragmentos, dentro del presupuesto. La pareja con er10 la decide el propietario con esa cifra.

## Código de calificador y visibilidad (comparador 1.2.0, decisión del 23-12)

**Código de calificador.** Se trata como el predicado:

1. coincidencia literal;
2. si no, los códigos que el gold declara en `calificadores[].equivalentes`;
3. si no, el juez (DP-16, tipo `calificador`). El juez recibe solo los dos códigos y la clave del gold, sin la afirmación ni la configuración de la que viene.

La entidad, el valor, la unidad y el comparador siguen exactos en forma canónica. El juez solo decide si dos códigos nombran lo mismo: «al menos 12» y «12» nunca coinciden. Se publican siempre las dos cifras en `calificador_codigo`: `literal` y `con_equivalencia`. Decide la segunda, que es la de `metricas`. Las marcas y la clave lógica son las de la cifra que decide. Vale igual para er9 y er10.

**Visibilidad.** Se puntúa aparte del F1 de conocimiento, en `visibilidad` por etapa. Para cada par alineado (afirmación o entidad) cuyo gold anota la visibilidad, la restricción propuesta puede ser:

- correcta;
- omitida, contando aparte las omitidas cuyo gold está restringido;
- más cerrada que el gold;
- incomparable;
- **más abierta que el gold**, que va destacada en `ALERTA_mas_abierta_que_el_gold`, con sus casos, porque es una fuga potencial.

Las tasas solo se dan con n ≥ 15; si no, el estado es «no evaluable». El informe completo (versión 1.1.0) muestra las dos cosas en E4.

