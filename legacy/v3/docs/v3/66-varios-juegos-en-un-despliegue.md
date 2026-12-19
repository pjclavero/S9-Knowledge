# Varios juegos en un despliegue (paquete M-1, con M-2…M-6)

Estado: implementado en la rama `fix/m1-varios-juegos`.

## La decisión de producto (no se rediseña aquí)

Un despliegue, una raíz de bóvedas y **un único Neo4j** albergan **varios
juegos**. Cada juego es un `workspace` aislado por propiedad, con unicidad
`(workspace, entity_id)`. Un usuario tiene acceso **por juego** y trabaja con
**un juego activo** a la vez, igual que con una mesa (partida) activa.

Fuentes: `docs/archivados/00-vision.md` («Multi-bóveda»), docx de
especificación §2/§4/§7/§8/§10, `docs/current/USERS_CHARACTERS_DESIGN.md` §4-§5,
`49-multipartida-diseno.md` §0-§2.6, §7 y §13, `docs/89` §2, `docs/90` §3. La
frase de `65` «el modelo usuario → varios workspaces sigue diferido» describía
el límite de aquel corte, no una decisión de alcance.

## Qué impedía tener dos juegos, y qué se ha hecho

| Pieza | Antes | Ahora |
|---|---|---|
| `authz/autoridad_workspace.resolver` | con dos perfiles, `WORKSPACE_AUTHORITY_MULTIPLE_PROFILES` y todo el producto fallaba cerrado | devuelve el **conjunto** de juegos (`Autoridad.juegos`); `valor` pasa a ser el **juego por defecto** |
| `authz/existencia.workspace_canonico()` | «el único workspace del despliegue» | sustituido por `juegos_del_despliegue()`, `juego_por_defecto()` y `es_juego_del_despliegue(ws)` |
| `ViewerContext.allowed_workspaces` | el workspace del despliegue, el mismo para todos | el **juego activo** del usuario (`authz/juegos.py`); sigue teniendo un elemento |
| Permiso de aplicar | un solo `S9K_WRITER_WORKSPACE` | `S9K_WRITER_WORKSPACE` admite una **lista** separada por comas, o `*` (todos los de la bóveda); el gate recibe el juego del plan |
| Alta de juego (`/admin/juegos`) | un segundo juego se rechazaba | se admite; se rechaza repetir el identificador de otro juego |

## Las reglas, enteras

### 1. Qué es un juego, y la regla N-4

**Una sola regla para todo el producto**, en `viewer/app/boveda_juegos.py`
(solo biblioteca estándar, para que el worker la cargue por ruta):

* **Carpeta de juego** (`es_carpeta_de_juego`, `carpetas_de_juego`): carpeta
  de primer nivel de la raíz de bóvedas que no empieza por `_` (la plantilla,
  `docs/89` §2, o una copia como `_copia/`) ni por `.`, y que no es un enlace
  simbólico.
* **Declaración** (`workspace_de_carpeta`, `declaraciones`). **Un juego es su
  carpeta** (`docs/89` §2-§3: `rol/<juego>/` es el workspace; el contrato no
  exige perfil):
  * **sin** `perfil-operador.json`: el juego es el **nombre de la carpeta**, tal
    cual, si es un identificador válido (`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`:
    el patrón de `_common-v3.schema.json#/$defs/workspace` acotado a 64, lo que
    admiten las rutas de revisión). **No se normaliza** (ni mayúsculas, ni
    espacios, ni acentos): normalizar podría hacer de dos carpetas el mismo
    juego sin que nadie lo decidiera. Un nombre no válido no declara juego y el
    catálogo lo rechaza con su motivo. El árbol real del operador (sin
    `_plantilla` ni `sesiones` todavía) funciona tal cual;
  * **con** perfil, **manda el perfil**, como antes: declara si se lee como JSON
    y trae un `workspace` de texto, sea o no un perfil completo para el motor.
    Un perfil roto **no** cae al nombre de la carpeta: no declara nada. Un
    perfil que es un enlace simbólico se **lee** (como antes de M-1); escribir
    a través de él lo rechaza el escritor con un error explícito (política
    H-06/H-08), no con un «no existe».
* **N-4 — juego repetido** (`repetidos`, `carpeta_del_juego`): un juego que
  declaran dos o más carpetas de juego (por perfil o por nombre: `l5r/` sin
  perfil y otra carpeta cuyo perfil declara `l5r` lo repiten) queda **fuera**
  y ninguna de las dos se usa hasta que quede una sola. Los demás juegos siguen funcionando. Si no
  queda ninguno, el código es `WORKSPACE_AUTHORITY_MULTIPLE_PROFILES` (cambia
  de significado) y se falla cerrado.

**Ningún consumidor tiene su propio bucle** sobre la raíz de bóvedas: todos
preguntan a esa regla. Estos son todos los sitios que enumeran carpetas de la
bóveda, leen `perfil-operador.json` o deciden qué es un juego:

| Consumidor | Qué hacía (antes de esta revisión) | Qué hace ahora | Prueba |
|---|---|---|---|
| Autoridad de workspace (`authz/autoridad_workspace.py`: `_declaraciones_por_carpeta`, `juegos_duplicados_de_perfil`) | lista de carpetas con la regla, pero lectura de perfiles y recuento de duplicados en un bucle propio | `boveda_juegos.declaraciones` y `boveda_juegos.repetidos`; sin bóveda, el único perfil del directorio de fuentes | `test_autoridad*` |
| Catálogo de fuentes (`sources_catalog.listar_fuentes_boveda`, `_perfiles_por_juego`) | tomaba **toda** carpeta del montaje como juego: `_copia/compartido/x.md` con un perfil que declara A se ofrecía en A | solo las carpetas de `boveda_juegos.carpetas_de_juego`; el recorrido no entra en las demás (salvo `_plantilla/`, que sigue con `RUTA_RESERVADA` fichero a fichero) y cada una sale como rechazo `CARPETA_QUE_NO_ES_DE_JUEGO`; repetidos con `JUEGO_REPETIDO` | `test_catalogo*` |
| Clasificación de rutas (`vault_scope.clasificar`) | función pura sobre la ruta, no decide qué es un juego | igual: solo recibe rutas de carpetas que el catálogo ya decidió que son de juego | (barrido de `docs/90`) |
| Pantalla de juegos y alta (`glosario_juego.listar_juegos`, `carpetas_con_perfil`, `_declaraciones_de_otras`, `_marcar_repetidos`) | dos bucles propios (uno con el filtro, otro con cualquier carpeta) | `boveda_juegos.carpetas_de_juego` (estricto: una raíz ilegible es «bóveda no disponible»), `declaraciones` y `repetidos` | `test_pantalla_de_juegos_y_alta` |
| Etiquetas y su escritor (`presentacion_etiquetas._buscar_carpeta`, que usan `vault_writer` y `/admin/partidas/label`) | recorría **todas** las carpetas y se quedaba con la **primera** que declarase el juego: con `_copia/` delante, el nombre se escribía en la copia | `boveda_juegos.carpeta_del_juego`: la única carpeta de juego que lo declara, o ninguna si está repetido; las lecturas pasan por la memoria de la petición | `test_etiquetas_y_escritor_de_etiquetas` |
| Health (`health/checks._sondear_boveda`) | bucle propio que excluía ocultas y enlaces pero no `_` | `boveda_juegos.carpetas_de_juego` | `test_health` |
| Preflight (`deploy/scripts/preflight_ensayo_rc.py`) | usa la autoridad con el catálogo inyectado | igual, y por tanto la misma regla | `test_preflight` |
| Sellar y aplicar (`chassis_operations._accion`) | `juegos.admite_sellar_y_aplicar` → autoridad | igual | `test_m1_sellado_juego_no_disponible.py` |
| Worker (`jobs/handlers/ingest_v3._revalidar_juego`) | solo comprobaba repetidos si **su** entorno tenía `S9K_VAULT_ROOT` (en un despliegue estándar no la tiene) | revalida **siempre**: con perfil, el juego lo da el perfil y la raíz se deriva de su ruta; **sin perfil**, el juego es el nombre de la carpeta de la fuente bajo la raíz DECLARADA (`S9K_VAULT_ROOT`); ver §8 | `test_m1_revalidacion_del_juego.py` |

**Carpetas sin perfil en cada consumidor.** Todos usan `workspace_de_carpeta`
(vía `declaraciones`), así que ninguno exige el perfil: la autoridad cuenta el
juego, el catálogo ofrece sus fuentes con `perfil=None` (el trabajo viaja sin
`profile_path`), la pantalla de juegos la muestra «sin dar de alta» con su
juego ya reconocido, las etiquetas resuelven la carpeta (sin perfil no hay
nombre humano: se pinta el identificador) y el health ya la diagnosticaba.
**Lo que escribe** (alta de `/admin/juegos`, `vault_writer`, escritor de
etiquetas) sigue igual: escribe el perfil y, con un montaje de solo lectura,
responde con su error de siempre sin romper la lectura. Para «¿es el primer
juego de la instalación?» (identificador fijo del alta) solo cuentan los
juegos con perfil (`glosario_juego.dados_de_alta`). Pruebas:
`test_m1_n4_regla_unica.py` (§8, carpetas sin perfil) y
`test_m1_revalidacion_del_juego.py`.

Las pruebas por propiedad están en `viewer/tests/test_m1_n4_regla_unica.py`:
los mismos cinco casos (`_copia/` con perfil y fuente, carpeta oculta, enlace
simbólico, juego repetido y el control) para cada consumidor, mirando lo que
cada uno **ofrece**. Lo que el worker **ingiere** se mira con los mismos casos
en `data-engine/app/tests/test_m1_revalidacion_del_juego.py`.

### 2. Juego por defecto

* Es el que nombra `S9K_DEFAULT_WORKSPACE` si es uno de los juegos. Sirve para
  elegir el juego activo y para saber, en el paso de uno a varios juegos, con
  qué juego trabajaban los usuarios que ya existían (§3).
* Con varios juegos y un ajuste que no nombra ninguno, se abre el primero por
  orden y se reporta `WORKSPACE_AUTHORITY_DIVERGENT` sin denegar, **pero ese
  juego no lo ha declarado nadie y no se usa para conceder nada**.
* Con un solo juego, todo es exactamente como en `65`.

### 3. Acceso por juego (M-2)

Tabla nueva en `auth.db` (esquema v5): `workspace_access(user_id, workspace,
enabled, granted_by, granted_at)`, única por `(user_id, workspace)`. Los pasos
de la v5 se aplican según **existan o no** sus objetos (`workspace_access`,
`sessions.active_workspace`), no por el número de versión: así una base que
otro cambio haya sellado ya en una versión posterior (la v6 del narrador, PR
#308) los recibe igual, en cualquier orden de fusión. **Sin
`role_in_workspace`:** el rol se concede por partida (R-2), y tenerlo en dos
sitios sería tener dos respuestas a la misma pregunta.

Quién tiene acceso a un juego (`authz/juegos.juegos_accesibles`), tal como lo
fija `docs/current/USERS_CHARACTERS_DESIGN.md` §4: **los juegos del despliegue
∩ los juegos concedidos** (`enabled = 1`).

1. Un juego que no es del despliegue no lo tiene nadie, y una concesión de un
   juego que ya no existe no da ni quita nada.
2. `admin`: todos (docs/v3/65, `admin_full`).
3. **Con varios juegos, solo lo concedido.** Una partida no da su juego por sí
   sola: la concesión de partida deja escrita la del juego (abajo), y es esa
   fila la que cuenta. Un usuario dado de alta solo para B no ve el lore de A.
4. **Con un solo juego, todo usuario lo tiene salvo retirada expresa.** Así un
   despliegue de un solo juego se comporta igual que antes de M-1, y no
   necesita ninguna fila.

**El paso de uno a varios juegos no quita nada a nadie.** Con un juego nadie
necesitaba fila; con varios solo cuenta la fila. La primera vez que hay
varios juegos se deja escrito ese **momento** (`auth/db.marcar_varios_juegos`,
en `install_state`), esté o no declarado el juego por defecto. Cuando el juego
por defecto está declarado, se escribe una concesión de ese juego para cada
usuario **creado antes de ese momento** que no tenía ninguna fila de él
(`authz/juegos.asegurar_acceso_heredado` →
`auth/db.sembrar_acceso_heredado`):

* en **una** transacción, con un evento `WORKSPACE_ACCESS_GRANTED` por usuario
  (firmado como acceso heredado) y un sello en `install_state`;
* **idempotente**: con el sello puesto no vuelve a hacer nada, y dos procesos a
  la vez no duplican ni filas ni auditoría;
* **respeta una retirada expresa** de ese juego (no la reescribe);
* incluye a los administradores que ya existían, para que conserven el juego
  si dejan de serlo;
* no confirma nunca una transacción abierta de quien la llama.

Por qué el momento y no «quien no tiene fila de ningún juego»: con el ajuste
sin declarar, la administración puede crear un jugador y, antes de darle nada,
dejarlo sin filas; o dar B a alguien que ya existía. Mirar las filas daría A al
primero y se la quitaría al segundo. El momento separa exactamente a quien ya
trabajaba con el juego de la instalación de quien llegó cuando ya había
varios: un usuario dado de alta solo para B no recibe A aunque el juego por
defecto se declare después.

Ocurre en la primera petición autenticada con varios juegos y, por si acaso,
justo antes de crear un usuario (web o consola, también el primer
administrador por consola).

Si con varios juegos el ajuste no nombra ninguno, **no se adivina** cuál era
el juego de la instalación: no se escribe nada, los usuarios que ya existían
no ven nada, y la administración lo ve avisado («Los usuarios que ya existían
no tienen ningún juego») en Juegos, Usuarios, la ficha de cada usuario y
Partidas, hasta que lo declare. El aviso desaparece cuando el acceso heredado
queda escrito.

Conceder una partida exige tener su juego: `/admin/partidas/grant` lo deja
escrito como concesión de juego (auditada) si no había fila, y se niega con un
mensaje claro si el juego se le había retirado.

Pantalla: en la ficha de cada usuario (`/admin/users/{id}`), la tabla «Juegos»
dice si tiene acceso y por qué, con «Dar acceso al juego» y «Retirar el juego»
(`POST /admin/users/{id}/juegos`, auditado como `WORKSPACE_ACCESS_GRANTED` /
`WORKSPACE_ACCESS_REVOKED`).

Un gestor de accesos que **no** es administrador (capacidad
`can_manage_access`) no puede darse juegos ni partidas a sí mismo, ni dar o
retirar a otros un juego al que él no tiene acceso.

### 4. Juego activo y su selector (M-3)

* `sessions.active_workspace` (v5). El juego activo es el elegido si sigue
  teniendo acceso; si no, el juego por defecto si lo tiene; si no, el primero
  de los suyos; si no tiene ninguno, **no hay ámbito** y todo falla cerrado
  (409 o vacío).
* Se re-verifica **en cada petición**: retirar un juego surte efecto en la
  siguiente petición. La partida activa se re-verifica en el juego activo.
* `POST /juego/select` (auditado `WORKSPACE_SELECTED`) solo acepta un juego que
  la misma autoridad que pinta el selector dice que el usuario tiene. Cambiar
  de juego **limpia la partida activa**.
* El selector («Juego») aparece en la barra superior solo si el usuario tiene
  más de un juego. El selector de partida solo ofrece partidas del juego
  activo.
* El administrador conserva `?workspace=` como selector (docs/v3/65): ve todo.

### 5. Pantallas que asumían un juego (M-4)

Todas las lecturas que filtran por `allowed_workspaces` (proveedor de grafo
filtrado, `/api/*`, `/graph`, `/entity`, revisión V3, panel de revisión,
trabajos, resultado y procedencia, etiquetas de presentación) quedan aisladas
por juego sin tocar ninguna política de visibilidad. Las que tomaban el valor
de `S9K_DEFAULT_WORKSPACE` cuando la petición no pedía uno (`/`, `/reviews`,
el panel de entidades, `/resultado/…`) toman, **solo con varios juegos**, el
juego activo; con uno, el mismo valor que antes. `/admin/partidas` trabaja con
el juego activo del administrador. Los nombres humanos de juegos solo se
pintan para los juegos a los que se tiene acceso.

El aviso de divergencia de configuración nombra, con varios juegos, todos los
juegos de la instalación: por eso **solo lo ve la administración**; un revisor
del juego A no recibe los identificadores de los demás.

### 6. Alta de varios juegos (M-5)

* Se admite un segundo juego y los siguientes. El cerrojo global del alta se
  conserva: dos altas simultáneas con el mismo identificador no pasan las dos.
* El primer juego de la instalación usa el identificador que declara el
  despliegue; el segundo y siguientes, uno propio que hay que confirmar.
* Se rechaza un identificador que ya declara otra carpeta, y también el alta
  mientras alguna carpeta de juego tenga un perfil que no se puede leer: no se
  sabe qué juego declara y podría ser el mismo.
* No crea carpetas: la carpeta tiene que existir ya en la bóveda.

### 7. Permiso de aplicar por juego (M-6)

* `S9K_WRITER_WORKSPACE` admite **uno o varios** identificadores de juego
  separados por comas, sin espacios. El identificador de juego no admite comas
  (`_common-v3.schema.json#/$defs/workspace`), así que la lista no es ambigua y
  un valor sin comas es exactamente lo de siempre.
* `permiso_de_aplicar(juego)`: `S9K_ALLOW_REAL_INGEST` vale exactamente `1` y
  el juego es **exactamente** uno de la lista (no se recortan espacios). Si
  falta, la pantalla dice que hay que **añadir** ese juego a la lista.
* `S9K_WRITER_WORKSPACE=*` (el valor **entero**) = cualquier juego reconocido en
  la bóveda en ese momento: los de la regla del §1, sin los repetidos (N-4). Un
  juego nuevo queda habilitado al crear su carpeta. Un workspace que no es un
  juego de la bóveda no se escribe; sin `S9K_VAULT_ROOT`, o si no se puede leer,
  no se escribe en ninguno. `*` dentro de una lista no significa nada.
* El gate del writer **no se toca**. El visor le entrega
  `S9K_WRITER_WORKSPACE = <juego del plan>` **solo si** ese juego está
  habilitado; si no, el gate recibe la declaración tal cual y la rechaza
  (`GATE_WORKSPACE_DECLARATION_MISMATCH`). La CLI sigue igual.
* Se documenta en `deploy/config/viewer.env.example` y `viewer/.env.example`.
* Con árbol de bóvedas, el sellado y el aplicar exigen además que el juego del
  plan sea un juego del despliegue (`JUEGO_NO_DISPONIBLE`).

### 8. Worker y ingesta

* El worker revalida el juego del trabajo antes de ingerir, **siempre**, tenga
  o no `S9K_VAULT_ROOT` en su entorno (en un despliegue estándar no la tiene).
  Usa la misma regla que el visor (`boveda_juegos`, cargada por ruta):
  * el perfil tiene que declarar exactamente ese juego;
  * bóveda plana (la fuente está junto al perfil): un solo perfil, no hay
    carpetas que puedan repetir juego;
  * árbol de bóvedas (cualquier otro caso): **el juego lo da el perfil**. Su
    carpeta tiene que ser una carpeta de juego y su juego no puede estar
    repetido en la raíz, que se deriva de la ruta del perfil. Dónde esté la
    fuente no decide el juego, decide su visibilidad: una fuente que la tabla
    de la bóveda no clasifica (por ejemplo, fuera de la carpeta del juego) se
    ingiere como `secret` (P4), no se rechaza;
  * si no se puede decidir (la regla no se puede cargar), falla cerrado con
    `JUEGO_NO_DISPONIBLE` y lo deja escrito en el log.
  * **sin perfil** (carpeta de juego sin perfil): el trabajo llega sin
    `profile_path`. La raíz ya no se puede derivar del perfil: se usa la
    **declarada** (`S9K_VAULT_ROOT`, que por eso va en la plantilla
    `deploy/config/worker.env.example`). La fuente tiene que colgar de una
    carpeta de juego (ni `_plantilla` ni ocultas ni enlaces) que siga sin
    perfil, cuyo nombre sea el juego del trabajo y que no esté repetido;
    si no, o si falta la raíz, `JUEGO_NO_DISPONIBLE`. El motor recibe el
    perfil neutro `boveda_juegos.perfil_por_defecto(juego)`: la misma
    plantilla que escribe el alta (tipos, predicados, prioridades), sin alias,
    facciones ni ningún dato de juego. La visibilidad sigue saliendo de la
    ruta, contra la raíz declarada, fail-closed (`secret` si no se puede
    clasificar);
* Un perfil que no declara ningún juego no se adelanta: lo rechaza el motor con
  su código de siempre (`SOURCE_PACKAGE_INVALID`), y el worker lo anota.
* La CLI de medios (`cli/media_jobs.py`) ya no mete el material en «leyenda»
  en silencio: sin `--workspace` ni `S9K_MEDIA_DEFAULT_WORKSPACE` se niega.
* Las rutas de estado del worker (cola de trabajos, almacén de revisión) son
  de la instalación y cada registro lleva su juego: no suponen un solo juego.

## Lo ya escrito no cambia de identidad

No hay migración del grafo: la identidad de lo escrito es `(workspace,
entity_id)` y no se toca. La prueba con Neo4j real escribe un juego, luego el
otro, y comprueba que identificador, versión y huella del primero no cambian.

## Decisiones que la documentación previa no tomaba

1. **N-4:** dos carpetas con el mismo juego → ninguna se usa hasta que quede
   una sola, con error claro en la pantalla de juegos.
2. **Usuarios que ya existían al pasar a varios juegos:** conservan, por
   escrito y auditado, el juego de la instalación (el juego por defecto
   declarado) y **no** reciben el nuevo: el administrador lo concede desde su
   ficha. Es la forma de cumplir USR §4 (solo cuenta lo concedido) sin quitarle
   a nadie lo que ya tenía.
3. **Varios juegos y un ajuste que no nombra ninguno:** no se escribe nada ni
   se adivina, y la administración lo ve avisado.
4. **Perfil ilegible en otra carpeta de juego:** cierra el alta hasta que se
   corrija.
5. **Base de autenticación existente pero ilegible:** el cálculo de juegos
   falla cerrado.

## Pruebas

* Unidad e integración con la app real: `viewer/tests/test_m1_varios_juegos.py`.
* N-4 por propiedad en cada consumidor: `viewer/tests/test_m1_n4_regla_unica.py`.
* Neo4j real (ingesta y apply en dos juegos, permiso por juego con el gate
  real, identidad estable, aislamiento de lectura):
  `viewer/tests/test_m1_varios_juegos_neo4j.py`, en «Authz integration (Neo4j
  efímero)».
* Alta del segundo juego y N-4 en la pantalla: `test_p3_juegos_y_glosario.py`.
* Sellar y aplicar un juego que no está: `test_m1_sellado_juego_no_disponible.py`.
* Worker, sin `S9K_VAULT_ROOT` en su entorno:
  `data-engine/app/tests/test_m1_revalidacion_del_juego.py`.
* Calibración: `scripts/calibracion/mutaciones_m1_varios_juegos.py`.

## Fuera de este paquete

* Rol por partida (R-2) y `can_view_narrator` (R-1).
* Prueba E2E con navegador sobre una instalación viva.
* Gobernar la lista de juegos con escritura desde la web (P7).
