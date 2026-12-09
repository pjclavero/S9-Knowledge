# 92 · El alta de entidad, decidida desde el producto

## El defecto, medido

El recorrido `revisión -> apply` terminaba dejando en el grafo `V3Assertion`,
`V3Evidence` y `V3Source`, y **ninguna `:Entity`**. El panel ofrecía entonces un
enlace al resultado que acababa en **404**, porque el ámbito del lector se
deriva de las entidades: sin ninguna, el workspace no aparecía en
`workspaces()`.

La causalidad está demostrada por intervención, no deducida: inyectando **una
sola** `:Entity` con `entity_id`, el workspace apareció y el mismo destino pasó
de 404 a 200.

## Lo que NO era

No era una tubería accidentalmente desconectada. La ausencia de `CREATE_ENTITY`
en el plan sellado era una **decisión existente y documentada**, en la cabecera
de `review_plan.py`:

> Un extremo `pending_creation` exige un `CREATE_ENTITY`, y eso sólo lo autoriza
> un alta aprobada (`pipeline/entity_decisions.py`): aprobar una propuesta de
> revisión NO es aprobar el alta de una entidad, y esa frontera la cruza una
> persona, no este módulo.

Lo que faltaba era la **segunda decisión**, que hasta aquí sólo se podía tomar
desde la línea de comandos (`ingest_cli --revisar --aprobar-alta <id>`) y de una
en una.

## Lo que este corte añade, pieza a pieza

### 1. La ranura del sobre (`entity_altas`)

`entity_decisions.reconcile` es la definición canónica de «esto es un alta», y
por el camino de la cola de trabajos **no se invocaba nunca**: sólo lo llamaba
el CLI. La corrida hacía la pregunta y tiraba la respuesta.

Ahora `review_export.run_entity_altas` la llama con los mismos insumos que le
pasa el CLI —las filas de resolución (`ingest_report.resolution_rows`, extraída
para que haya **una sola** derivación), lo observado en el snapshot, las
superficies de las menciones y el catálogo de identidades— y publica sus
`CREATE_ENTITY_REQUIRED` en el sobre del paquete, bajo `plan_context`.

Viaja como **pregunta**: ninguna entrada lleva campo de aprobación. Y
`entity_type` puede salir ausente (en un grafo nuevo el resolutor no tiene con
qué inferirlo): se publica como ausencia, no se rellena.

La **ausencia de la clave** significa «esta corrida no publicó altas» —una
corrida anterior a este corte— y se distingue de un diccionario vacío.

### 2. La autoridad canónica

La decisión vive en la tabla `entity_altas` del **almacén de revisión**, que ya
es la autoridad de las decisiones de propuesta y de los planes sellados. No en
un fichero aparte, por dos razones:

- reabriría el problema de las dos verdades que el Corte 2 cerró;
- un alta aprobada **tiene que invalidar el plan sellado**, y eso sólo es
  atómico si las dos cosas se tocan en la misma transacción.

La aprobación es idempotente **por la base** (clave primaria
`(workspace, job_id, entity_id)`), conserva el autor y el momento de la primera,
y deja evento `ENTITY_ALTA_APPROVED` en la cadena encadenada del workspace.

### 3. La pantalla

`GET /panel/operations/altas?trabajo=<corrida>`: la entidad, su tipo (o su
ausencia declarada, que se pide), sus alias, y el **fragmento soportante** de
cada propuesta de esa corrida que la nombra.

- La corrida se resuelve **contra la cola y con ámbito**; el workspace sale de
  ahí, nunca del query string.
- El filtro de visibilidad se aplica **en el servidor, sobre las propuestas**,
  antes de componer nada: lo que la política oculta no llega al navegador.
- **Un formulario por entidad.** No hay «aprobar todas», igual que en el CLI.

La escritura está declarada en el chasis como capacidad `alta_de_entidad`
(`POST /panel/operations/altas`, rol `admin`, auditada).

### 4. El `CREATE_ENTITY`, con tres condiciones

`seal_review_plan` emite un alta si y sólo si:

1. una persona la **aprobó**, en la autoridad;
2. **esta corrida la declaró** en su sobre (es lo que hace que un id de otro
   workspace, de otra corrida o inventado no se cuele);
3. alguna afirmación **que entra en el plan la menciona** (crear un nodo suelto
   que nada sostiene sería escribir algo que nadie revisó).

Lo que no entra se dice con código enumerado y cerrado por construcción
(`ALTA_CODES`): `ALTA_NOT_DECLARED_IN_RUN`, `ALTA_NOT_REFERENCED`,
`ALTA_WITHOUT_TYPE`.

### Y se le DICE al operador, que es lo que faltaba

La primera versión de este corte calculaba esos motivos, los devolvía y no los
consumía nadie: sólo iban a `log.warning`. Medido en vivo por el revisor —seis
altas aprobadas, dos en el plan— el acuse decía `PLAN_SEALED_SIN_PROYECCION` y
no mencionaba las otras cuatro. Falsa confirmación sobre la pieza que este
corte añade.

Ahora la omisión se **persiste con el plan** (`sealed_plans.altas_omitidas_json`,
no se recalcula al pintar: el motivo se decidió con las propuestas y las
aprobaciones de aquel instante) y sale por dos sitios:

- el **acuse**, con precedencia declarada — `PLAN_SEALED_SIN_ALTAS` pesa más
  que `PLAN_SEALED_SIN_PROYECCION`, porque sin la entidad tampoco habrá nada a
  lo que enlazar después; con las dos, `PLAN_SEALED_INCOMPLETO`;
- la **pantalla de altas**, por entidad y con el motivo traducido. Se traduce
  el CÓDIGO, nunca el texto del motor, y un código que este despliegue no sepa
  interpretar **se nombra**, no se descarta.

## Ningún contrato congelado se versiona

`CREATE_ENTITY` ya estaba en el enum del `graph-mutation-plan-v3.schema.json`,
el planificador del motor ya lo emitía por el camino del CLI, y el executor y el
validador ya sabían tratarlo. Lo que este corte añade viaja en `plan_context`,
que es el sobre interno del paquete de propuestas, y en una tabla nueva del
almacén de revisión. El plan sellado se valida contra el schema de `main`, y hay
una prueba que lo **comprueba** en vez de afirmarlo.

## El recorrido, EJERCIDO CONTRA UN GRAFO DE VERDAD

Una versión anterior de este documento decía que la pieza 7 «no está ejercida
contra infraestructura real» y delegaba la garantía en «el recorrido con
grafo». **Las dos mitades eran falsas**, y conviene decir por qué, porque el
error es reutilizable:

1. **Sí se puede medir aquí.** El arnés de Neo4j efímero
   (`grafo_real` / `grafo`, contenedor propio retirado por nombre con
   `docker rm -f`, nunca `prune`) ya existía en `test_panel_apply_desde_la_ui.py`
   desde cortes anteriores. Dar una medición por imposible sin buscar cómo la
   habían hecho los cortes previos es lo que produjo la afirmación falsa.
2. **El fichero al que se delegaba NO cubría la garantía.** Su recorrido no
   aprueba ningún alta, y su testigo del enlace **tolera explícitamente el
   404**. Delegar una garantía en un testigo que admite el fallo es dejarla sin
   cubrir.

Lo medido, todo por HTTP y sin tocar el grafo a mano
(`test_E2E_aprobar_el_alta_hace_que_el_destino_deje_de_dar_404`):

    ingesta -> aprobar la propuesta -> APROBAR EL ALTA -> sellar -> aplicar

    plan sellado                trae `CREATE_ENTITY` del alta aprobada
    tras el apply               nodos `:Entity` con `entity_id` Y `workspace`
    provider.workspaces()       incluye el workspace   (antes `[]`)
    destino del acuse           **200**                (antes 404)

La mitad negativa —qué pasa **sin** aprobar ningún alta— la fija
`test_SIN_ALTA_APROBADA_el_destino_niega_el_apply_que_acaba_de_ocurrir`, que
antes se llamaba «BLOQUEO» y prometía ponerse roja el día que el bloqueo se
levantara. No lo hizo: el bloqueo se levantó y el caso siguió verde, porque su
recorrido no aprueba ningún alta. Su gatillo está reescrito como lo que de
verdad mide.

## RC2-05: las relaciones entre entidades nuevas se proyectan en el mismo apply

**Defecto (RC-E2E final, §6.5 de `docs/94`).** Con el grafo vacío, la revisión
aprobó altas y un hecho entre ellas; el plan salió con `PLAN_SEALED_SIN_PROYECCION`
y el apply dejó entidades y hechos pero **0 relaciones**. Las anclas de estado salen
del snapshot de la corrida y una entidad que no estaba en el grafo al ingerir no
tiene ancla, así que `_proyeccion` omitía la arista con `PROJECTION_NO_ANCHOR`.

**Contrato tras la corrección** (`review_plan.seal_review_plan`):

- **Qué se proyecta.** Una arista `PROJECT_RELATION` por cada propuesta
  aprobada cuyo hecho no es negativo y cuyos dos extremos están resueltos: cada
  extremo, o bien existe en el grafo con ancla *observada* (como antes), o bien
  es una entidad nueva cuyo `CREATE_ENTITY` **entra en este mismo plan**.
- **Cuándo.** Dentro del mismo apply y de la misma transacción: el plan lleva las
  altas por delante de la arista que las usa (se impone el orden; no depende del
  nombre del claim).
- **Con qué identidad.** La del alta aprobada (`entity_id`), nunca un nombre
  parecido. Sólo ancla un alta que una persona aprobó, que la corrida declara y
  que alguna afirmación incluida menciona (las tres condiciones de
  `_altas_aprobadas`). Dos entidades con el mismo nombre no se confunden.
- **Ancla.** Un extremo creado por el plan no tiene versión previa: la arista
  va con `expected_state=WOULD_CREATE` y, si el **sujeto** es nuevo, sin
  `expected_version`/`expected_hash`. El executor comprueba, sobre el plan
  *firmado*, que el plan trae el `CREATE_ENTITY` de ese sujeto **y que esta
  misma ejecución lo ha creado** (no un no-op por clave de idempotencia de un
  apply anterior: eso aborta con `EXEC_ANCHOR_NOT_CREATED_HERE`), y que el nodo
  es visible en la transacción y en el ámbito del plan. Un sujeto que ya
  existe conserva su control optimista (versión y hash copiados de su ancla
  observada).
- **Los cinco códigos de omisión** (`PROJECTION_CODES`), todos con la
  afirmación dentro del plan y la arista fuera:
  `PROJECTION_NO_ANCHOR` (falta ancla de algún extremo y su alta no está
  declarada por la corrida), `PROJECTION_ALTA_NOT_IN_PLAN` (extremo nuevo cuya
  alta no entra: no aprobada, o `ALTA_*` del plan), `PROJECTION_ANCHOR_NOT_OBSERVED`
  (estado leído de un catálogo en fichero, no del grafo),
  `PROJECTION_ENTITY_NOT_IN_GRAPH` (ancla `pending_creation` sin alta en el
  plan) y `PROJECTION_NEGATED_FACT` (hecho negado).
- **Dónde se dice.** El sellado acusa `PLAN_SEALED_SIN_PROYECCION` o, si *todas*
  las omitidas lo son por `PROJECTION_ALTA_NOT_IN_PLAN`,
  `PLAN_SEALED_SIN_PROYECCION_ALTA` (que manda a la pantalla de entidades
  nuevas). La omisión se **persiste con el plan** (`projections_omitted_json`),
  la pantalla del plan la lista con su causa y el APPLY responde
  `PLAN_APPLIED_SIN_PROYECCION` (nota `APPLY_RELATIONS_NOT_PROJECTED`): un plan
  que no proyecta una relación aprobada no es «aplicado entero».
- **Qué cuenta como relación perdida (N3).** Un hecho NEGADO no es una relación
  aprobada que no se añada (el grafo no aprende lo que el texto niega): no se
  cuenta en el acuse, ni se persiste, ni genera la nota del apply. Cada omisión
  persistida identifica la relación (extremos por el nombre que declaró la
  corrida y predicado de la propuesta) y la pantalla la lista escapada. El
  acuse parcial se pinta con el tipo `aviso`, no con el del éxito pleno, y el
  evento de auditoría `REVIEW_PLAN_APPLIED` lleva `projections_omitted` y
  `projections_omitted_codes` solo cuando las hay (los eventos de siempre no
  cambian).
- **Almacén de revisión anterior (N6).** Abrir un almacén sin la columna
  `projections_omitted_json` la añade (`SQLiteReviewStore._migrar`); su fila
  vieja se lee como ausencia de constancia, no como «sin omisiones». El
  despliegue (`deploy/scripts/review_store.py preparar`) PRESERVA un almacén
  existente válido sin abrirlo con `SQLiteReviewStore`: la migración ocurre al
  arrancar el visor, no en el despliegue.
- **Fallo durante el apply.** Todo ocurre en una transacción: si falla tras
  crear los nodos y antes de la arista, se revierte todo (`EXEC_DRIVER_FAILURE`,
  resultado `ABORTED`); no hay éxito parcial. Reintentar converge: las marcas de
  idempotencia por operación hacen no-op lo ya aplicado y no duplican nodos ni
  aristas.
- **Sin cambios para lo que ya funcionaba.** Un plan sin altas aprobadas (o con
  altas que no anclan ninguna arista) conserva operaciones, orden y `plan_hash`.
  `plan_id` no depende de las operaciones.

**Límites residuales, declarados (medidos con test de caracterización).**

- **H4 · misma alta en dos corridas.** El `entity_id` de un alta se deriva de
  `(workspace, superficie, tipo)`, así que dos corridas del mismo workspace
  pueden declarar la misma entidad. Si se ingieren A y B antes de aplicar nada
  y se aplica A, aprobar el alta en B aborta el plan entero con
  `EXEC_TARGET_ALREADY_EXISTS` (no escribe nada) y no aprobarla deja
  `PROJECTION_ALTA_NOT_IN_PLAN`: las relaciones de B no se proyectan. Sin
  corregir aquí.
- **H5 · clave del alta inestable.** La clave de idempotencia del
  `CREATE_ENTITY` incluye la `decision_id` de la primera decisión (por orden)
  que menciona la entidad. Aprobar después otra propuesta que ordena antes y
  volver a sellar cambia la clave: el alta de un plan ya aplicado deja de ser
  un no-op y aborta con `EXEC_TARGET_ALREADY_EXISTS`. Sin corregir aquí.
- **H10 · partida.** Un plan de revisión con `partida_id` no es aplicable hoy
  (`EXEC_REVELACION_NO_DECLARADA`: el plan no declara `known_from_session`).
  Es anterior a este cambio y sigue igual.
- **N1 · re-sellar tras aplicar (consecuencia de H3).** El plan 1 se aplica; se
  aprueba otra relación cuyo sujeto es una entidad que el plan 1 ya creó; al
  re-sellar, el alta vuelve a salir en el plan, pero su clave de idempotencia
  es la misma y se ejecuta como no-op: la arista nueva, anclada a esa alta,
  aborta con `EXEC_ANCHOR_NOT_CREATED_HERE` (antes de la corrección de H3 se
  escribía sin control optimista). El plan entero se revierte, así que la
  afirmación nueva tampoco entra. No hay salida para esa relación desde el
  producto (declarado); rechazándola, el resto sí se puede volver a preparar.
- **Lo que el producto dice en cada rechazo (N4, N8, N9).** Que lo que se iba a
  crear ya exista tiene TRES causas, con remedios distintos, y se distinguen por
  la operación del plan que chocó (su tipo sale del plan sellado, no del texto
  del rechazo):

  | choca | acuse | plan `superseded` con causa | botón de «preparar» |
  |---|---|---|---|
  | un ALTA de entidad que ya existe (`EXEC_TARGET_ALREADY_EXISTS` de un `CREATE_ENTITY`) | `APPLY_REJECTED_YA_EXISTE` | `PLAN_SUPERSEDED_YA_EXISTE` | NO, hasta que cambie una decisión sobre una propuesta que está en el plan |
  | una AFIRMACIÓN repetida (`EXEC_TARGET_ALREADY_EXISTS` de un `CREATE_ASSERTION`: la añadió otra ingesta) | `APPLY_REJECTED_AFIRMACION_YA_EXISTE` | `PLAN_SUPERSEDED_AFIRMACION_YA_EXISTE` | SÍ |
  | una relación anclada en un alta que no se ejecutó aquí (`EXEC_ANCHOR_NOT_CREATED_HERE`, N1) | `APPLY_REJECTED_ANCLA_YA_APLICADA` | `PLAN_SUPERSEDED_ANCLA_YA_APLICADA` | SÍ |

  El plan guarda además CUÁL propuesta chocó (nota `APPLY_CONFLICT_PROPOSAL:`) y
  la pantalla dice su relación. El bloqueo del botón (sólo el alta) se levanta
  cuando el conjunto de decisiones que sostenían el plan cambia (una propuesta
  rechazada, o una decisión rehecha). El texto no manda a quien administra: el
  remedio lo tiene quien revisa. Límite: rehacer la misma decisión también cuenta
  como cambio, y si el alta sigue existiendo el siguiente intento aborta igual y
  el plan vuelve a quedar bloqueado.
  Al provocarlo de verdad (otra ingesta ya añadió la misma entidad o la misma
  afirmación) la ingesta NO lo filtra: `ingest_cli` arma un snapshot sólo de
  entidades y un libro mayor en memoria, así que es alcanzable. El tercer choque
  no se provoca por el panel (el plan sella alta y relación juntas); lo mide el
  doble del writer.
- **Orden por nombre.** Las altas van por delante de la arista por una
  partición explícita sólo cuando hay una arista anclada en el plan; no se
  reordena ningún plan que no la tenga (su `plan_hash` no se mueve).
- **El doble del writer no es Neo4j.** La visibilidad por ámbito de partida la
  decide el propio doble; lo que depende de Cypher real lo miden los casos
  gateados por `S9K_WRITER_NEO4J_REAL` que ejecuta la CI.

**Pauta de operador: carga inicial con varias fuentes** (lenguaje llano).

1. Si vas a cargar varias fuentes en una instalación vacía, **prepara y añade
   una fuente cada vez**: revisa sus propuestas, da el visto bueno a sus
   entidades nuevas, prepara y añade, y solo entonces ingiere la siguiente.
   Así la segunda fuente ya ve en el conocimiento lo que la primera dejó.
2. **No ingieras la fuente B antes de haber añadido la A** si las dos hablan de
   las mismas personas o lugares: la B las presentaría otra vez como
   «entidades nuevas».
3. El visto bueno a una entidad nueva **no se puede deshacer**. Antes de darlo,
   comprueba que esa entidad no está ya en el conocimiento (por ejemplo, por una
   ingesta anterior). Si ya está, **no la apruebes**: darla de alta otra vez
   hace que todo lo preparado se rechace y no se añade nada.
4. Si te sale el aviso «alguna relación no se va a añadir porque enlaza con una
   entidad nueva», mira la pantalla de entidades nuevas. Si la entidad es
   realmente nueva, apruébala y vuelve a preparar. Si ya estaba, esa relación
   **no se podrá añadir desde esta ingesta** (es un límite conocido).
5. **Tras añadir al conocimiento lo aprobado de una ingesta, desde esa misma
   ingesta no se pueden añadir relaciones nuevas sobre las entidades que creó.**
   Si necesitas una relación más sobre ellas, ingiere de nuevo la fuente cuando
   las entidades ya estén en el conocimiento. Esta pauta no está probada por
   ningún test: es el límite N1, y la corrección de fondo de H4, H5 y N1 es la
   issue #301.
6. Si un intento de añadir dice que «algo de lo preparado ya existía», lee QUÉ:
   - **un alta de entidad que ya estaba:** repetirlo da el mismo resultado y la
     pantalla no ofrece preparar de nuevo. El alta ya aprobada no se puede
     deshacer (no existe «rechazar un alta»): rechaza en la revisión TODAS las
     propuestas aprobadas que nombran esa entidad (la pantalla dice una de
     ellas), porque el alta sólo entra en el plan si alguna afirmación la
     referencia; en cuanto cambies una decisión sobre una propuesta que está en
     el plan podrás preparar otra vez lo demás;
   - **una relación que ya estaba** (la añadió otra ingesta): la pantalla dice
     cuál; recházala y vuelve a preparar lo demás;
   - **una relación sobre una entidad que esta ingesta ya añadió antes:** es el
     punto anterior; recházala y vuelve a preparar lo demás.
   En ningún caso hace falta avisar a quien administra el servicio.

**Alternativas descartadas.** (1) Resolver las referencias en APPLY, tras crear
los nodos: obliga a que el plan firmado no declare la arista y el executor la
deduzca, es decir, ejecutar algo que nadie firmó. (2) Proyección diferida en una
segunda fase del apply: reintroduce el «plan a medias que otro apply termina».
(3) La elegida: anclar la arista en el `CREATE_ENTITY` del mismo plan, que el
executor y el motor (`engine/planner.py`, equipo 11A) ya soportaban; sólo faltaba
que el camino de revisión web, que sella desde propuestas aprobadas, lo usara.

**Medido sin grafo / no medido.** Plan y ejecución contra un doble transaccional
del writer: `data-engine/app/tests/test_rc2_05_relaciones_primera_ingesta.py`;
calibrador `scripts/calibracion/mutaciones_rc2_05_relaciones_primera_ingesta.py`.
Contra Neo4j real hay casos en el mismo módulo, gateados por
`S9K_WRITER_NEO4J_REAL`: el paso de CI «Cobertura Neo4j REAL» los descubre y los
ejecuta (exige `skipped==0`); en el laboratorio no se ejecutan (sin Neo4j).

## Lo que este corte NO hace, dicho en voz alta

- **No unifica el CLI con la autoridad del visor.** Son dos superficies y se
  declara como deuda en la cabecera de `ingest_cli.py`: el motor no puede leer
  el almacén del visor sin invertir la dirección de dependencia, y eso es un
  carril aparte.
- **No calibra el encadenado de la auditoría**, sólo la presencia del evento y
  que la cadena verifica. Que un evento manipulado ponga roja la verificación
  es una propiedad distinta, y queda declarada como deuda.
