# 58 · Propiedad por apply: qué puede borrar un rollback, y qué no

> **Un rollback sabe exactamente qué creó el apply que revierte, y no borra nada
> más. Y revertir tiene las mismas garantías operacionales que aplicar.**

Bloque 5B. Cierra cuatro defectos medidos por un supervisor independiente sobre
la ruta de operador.

---

## 1 · La propiedad, literal

```
apply X      ->  posee EXACTAMENTE el conjunto PX
rollback X   ->  puede eliminar PX
                 EXCEPTO los elementos compartidos todavia vivos
             ->  NO puede eliminar  P¬X
```

Hasta este bloque el producto no podía **expresar** esa frase: no había ninguna
propiedad del grafo que dijese qué apply había creado qué.

## 2 · La identidad durable de procedencia del apply

`knowledge_v3/writer/apply_identity.py` introduce **`apply_id`**, estampado en
cada nodo de procedencia (`V3Source`, `V3Episode`, `V3Evidence`).

```
apply_id = "apply:" + sha256( workspace | ámbito | snapshot_id | plan_hash )[:32]
```

* **Función del contenido, no de la base.** La misma cadena en cualquier Neo4j,
  antes y después de un restore.
* **`elementId` queda descartado y no se usa en ninguna consulta del camino de
  recuperación.** Lleva el UUID de la base y se regenera al restaurar un dump:
  deja de identificar justo durante una recuperación, que es cuando se usa.
* **El ámbito ausente ≠ `None`.** `None` es la capa juego; la ausencia se
  codifica aparte, para que dos applies de ámbitos distintos no compartan
  `apply_id`. Cuando el equipo 5A termine de estampar `partida_id` aguas
  arriba, dos partidas dejarán de coincidir sin tocar este módulo.

### Es una marca de CREACIÓN, no de uso

`provenance._ensure_node` **reutiliza** un nodo que ya existe y sólo estampa en
el `CREATE`. Por eso un nodo que un apply posterior reutiliza **conserva la
marca de quien lo creó**, y `apply_id` contesta *«quién lo creó»* — que es
exactamente la pregunta que el rollback necesita — en vez de *«quién lo tocó»*.

## 3 · El radio deja de ser la corrida

El `PURGE_PROVENANCE` del barrido llevaba `scope: "run"` y **la lista entera de
fragmentos de la corrida**. Medido: revertir un apply que sólo había creado
**una arista** borró **6 episodios y 6 evidencias que ese apply no creó**, y
dejó la `V3Source` con **1 de 7** episodios. Nada vivo se perdió —la guarda de
cero referencias vivas hizo su trabajo— pero **la fuente dejó de ser
navegable**: se borró P¬X.

Ahora la instrucción lleva `scope: "apply"` y `apply_id`, y **no enumera
fragmentos**: el conjunto candidato se **descubre en el grafo**
(`owned_by_apply_query`). Enumerarlos sería volver a fijar el radio en el
documento, y el documento es justo lo que se equivocaba.

## 4 · Lo que NO se ha relajado

La condición de borrado sigue siendo **cero referencias vivas, DENTRO de la
misma operación atómica que borra**. Contar fuera y borrar después es TOCTOU.
La propiedad se añade **en el mismo `WHERE`**, no en un paso previo:

```cypher
UNWIND $ids AS wanted
MATCH (n:V3Evidence {fragment_id: wanted, workspace: $ws})
WHERE  <ámbito>  AND  n.apply_id = $apply_id  AND  NOT EXISTS { ... }
DETACH DELETE n
```

La propiedad **estrecha** el conjunto candidato; nunca lo amplía.

## 5 · Las cuatro garantías del mando de reversión

`cli_rollback --execute` borraba **sin operador y sin auditoría**: con el
entorno y el workspace correctos pero omitiendo `--operator`, la reversión se
ejecutó de verdad —1 relación, 1 marca y 12 nodos de procedencia borrados— con
`"operator": null` en su propio informe. El mando ni siquiera aceptaba
`--audit-log`.

```
sin --operator                  ->  NO BORRA
sin audit log utilizable        ->  NO BORRA
operacion bloqueada             ->  no rc=0
residuos inesperados            ->  no ROLLED_BACK limpio
```

**No es un gate nuevo.** Son las condiciones que el gate del writer ya exige
para escribir —`GATE_OPERATOR_MISSING`, `GATE_OPERATOR_INVALID`,
`GATE_AUDIT_UNAVAILABLE`, y la misma expresión `gate._OPERATOR_ID`— aplicadas a
la operación que **borra**, que no puede pedir menos que la que escribe. Se
comprueban **antes** de resolver la conexión, leer el secreto y abrir sesión:
fail-closed de verdad es no llegar a tocar el grafo.

La auditoría usa el mismo `AuditRecord` append-only del apply, con
`mode: "ROLLBACK"`. El **intento** se registra antes de tocar nada; el
**desenlace**, después. Un bloqueo también deja rastro: un log que sólo guarda
los éxitos no es auditoría.

## 6 · El censo ve lo que el documento no menciona

Tras un rollback «limpio» (`ROLLED_BACK`, *«No queda nada de esa operación en el
grafo»*, `residues: []`) sobrevivía **una `V3AppliedOperation`**: `S0` real = 1
nodo, no 0. Y no era inofensiva —la marca sigue afirmando «esto ya está
aplicado», así que la relación no se puede reescribir y el grafo queda atascado.

`residues` sólo preguntaba por las `idempotency_key` que el **documento**
nombra. Ahora barre además las **marcas colgantes**: `V3AppliedOperation` sin ni
un nodo ni una arista viva con su clave. No se denuncia toda marca ajena —una
marca de otro apply cuyo conocimiento sigue vivo es legítima—, sólo la que el
grafo desmiente.

*Carencia declarada:* el ámbito de ese barrido es el `workspace`, no la partida,
porque hoy `V3AppliedOperation` no lleva `partida_id` (equipo 5A). Mide de más,
no de menos, que es el lado seguro para un censo que **observa y no borra**.

## 7 · Ningún desenlace se contradice

Se medía `"human": "…NO es una reversion limpia…"` junto a `"clean": true` en el
mismo documento. No era una redacción desafortunada: eran **dos definiciones de
«limpio»**.

Ahora hay una. `RollbackReport.clean` significa *ni residuos ni puntos no
revertidos*, y la prosa se deriva de unos **hechos estructurados**
(`rollback_facts`: `ran`, `deleted_anything`, `clean`, …), en la misma
disciplina que los `hechos` de `exit_codes.describe_outcome` del equipo 5C.
La palabra «limpia» sólo puede aparecer bajo `hechos["clean"] is True`.

## 8 · Desenlaces nuevos y códigos de salida

Nombres acordados con el equipo **5C**, que los dejó previstos en su tabla antes
de que existieran:

| desenlace | cuándo | `rc` |
|---|---|---|
| `NO_OPERATOR` | se pidió borrar sin `--operator`, o con forma no admisible | `1` |
| `NO_AUDIT` | sin registro de auditoría utilizable | `1` |
| `UNEXPECTED_RESIDUE` | corrió y quedaron residuos o puntos no revertidos | `1` |

**No se toca `exit_codes`**: `ROLLBACK_OUTCOMES_OK` es lista blanca y falla
cerrado, así que un desenlace nuevo sale `!= 0` por omisión. Se comprueba en las
pruebas en vez de darlo por supuesto. `INCOMPLETE` se conserva como alias
histórico del `code` del acta (`CLI_ROLLBACK_INCOMPLETE`), que no cambia.

## 9 · Cómo se midió

Contra **Neo4j real**, con censo completo antes y después y **huella del
contenido sin `elementId`**
(`tests/test_knowledge_v3_equipo5b_propiedad_rollback_neo4j_real.py`).

* **Dos applies distintos sobre la misma fuente.** El apply 1 crea la fuente, 3
  episodios y 3 fragmentos; el apply 2 vuelve sobre la **misma** fuente y añade
  1 episodio y 1 fragmento, reutilizando la fuente. Revertir el segundo borra
  `fr-4` y `ep-4` **y nada más**: la fuente sigue con sus 3 episodios.
* **Ningún conjunto vacío pasa por bueno.** Cada aserto sobre un conjunto va
  precedido de la comprobación de que no está vacío: `[] == []` demuestra
  cualquier cosa.
* **Controles negativos calibrados.** Dos mutaciones sobre el producto, cada una
  verificada en rojo y revertida:
  * la propiedad deja de acotar (`ownership_clause` devuelve `true`) → la prueba
    de propiedad falla con `['fr-1','fr-2','fr-3','fr-4'] == ['fr-4']`;
  * el censo deja de mirar las marcas colgantes → la prueba del censo falla.

## 10 · Deshacer desde el panel (G-1): dependientes, atomicidad y concurrencia

El panel (`v3_apply.ReviewApplyService.revertir`) llama a
`cli_rollback.ejecutar_reversion(..., comprobar_dependientes=True)`. Ese camino
añade tres cosas que el mando de consola no tiene:

* **Dependientes = toda arista ajena.** `cli_rollback.dependientes` lista, para
  cada entidad que se borraría, toda arista que la toque y que NO sea de este
  apply (`r.idempotency_key` fuera de las claves del documento), y toda
  afirmación de otro apply que la nombre. No hay excepciones por el otro
  extremo: una relación de B entre dos entidades de A es un dependiente. Las
  relaciones son aristas sueltas, no afirmaciones.
* **Comprobar y borrar en UNA transacción de escritura.** Se abre
  `session.begin_transaction()`; dentro, primero se toma el cerrojo de escritura
  de cada entidad que se borraría (`bloquear_entidades`: un `SET`/`REMOVE` de una
  propiedad auxiliar, el nodo queda igual), después se buscan los dependientes y,
  solo si no hay ninguno, se ejecuta la reversión y se confirma. Si aparece una
  referencia viva, la transacción se aborta entera. Crear una arista exige el
  cerrojo de sus dos extremos, así que un apply concurrente que cuelgue algo de
  esas entidades espera y, si la reversión las borra, falla en vez de dejar una
  arista huérfana.
* **Exclusión por juego en el almacén del panel.** Una afirmación nueva puede
  nombrar una entidad solo por propiedad (sin arista), y eso no toma su
  cerrojo. Para esa ventana, `claim_for_apply` no reserva un plan si en el mismo
  workspace hay uno `rolling_back`, y `claim_for_rollback` no reserva si hay uno
  `applying`; las dos comprobaciones van en la misma transacción `IMMEDIATE`
  que la reserva (`PLAN_APPLY_WAITS_ROLLBACK` / `ROLLBACK_WAITS_APPLY`).

**Fallos a mitad.** Si algo falla antes de confirmar, Neo4j deshace la
transacción: el acta dice `borrado_incierto: false` y el plan vuelve a su estado.
Si falla al confirmar (se envió y no hubo respuesta), no se sabe: `ERROR` con
`borrado_incierto: true`, el plan pasa a `rollback_incomplete` y la pantalla dice
que no se sabe cuánto se borró. En los dos casos la auditoría del writer recibe
el desenlace `ERROR` con la fase; no se queda en `ATTEMPTED`.

**Vivo = latido, no reloj.** Una reserva (`applying`, `rolling_back`) lleva
`latido_at`. Mientras el proceso trabaja en ella, un hilo aparte la renueva cada
`LATIDO_S` (10 s), también mientras espera a Neo4j (`v3_apply._Latido`). Está
VIVA si su latido tiene menos de `LATIDO_VIVO_S` (3 latidos).

* La exclusión por juego solo cuenta reservas vivas. Un `applying` huérfano no
  bloquea el deshacer de OTROS planes del juego; el suyo propio sigue sin poder
  deshacerse y la pantalla lo dice (`ROLLBACK_PLAN_APPLY_ORPHANED`). «Vuelve en un
  momento» solo se dice con una reserva viva.
* Un `rolling_back` se da por interrumpido cuando su latido caduca
  (`liberar_reversiones_huerfanas`), no por lo que lleve desde que empezó: una
  reversión lenta que sigue latiendo no se libera nunca. Pasa a
  `rollback_incomplete` con borrado incierto. Se comprueba al abrir la pantalla
  de deshacer y, dentro de la misma transacción, al reservar un apply del juego.
* La transacción de Neo4j de la reversión tiene tope
  (`S9K_ROLLBACK_TX_TIMEOUT_S`, 600 s por defecto): una colgada termina sin
  borrar nada y deja de latir.

**El desenlace no pisa a otro.** `claim_for_rollback` da un token de reserva y
`record_rollback_result` escribe solo `WHERE state='rolling_back' AND
reserva_token=?`. Si la reserva se liberó y la tomó otro intento, el estado no
se toca; el desenlace real de Neo4j va a la cadena
(`REVIEW_PLAN_ROLLBACK_RESULT_AFTER_RELEASE`) y la pantalla dice
`ROLLBACK_RESULT_AFTER_RELEASE`. El apply no lo necesita: un `applying` no lo
libera nadie (es G-2), y su desenlace ya se escribe con `AND state='applying'`.

**Cerrojo, medido.** `test_g1_deshacer_neo4j_real.py::test_el_cerrojo_hace_esperar_a_una_arista_ajena_concurrente`
ejerce `ejecutar_reversion` (el camino del panel) contra Neo4j real y, desde
otra sesión, intenta crear una arista ajena hacia una entidad de A justo entre
la consulta de dependientes y el borrado. Con el cerrojo, esa escritura espera
hasta que la reversión confirma y después falla: su autor se entera y el grafo
vuelve a S0. Sin el cerrojo, la consulta de dependientes solo lee: la arista se
confirma y el `DETACH DELETE` se la lleva sin decirlo. Por eso la prueba se
pone roja con el mutante M20 del calibrador, que quita el cerrojo. La versión
anterior de la prueba tomaba el cerrojo por su cuenta (`bloquear_entidades`
directamente), y M20 no la alcanzaba.

**Límite declarado de la exclusión.** Un `applying` huérfano (un apply cuyo
proceso murió) NO se libera solo: es el comportamiento previo del apply
(`PLAN_APPLY_IN_FLIGHT`, «no se reintenta a ciegas», porque puede haber escrito).
Resolverlo es trabajo del operador (G-2).

**Límite declarado.** El mando de consola (`--execute`) sigue confirmando
instrucción a instrucción y no comprueba dependientes; un fallo en él se declara
siempre `borrado_incierto: true`. Es una herramienta de operador, no del panel.
