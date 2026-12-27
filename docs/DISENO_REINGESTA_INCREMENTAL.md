# Reingesta incremental: reutilizar lo que no cambia de un documento

> **Estado: DISEÑO. No está implementado.** Nada de lo que se describe aquí existe todavía en el producto. Se hará en el bloque B06,
> en entregas pequeñas, cuando esté integrado el trabajo anterior del escritor sobre citas y copias. No cambia ningún requisito ni el
> contrato: la jerarquía de `CONTRATO.md` §1 manda sobre este documento.

## 1. Problema

El identificador de un fragmento (`SourceChunk.chunk_id`) sale del documento, su hash, la versión de fragmentación y su orden. En cuanto
cambia una palabra del documento cambia el hash, y con él todos los identificadores: el escritor publica de nuevo todos los fragmentos,
sus citas y los apoyos de cada hecho, aunque casi todo el texto sea el mismo.

## 2. Lo medido

Qué parte de los fragmentos de la versión nueva tiene exactamente el texto de uno de la anterior. Libros inventados de 1.000, 5.000 y
10.000 citas en tres formas (markdown, texto y texto seguido), diez medidas de cada cambio. Medido en el commit `6256351b`, en el flujo de
comprobaciones de GitHub, con:

```
python integration/herramientas/medir_fragmentos.py --citas 1000,5000,10000 --veces 10
```

| Cambio en el documento | Siguen iguales (medianas) | Peor medida |
|---|---|---|
| Un párrafo insertado, borrado o cambiado | 97 % o más en 70 de los 81 casos; la menor, 67,5 % | 50 %: se rehacen 57 fragmentos de unos 115 (1.000 citas, markdown, borrar uno del principio) |
| 1 % de los párrafos cambiado | 84,6–91 % | 49,8 %: 281 de unos 558 (5.000 citas, texto) |
| 1 % entre insertados, borrados y cambiados | 38,1–61,1 % | 6,3 %: 104 de unos 111 (1.000 citas, texto) |

Es lo que conserva la fragmentación, no el tiempo que se ahorra: eso se mide en la última entrega. Compensa hacerlo.

## 3. Decisiones

Son del organizador: técnicas y dentro del bloque B06. Ninguna cambia un requisito ni el contrato.

1. La correspondencia se hace **en el escritor**. No cambian `chunk_id`, el fragmentador ni el contrato.
2. `FORMATO` pasa a **12** y el escritor acepta también **11**. No se migra nada: lo que no tenga registro de versiones se lee con los
   campos del fragmento. En producción no hay datos de este escritor; solo afecta a bóvedas de prueba.
3. Un hecho que el motor **no vuelve a sacar** de un párrafo igual se retira, como hoy.
4. Abrir algo vale solo si ninguna otra versión lo tiene más cerrado por una persona. Si la hay, no se abre y se avisa. Es entre piezas
   **distintas** que dicen lo mismo en versiones distintas; sobre una misma pieza compartida manda la última orden (§4.4). El aviso nombra
   la otra versión **solo a quien la ve**. A quien no, se le dice lo mismo que en cualquier orden que no lo abre todo, con una frase fija
   que no indica que haya otra. Cambia lo que pasa hoy (§6, «Diferencias admitidas»).
5. La web usa la función común `posicion` **antes** de E7 (lo hace B07).
6. **Nada se enciende antes de E7.**

## 4. Diseño

### 4.1. Qué es «lo mismo»

Mismo documento, texto idéntico letra a letra, mismas regiones y dibujos, y mismos ámbito, sesión, nivel declarado y privacidad.

- La huella que ya se guarda (`texto_huella`) compara palabras normalizadas: no basta. Hace falta una exacta.
- `region_id` lleva dentro el hash del documento, así que cambia en cada versión: las regiones se emparejan por orden y contenido.
- Los fragmentos repetidos se emparejan por orden de aparición, y solo si hay los mismos en las dos versiones.
- Si la versión que llega es más cerrada, no se reutiliza nada: cuenta como otra fuente, como hoy.
- Una cita es la misma si lo son su fragmento, su posición **dentro de él**, su texto y su región. `clave_cita` lleva el identificador
  del fragmento y posiciones del documento, y no sirve para emparejar.
- Un apoyo se reutiliza solo si lo que dice el hecho es idéntico; si no, se crea otro.

### 4.2. Registro por versión

Etiqueta nueva, `S9KVersionFragmento`: fragmento publicado, identificador con que llegó, documento, revisión, hash, orden, inicio, fin,
confirmado, citas que volvieron en esa versión (con posición, página, región y caja) y apoyos que volvieron.

- Que el fragmento siga en la versión **no basta** para sostener un hecho: tiene que constar su apoyo entre los que volvieron
  (decisión 3).
- El fragmento conserva en sus campos la última versión en que llegó, y `de_version` mantiene su firma: quien ya la usa acierta con el
  fragmento vigente.
- La posición y la página de una cita son las de la última versión en que volvió.

### 4.3. Identificadores

El lote habla con los suyos y lo publicado puede tener otros. Lo traduce **una sola** función, leyendo el registro: volver a leer un lote
guardado da siempre las mismas piezas. El recibo (`confirmed_chunk_ids`) lleva los del **lote**: el worker los compara con los suyos y,
con otros, el trabajo no acabaría nunca.

### 4.4. Lo ocultado

- Lo que una persona cerró sigue cerrado en la pieza compartida, sin copiarlo.
- Una pieza está en varias versiones a la vez y **no puede heredar de sí misma**: nadie podría volver a abrirla.
- «Otra versión» es entonces otra pieza que dice lo mismo sin ser esa: a esas se aplica la decisión 4. Sobre una misma pieza, aunque esté
  en varias versiones, no hay nada que comparar: manda la última orden, también si abre.
- Lo que sí es nuevo pasa por las comprobaciones de hoy (`Seguimiento`).

## 5. Funciones que preguntan por la versión o la posición

Escritor (`integration/s9k_integracion/escritor/`):

| Módulo y función | Qué haría |
|---|---|
| `lectura`: `de_version` | Igual; al lado, `en_version`, que mira el registro |
| `lectura`: `version_completa` | Contar los órdenes confirmados en los registros de esa versión |
| `lectura`: `sostenida` | Pedir que el apoyo conste entre los que volvieron, y no su `source_hash` |
| `repaso`: `_cuenta`, `_confirmados`, `_vale`, `_dejan_de_sostener`, `Repaso.cerrar`, `anotar` | Contar y vigilar registros |
| `lote`: `_precargar` | Leer de una vez huellas, registros y citas candidatas |
| `lote`: `_fragmento` | Decidir si se reutiliza o se crea, y anotar la versión |
| `lote`: `_id_cita`, `_evidencias`, `_apoyos` | Reutilizar cita y apoyo, y anotar que volvieron |
| `lote`: `_avisar_de_lo_que_se_tapa` | «Está en esta versión», no «su revisión es esta» |
| `lote`: `_confirmar_fragmentos` | Confirmar en el registro |
| `lote`: `_previo_comprobado` y demás consultas por fragmento | Pasar por el traductor único |
| `ocultacion`: `_se_pisan` | Comparar posiciones de una versión común |
| `ocultacion`: `_en_otros_fragmentos`, `en_otras_versiones` | «Comparten alguna versión»; sin contar la propia pieza |
| `ocultacion`: `Seguimiento`, `SinOcultos` | «Alguna versión anterior»; sin contar la propia pieza |
| `recalculo`: `_revision_de`, `_nacidas`, `_releer`, `_ocultado_despues`, `_abrir` | Todas las versiones de la pieza; vale el resultado más cerrado |
| `correcciones`: `_cambiar_visibilidad` | Al abrir, aplicar la decisión 4, con su aviso según quién ordena |
| `reclasificacion`: relectura y traslado | La misma correspondencia; registros sin confirmar al trasladar |
| `candidatas`: `_evidencia` | Hash, fragmento y posición de una misma versión |

No cambian las que solo miran el documento (`fuentes`, `_contra_documentos`, `_adoptar_version`, `dicha_en`) ni las que trabajan con el
texto o los identificadores del lote (`cola`, `worker`, `fragmentacion`).

Web (`proyeccion`, de B07): `citadas`, `_citas`, `donde_se_lee` y `fragmentos` toman versión, orden y página de `posicion`; la etiqueta
nueva se añade a las internas. `fuentes` y `fragmento` siguen valiendo como están.

## 6. Entregas

Cada una, verde por sí sola. El interruptor está apagado en el producto hasta E7.

| Entrega | Qué lleva |
|---|---|
| **E1. Comparador** | La propiedad de ocultación, con y sin reutilizar: tras cada paso compara, por texto y no por identificador, lo que lee cada lector (textos, niveles, estado de los hechos, avisos). Con una reutilización mal hecha a propósito que tiene que detectar: mientras las dos ramas hagan lo mismo, que coincidan no prueba nada |
| **E2. Una sola forma de preguntar** | `en_version`, `versiones_de`, `posicion` y el traductor de identificadores. Mismos datos y mismo resultado |
| **E3. Registro por versión** | Se guarda y el escritor lee de él; `FORMATO` 12, aceptando 11 |
| **E4. Documentos sin nada cerrado** | Reutilizar fragmentos, citas y apoyos, con regiones y repetidos. El resto, como hoy |
| **E5. Documentos con algo cerrado** | Heredar, abrir, cerrar, avisar y deshacer con piezas compartidas. Una mutación por regla |
| **E6. Vueltas y mudanzas** | A→B→A, traslado, retirada y vuelta, versión más cerrada, publicación por partes e interrumpida |
| **E7. Encender y medir** | Con la web ya en `posicion` |

**Diferencias admitidas** entre las dos ramas:

- hay menos piezas repetidas;
- cerrar o abrir una pieza compartida vale para todas sus versiones;
- `VISTA_CAMBIADA` salta menos, porque lo que no cambió ya no cuenta como cambio;
- por la decisión 4, una orden que hoy abre una pieza deja de abrirla si una persona tiene más cerrada otra que dice lo mismo en otra
  versión. Es más cerrado que hoy, nunca más abierto.

Cualquier otra se explica, caso a caso, antes de aceptarla.

## 7. Qué pasa si se queda a medias

| Parar tras | ¿Estable? | Qué pasa |
|---|---|---|
| E1, E2 | Sí | Solo pruebas y orden interno |
| E3 | Sí | Una escritura más por fragmento, sin ahorro. El escritor anterior solo podría leer una bóveda ya escrita con `FORMATO` 12 |
| E4 a E6, apagadas | Sí | Lo mismo que tras E3 |
| E4, encendida | No | Las piezas ya compartidas existen, y cerrarlas necesita E5 |
| E5, encendida sin E6 | No | A→B→A y los traslados pueden dar por completa una versión que no lo está |
| Encendida sin la web | No | Páginas y posiciones de la versión vieja: la cita deja de poder localizarse |

Sin E2 y E3, encenderlo dejaría versiones que nunca se completan, retiraría hechos que siguen o conservaría los que ya no están, y abrir
algo podría descubrir en silencio lo de otra versión.

Después de E7, apagar el interruptor es seguro: lo compartido se sigue leyendo y lo nuevo se crea como hoy. Quitar el código, no.
