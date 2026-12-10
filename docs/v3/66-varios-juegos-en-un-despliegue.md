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
| Permiso de aplicar | un solo `S9K_WRITER_WORKSPACE` | `S9K_WRITER_WORKSPACE` admite una **lista** separada por comas; el gate recibe el juego del plan |
| Alta de juego (`/admin/juegos`) | un segundo juego se rechazaba | se admite; se rechaza repetir el identificador de otro juego |

## Las reglas, enteras

### 1. Qué es un juego, y la regla N-4

**Una sola regla para todo el producto**, en `viewer/app/boveda_juegos.py`. La
usan la autoridad de workspace, el catálogo de fuentes, la pantalla de juegos y
el worker de ingesta (que la carga por ruta):

* **Carpeta de juego:** carpeta de primer nivel de la raíz de bóvedas que no
  empieza por `_` (la plantilla, `docs/89` §2) ni por `.`, y que no es un
  enlace simbólico.
* **Declaración:** su `perfil-operador.json`, si es un fichero normal, se lee
  como JSON y trae un `workspace` de texto. Cuenta cualquier perfil que
  declare un juego, sea o no un perfil completo para el motor.
* **N-4 — dos carpetas que declaran el mismo juego:** ese juego queda **fuera**
  y ninguna de las dos se usa: la autoridad no lo cuenta, el catálogo de
  fuentes rechaza su material (`JUEGO_REPETIDO`), su glosario no se edita, no
  se sella ni se aplica (`JUEGO_NO_DISPONIBLE`) y el worker no lo ingiere
  aunque ya estuviera en la cola. La pantalla de juegos lo dice con un error
  claro. Los demás juegos siguen funcionando. Si no queda ninguno, el código es
  `WORKSPACE_AUTHORITY_MULTIPLE_PROFILES` (cambia de significado) y se falla
  cerrado.

### 2. Juego por defecto

* Es el que nombra `S9K_DEFAULT_WORKSPACE` si es uno de los juegos.
* Con varios juegos y un ajuste que no nombra ninguno, se abre el primero por
  orden y se reporta `WORKSPACE_AUTHORITY_DIVERGENT` sin denegar, **pero ese
  juego no lo ha declarado nadie y no se concede a nadie de forma implícita**.
  La administración lo ve avisado («Ningún juego es el juego por defecto») en
  Juegos, Usuarios, la ficha de cada usuario y Partidas.
* Con un solo juego, todo es exactamente como en `65`.

### 3. Acceso por juego (M-2)

Tabla nueva en `auth.db` (esquema v5): `workspace_access(user_id, workspace,
enabled, granted_by, granted_at)`, única por `(user_id, workspace)`. **Sin
`role_in_workspace`:** el rol se concede por partida (R-2), y tenerlo en dos
sitios sería tener dos respuestas a la misma pregunta.

Quién tiene acceso a un juego (`authz/juegos.juegos_accesibles`):

1. Un juego que no es del despliegue no lo tiene nadie. Una concesión (fila o
   partida) de un juego que ya no existe no da ni quita nada.
2. `admin`: todos (docs/v3/65, `admin_full`).
3. Si hay fila para (usuario, juego): lo que diga `enabled`. **Una retirada
   explícita de ese juego gana a todo lo demás.**
4. Si no hay fila y tiene una partida concedida en ese juego: sí.
5. **El juego por defecto, para todo usuario, salvo retirada expresa de ese
   mismo juego** (y solo si está declarado, ver §2). Dar a alguien un segundo
   juego, o una partida de otro juego, **no le quita el primero**. Así un
   despliegue de un solo juego se comporta igual que antes de M-1.

Para dejar a alguien solo con un juego que no es el de por defecto, se le
retira el de por defecto.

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
* El gate del writer **no se toca**. El visor le entrega
  `S9K_WRITER_WORKSPACE = <juego del plan>` **solo si** ese juego está
  habilitado; si no, el gate recibe la declaración tal cual y la rechaza
  (`GATE_WORKSPACE_DECLARATION_MISMATCH`). La CLI sigue igual.
* Se documenta en `deploy/config/viewer.env.example` y `viewer/.env.example`.
* Con árbol de bóvedas, el sellado y el aplicar exigen además que el juego del
  plan sea un juego del despliegue (`JUEGO_NO_DISPONIBLE`).

### 8. Worker y ingesta

* El worker revalida el juego del trabajo antes de ingerir: el perfil tiene que
  declarar exactamente ese juego y, si el worker conoce la raíz de bóvedas
  (`S9K_VAULT_ROOT` en su entorno), ese juego no puede estar repetido (N-4).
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
2. **Usuarios que ya existían al dar de alta un segundo juego:** conservan el
   juego por defecto salvo retirada expresa y **no** reciben el nuevo: el
   administrador lo concede desde su ficha.
3. **Varios juegos y un ajuste que no nombra ninguno:** nadie recibe un juego
   implícito, y la administración lo ve avisado.
4. **Perfil ilegible en otra carpeta de juego:** cierra el alta hasta que se
   corrija.
5. **Base de autenticación existente pero ilegible:** el cálculo de juegos
   falla cerrado.

## Pruebas

* Unidad e integración con la app real: `viewer/tests/test_m1_varios_juegos.py`.
* Neo4j real (ingesta y apply en dos juegos, permiso por juego con el gate
  real, identidad estable, aislamiento de lectura):
  `viewer/tests/test_m1_varios_juegos_neo4j.py`, en «Authz integration (Neo4j
  efímero)».
* Alta del segundo juego y N-4 en la pantalla: `test_p3_juegos_y_glosario.py`.
* Worker: `data-engine/app/tests/test_m1_revalidacion_del_juego.py`.
* Calibración: `scripts/calibracion/mutaciones_m1_varios_juegos.py`.

## Fuera de este paquete

* Rol por partida (R-2) y `can_view_narrator` (R-1).
* Prueba E2E con navegador sobre una instalación viva.
* Gobernar la lista de juegos con escritura desde la web (P7).
