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

**Límites de RC2-05 que cierra #301** (antes declarados aquí; ahora con tests de
comportamiento en los tres niveles, ver la sección «#301» más abajo).

- **H4 · misma alta en dos corridas.** Sigue siendo cierto que dos corridas del
  mismo workspace pueden declarar la misma entidad (el `entity_id` se deriva de
  `(workspace, superficie, tipo)`). Lo que cambia: al **preparar** se lee el
  grafo y un alta que ya está **no produce `CREATE_ENTITY`**. Si B se preparó
  antes de añadir A, al añadir B el `CREATE_ENTITY` choca (el grafo cambió entre
  preparar y añadir), no se escribe nada y **preparar de nuevo lo resuelve**.
- **H5 · clave del alta inestable.** Deja de importar: un alta que esta misma
  corrida ya creó no se vuelve a emitir al re-sellar, así que su clave no puede
  chocar con su propio nodo.
- **N1 · re-sellar tras aplicar.** La arista nueva se ancla en el nodo que creó
  el APPLY anterior de la misma corrida, con su versión y su hash leídos al
  sellar; `EXEC_ANCHOR_NOT_CREATED_HERE` deja de ser el camino normal (sólo lo
  puede producir un plan sellado antes de #301). La pantalla vuelve a ofrecer
  «Preparar lo aprobado» sobre un plan aplicado cuando hay algo aprobado nuevo.

**Límites residuales, declarados.**

- **H10 · partida.** Un plan de revisión con `partida_id` no es aplicable hoy
  (`EXEC_REVELACION_NO_DECLARADA`: el plan no declara `known_from_session`).
  Es anterior a RC2-05 y sigue igual.
- **Lo que el producto dice en cada rechazo (N4, N8, N9, #301).** Que lo que se
  iba a crear ya exista tiene TRES causas, y se distinguen por la operación del
  plan que chocó (su tipo sale del plan sellado, no del texto del rechazo):

  | choca | acuse | plan `superseded` con causa | botón de «preparar» |
  |---|---|---|---|
  | un ALTA de entidad que entró en el conocimiento después de preparar y que el sellado SÍ ve (`EXEC_TARGET_ALREADY_EXISTS` de un `CREATE_ENTITY`, también el que el servidor detecta por unicidad cuando dos APPLY crean la misma entidad a la vez) | `APPLY_REJECTED_YA_EXISTE` | `PLAN_SUPERSEDED_YA_EXISTE` | SÍ: preparar de nuevo la ve y no la vuelve a crear |
  | un ALTA de entidad cuyo `entity_id` existe FUERA del alcance del plan (otra partida del mismo workspace): el sellado no la ve y preparar de nuevo repetiría el aborto | `APPLY_REJECTED_YA_EXISTE_FUERA_DE_ALCANCE` | `PLAN_SUPERSEDED_YA_EXISTE_FUERA_DE_ALCANCE` | NO (ni en pantalla ni en el servidor) hasta que cambie una decisión del plan; el remedio dicho es rechazar las propuestas que nombran esa entidad |
  | una AFIRMACIÓN repetida (`EXEC_TARGET_ALREADY_EXISTS` de un `CREATE_ASSERTION`: la añadió otra ingesta) | `APPLY_REJECTED_AFIRMACION_YA_EXISTE` | `PLAN_SUPERSEDED_AFIRMACION_YA_EXISTE` | SÍ |
  | una relación anclada en un alta que no se ejecutó aquí (`EXEC_ANCHOR_NOT_CREATED_HERE`; sólo un plan sellado antes de #301) | `APPLY_REJECTED_ANCLA_YA_APLICADA` | `PLAN_SUPERSEDED_ANCLA_YA_APLICADA` | SÍ |

  El plan guarda además CUÁL propuesta chocó (nota `APPLY_CONFLICT_PROPOSAL:`) y
  la pantalla dice su relación; si después cambia una decisión de las que
  sostenían el plan, la causa pasa a la genérica y el culpable deja de citarse.
  El texto no manda a quien administra: el remedio lo tiene quien revisa.
- **Afirmación repetida entre fuentes.** Si dos fuentes afirman EXACTAMENTE el
  mismo hecho (mismos extremos, predicado y dirección), el `assertion_id` es el
  mismo y el segundo APPLY aborta (`APPLY_REJECTED_AFIRMACION_YA_EXISTE`); el
  remedio sigue siendo rechazar esa propuesta. #301 no lo cambia: añadir la
  evidencia de la segunda fuente a la afirmación existente es otra decisión.
- **Orden por nombre.** Las altas van por delante de la arista por una
  partición explícita sólo cuando hay una arista anclada en el plan; no se
  reordena ningún plan que no la tenga (su `plan_hash` no se mueve).
- **El doble del writer no es Neo4j.** La visibilidad por ámbito de partida la
  decide el propio doble; lo que depende de Cypher real lo miden los casos
  gateados por `S9K_WRITER_NEO4J_REAL` que ejecuta la CI.

**Pauta de operador: carga inicial con varias fuentes** (lenguaje llano).

1. Puedes ingerir varias fuentes seguidas. Si dos hablan de la misma persona o
   lugar, las dos la presentarán como «entidad nueva» mientras ninguna se haya
   añadido: dale el visto bueno en las dos si es nueva.
2. Al **preparar** se comprueba el conocimiento que ya existe. Si una entidad
   que esta ingesta da por nueva ya está (por ejemplo, porque otra ingesta la añadió), **no
   se crea otra vez**, y la pantalla de entidades nuevas lo dice y ofrece el
   botón «Usar la entidad que ya existe». Las relaciones de esta ingesta con
   esa entidad no se añaden hasta que lo pulses y vuelvas a preparar: dar el
   visto bueno al alta no basta, porque usar una entidad que no añadió esta ingesta
   es una decisión aparte.
3. Si al añadir sale «una de las altas iba a crear una entidad que ya está»,
   es que entró en el conocimiento entre preparar y añadir: **vuelve a preparar**
   (el botón se ofrece) y sigue el punto 2.
4. Tras añadir lo aprobado de una ingesta puedes **aprobar más en esa misma
   ingesta** (otra relación, otra entidad nueva o el uso de una existente): la
   pantalla vuelve a ofrecer «Preparar lo aprobado», lo ya añadido no se
   duplica y lo nuevo se apoya en las entidades que esa ingesta creó.
5. Si el acuse dice que algo **no se ha añadido** (`PLAN_APPLIED_SIN_PROYECCION`,
   `PLAN_APPLIED_SIN_ALTAS`, `PLAN_APPLIED_INCOMPLETO` si faltan las dos cosas), la pantalla del plan y la de entidades nuevas dicen
   qué y por qué.
6. Si preparar dice que **no se ha podido comprobar el conocimiento**, no se ha
   preparado nada: vuelve a intentarlo cuando el conocimiento responda.
7. Si un intento de añadir dice que **una relación ya estaba** (la añadió otra
   ingesta), la pantalla dice cuál; recházala en la revisión y vuelve a preparar
   lo demás.
   En ningún caso de los anteriores hace falta avisar a quien administra el
   servicio, salvo que el conocimiento no responda de forma persistente.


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

## #301: el sellado lee el conocimiento que ya existe

**Qué cambia.** `ReviewApplyService.sellar` (visor) hace **UNA lectura del grafo
por sellado** antes de componer el plan: las entidades que nombran las propuestas
aprobadas (sujeto y objeto) y las altas aprobadas, por `entity_id`, con
`cypher.read_entities_for_seal` (workspace en el `MATCH` y el predicado de
VISIBILIDAD del writer: capa juego + la partida del plan, nunca otra). Devuelve
versión, `state_hash` y `written_by_plan_hash`. El motor (`review_plan.
seal_review_plan`, parámetros `observed_entities`, `own_plan_hashes` y
`linked_entities`) sigue siendo puro: recibe lo leído y decide.

**Credencial y modo.** Por el mismo camino de conexión que el APPLY del visor
(`v3_apply._driver_de_lectura`, ajustes `S9K_NEO4J_*`), pero en una **sesión de
LECTURA** (`default_access_mode=READ`): el servidor rechaza cualquier escritura en
ella (medido contra Neo4j 5.26 en la CI). El visor tiene una sola identidad de
Neo4j (deuda RC2-02-V): lo que impide escribir en esta lectura es el modo de
acceso, no la cuenta. No se añade una identidad lectora al visor en este corte.

**Fallo cerrado.** Si la conexión no se abre o la lectura falla, **no se sella**:
`SEAL_GRAPH_UNAVAILABLE` («No se ha podido comprobar el conocimiento que ya
existe…»), sin fila de plan.

**Ámbito, sin oráculo.** Lo que existe en otro workspace o en otra partida no se
devuelve y, además, el visor vuelve a comprobar `workspace` y `partida_id` de
cada fila. Para el sellado eso es «no visible»: el plan, el acuse y lo guardado
salen igual que si no existiera. **Límite:** el writer exige identidad única de
`entity_id` en todo el workspace (`_assert_absent` y la restricción de unicidad),
así que un `CREATE_ENTITY` de algo que existe en OTRA partida del mismo
workspace aborta al añadir. Tras el aborto el visor repite la lectura del
sellado (`_visible_al_preparar`): como el sellado no vería esa entidad, la causa
es `APPLY_REJECTED_YA_EXISTE_FUERA_DE_ALCANCE` («fuera del alcance de esta
ingesta», sin decir dónde), el botón de preparar NO se ofrece y el servidor no
vuelve a sellar mientras no cambie una decisión del plan: sin esto, «vuelve a
preparar» sería un bucle. El remedio dicho es rechazar las propuestas que nombran
esa entidad. Si el grafo no responde a esa comprobación, se elige el lado del
bloqueo (no se promete un remedio sin comprobarlo).

**Límite de tiempo.** La lectura usa el límite que el visor ya declara para leer
el grafo (`S9K_VIEWER_QUERY_TIMEOUT_SECONDS`, 10 s por defecto) como límite de la
transacción, de la conexión y de la espera por conexión. Si vence, es
`SEAL_GRAPH_UNAVAILABLE`.

**Qué hace el sellado con lo leído** (`review_plan._observacion_al_sellar`):

| la entidad | al sellar | resultado |
|---|---|---|
| la corrida la observó al ingerir (ancla `observed`) | cualquiera | **NO se toca**: conserva la versión y el hash de la ingesta, como en `main`. Si el nodo cambió (o desapareció) entre la ingesta y el APPLY, el writer lo detecta (`EXEC_VERSION_MISMATCH`, `EXEC_HASH_MISMATCH`, `EXEC_TARGET_MISSING`) y no se aplica: un hecho extraído contra la v7 no se aplica contra la v9 sin revisión |
| alta o extremo nuevo para la corrida | no visible | como antes: `CREATE_ENTITY` si el alta está aprobada |
| alta o extremo nuevo, escrita por un plan de ESTA corrida (`written_by_plan_hash`) | visible | sin `CREATE_ENTITY`; la arista se ancla en el nodo (N1) |
| alta o extremo nuevo, de OTRO origen, con enlace aprobado en esta corrida | visible | sin `CREATE_ENTITY`; la arista se ancla en el nodo |
| alta o extremo nuevo, de OTRO origen, sin enlace aprobado | visible | sin `CREATE_ENTITY`; alta omitida `ALTA_ALREADY_IN_GRAPH`; arista omitida `PROJECTION_EXISTING_NOT_CONFIRMED` |

**`snapshot_id` y `plan_hash`.** El `snapshot_id` **no cambia** (el de la
corrida): entra en la `idempotency_key` de cada operación, y moverlo con la
lectura haría que el re-sellado de una corrida ya aplicada volviera a crear lo
que ya creó (claves nuevas para las mismas afirmaciones). El `plan_hash` sí
cambia cuando lo leído cambia las operaciones (versión y hash esperados, altas
que no se emiten), porque es un hash de contenido. `plan_id` no cambia. Lo leído
queda guardado con el plan (`sealed_plans.existing_entities_json`) y en el evento
`REVIEW_PLAN_SEALED` (`existing_entities`, `pending_link`). Los planes ya
sellados antes de #301 siguen siendo aplicables tal cual. Observar un grafo sin
nada visible produce el mismo plan que antes.

**Decisión de consentimiento (conservadora, pendiente de confirmar por el
operador).** Aprobar en ESTA corrida el alta de una entidad nueva **no** cuenta
como consentimiento para enlazar con un nodo que creó OTRA corrida. Hace falta
la acción explícita **«Usar la entidad que ya existe»** (capacidad
`enlace_con_entidad_existente`, `POST /panel/operations/enlaces`, rol `admin`,
CSRF, auditoría `ENTITY_LINK_APPROVED` en la cadena de la revisión, invalida el
plan sellado de la corrida, idempotente, sin «enlazar todas» ni revocación).
Sólo acepta entidades que el último plan preparado vio en el grafo con otro
origen y que nombra una propuesta de la corrida visible para quien aprueba
(`ENLACE_DESCONOCIDO` en cualquier otro caso, sin distinguir). **Cómo cambiarla**
si el operador decide lo contrario: en `review_plan._observacion_al_sellar`, la
línea `consentida = origen == ORIGIN_THIS_RUN or enlazada` pasaría a contar
también el alta aprobada (`... or entity_id in altas_aprobadas`); el calibrador
tiene un mutante sobre esa línea que habría que convertir en el nuevo
comportamiento esperado. La pantalla dice, junto al botón y antes de pulsarlo,
que la aprobación no se puede deshacer.

**Refresco de anclas ACOTADO (decisión pendiente de confirmar por el
operador).** Sólo se anclan en lo leído al sellar las entidades que la corrida
NO tenía ancladas: las que creó un APPLY anterior de esta misma corrida (N1) y
las que el operador enlazó expresamente. Lo que la ingesta observó conserva su
versión y su hash, de modo que la deriva entre la ingesta y el APPLY se sigue
detectando exactamente como en `main`. Ampliar el refresco a todo lo observado
evitaría abortos por deriva, pero aplicaría hechos revisados contra otra versión
del nodo sin que nadie lo vea: no se hace sin decisión expresa.

**Concurrencia e idempotencia.** Dos APPLY a la vez que crean la misma entidad:
el servidor para el segundo por unicidad y el executor lo traduce a
`EXEC_TARGET_ALREADY_EXISTS` (al crear o al confirmar), no a «fallo del grafo»;
no queda nada escrito del perdedor y preparar de nuevo lo resuelve. Reintentar
un APPLY ya hecho sigue siendo `PLAN_ALREADY_APPLIED`; re-sellar tras aplicar
saca como no-op (misma clave) lo ya escrito.

**Resultados veraces.** El sellado acusa `PLAN_SEALED_SIN_ENLACE` cuando todo lo
que falta se resuelve con el enlace. El APPLY acusa `PLAN_APPLIED_SIN_PROYECCION`
(relaciones fuera), `PLAN_APPLIED_SIN_ALTAS` (altas aprobadas que no se
crearon) o `PLAN_APPLIED_INCOMPLETO` (las dos cosas: las altas no se callan
porque también falten relaciones), con las notas `APPLY_RELATIONS_NOT_PROJECTED` y
`APPLY_ALTAS_NOT_CREATED`; el evento `REVIEW_PLAN_APPLIED` lleva
`projections_omitted_codes` y `altas_omitted` (`<entity_id>:<código>`); la
pantalla del plan lista cada relación omitida con su motivo y avisa de las
entidades pendientes de enlace (`ENLACES_PENDIENTES`).

**Dónde se mide.** Motor con el doble transaccional y contra Neo4j real
(`data-engine/app/tests/test_rc2_05_relaciones_primera_ingesta.py`, casos
`test_301_*`, `test_h4_*`, `test_h5_*` y `test_neo4j_real_301_*`); visor sin
grafo (`viewer/tests/test_rc2_05_visor_omisiones.py`, `test_301_*`); panel
contra Neo4j real (`viewer/tests/test_panel_apply_desde_la_ui.py`,
`test_rc2_05b_*` y el N10 del alta). Calibrador: los mutantes `#301` de
`scripts/calibracion/mutaciones_rc2_05_relaciones_primera_ingesta.py`.

### Con varios juegos en el mismo despliegue (M-1)

Un despliegue y un Neo4j pueden albergar varios juegos (`docs/v3/66`). Lo de
arriba se aplica dentro del juego de la corrida, y solo dentro de él:

- **La lectura del sellado es la del juego de la corrida.** El servidor saca
  ese juego del trabajo, no del juego por defecto ni del juego activo de quien
  pulsa. Si lo aprobado declara otro juego, no se lee nada y no se sella
  (`SEAL_OTRO_JUEGO`). Una entidad con el mismo `entity_id` en otro juego no se
  ve al preparar: el plan la crea en el juego propio y el nodo del otro juego no
  se toca.
- **«Usar la entidad que ya existe» no cruza de juego.** Solo se ofrecen y se
  aceptan entidades que el último sellado vio en el juego de la corrida. La
  acción pasa por el mismo esqueleto que sellar y aplicar:
  - la regla N-4 (`JUEGO_NO_DISPONIBLE` si el juego ya no es del despliegue);
  - el alcance del gestor, con la regla de `admin._exigir_alcance_del_gestor`.
    Quien no es administrador y no tiene el juego de la ingesta recibe un 403.
    Hoy la guarda del hueco solo admite al administrador, así que esto es una
    segunda puerta.
- **La escritura sigue el permiso por juego (M-6).** El APPLY entrega al gate
  el juego del plan solo si está en la lista `S9K_WRITER_WORKSPACE`.

Se mide con dos juegos en un Neo4j real
(`test_panel_apply_desde_la_ui.py::test_rc2_05b_varios_juegos_*`) y sin grafo
(`test_rc2_05_visor_omisiones.py::test_301_varios_juegos_*`, que son los
testigos de los mutantes «varios juegos» del calibrador).

## Lo que este corte NO hace, dicho en voz alta

- **No unifica el CLI con la autoridad del visor.** Son dos superficies y se
  declara como deuda en la cabecera de `ingest_cli.py`: el motor no puede leer
  el almacén del visor sin invertir la dirección de dependencia, y eso es un
  carril aparte.
- **No calibra el encadenado de la auditoría**, sólo la presencia del evento y
  que la cadena verifica. Que un evento manipulado ponga roja la verificación
  es una propiedad distinta, y queda declarada como deuda.
