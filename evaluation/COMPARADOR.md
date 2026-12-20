# Comparador independiente del Equipo B (versión 1.0.0, B02.4)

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

## Juez de equivalencia (DP-16)

`juez.py` define la interfaz `JuezEquivalencia.decidir(ConsultaJuez) -> VeredictoJuez`. Se consulta solo cuando la regla no decide (predicado fuera de los equivalentes, tipo fuera de los grupos generales, valor con otra redacción, evento sin participantes comunes). Sin juez, el caso queda **pendiente** y no cuenta como coincidencia. Todo veredicto queda en el informe. Un juez cuyo modelo coincide con un modelo del lote se rechaza (`JuezNoIndependiente`). Solo hay `JuezNulo` y `JuezRegistrado` (decisiones ya tomadas, p. ej. por una persona); **no se implementa con ningún modelo** hasta que se autorice.

## Condiciones (comprobaciones propias, no se fían del lote)

CA-01 etiquetas no castellanas (heurística léxica independiente), CA-02 evidencia ausente, no localizable o cita que no está en sus posiciones (recomprobada contra el texto si se proporciona), CA-03 aceptadas sin pareja (para adjudicar) y negativos del gold violados (invención demostrada), CA-04 ids de otra bóveda y citas de documentos de otra bóveda, CA-05 duplicados, CA-06 falsos completos y fragmentos sin contabilizar. CA-07 a CA-09 quedan fuera del comparador. El soporte completo del hecho (CA-02, segunda parte) queda pendiente de juez.

## Calibración

`tests/test_calibracion_comparador.py`, con textos sintéticos neutros (`tests/sintetico.py`): el lote correcto da P = R = 1 en todas las etapas y categorías sin marcas; cada uno de los ocho errores sembrados (hecho falso, faltante, fusión incorrecta, relación invertida, falta de evidencia, etiqueta inglesa, fuga y duplicado) se detecta, más variantes (negación publicada como afirmación, homónimo mal resuelto, cita desplazada con `anchor_verified` falso, cronología invertida, salida vacía, bóveda sin lote, muestra insuficiente, juez registrado e independencia del juez). Seis mutaciones manuales del comparador ponen la suite en rojo (ver la entrega).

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
