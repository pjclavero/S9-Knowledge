# Varios juegos en un despliegue (paquete M-1, con M-2…M-6)

Estado: implementado en la rama `fix/m1-varios-juegos`. Base: `main` `f3f3351`.

## La decisión (no se rediseña aquí)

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
| Alta de juego (`/admin/juegos`) | `UnSoloJuego`: un segundo juego se rechazaba | se admite; se rechaza repetir el identificador de otro juego |

## Las reglas, enteras

### 1. Juegos del despliegue (M-1)

* Cada carpeta de primer nivel de la bóveda con un perfil válido es un juego.
  `_plantilla/` y las carpetas ocultas no lo son (`docs/89` §2: la plantilla
  no se ingiere).
* **N-4. Dos carpetas que declaran el mismo juego:** ese juego queda **fuera**
  (ninguna de las dos se carga: ni la autoridad lo cuenta, ni el catálogo de
  fuentes ofrece su material —rechazo `JUEGO_REPETIDO`—, ni se puede editar su
  glosario) y la pantalla de juegos lo dice con un error claro. Los demás
  juegos siguen funcionando. Si no queda ninguno, el código es
  `WORKSPACE_AUTHORITY_MULTIPLE_PROFILES` (cambia de significado) y se falla
  cerrado.
* **Juego por defecto:** el que nombra `S9K_DEFAULT_WORKSPACE` si es uno de los
  juegos. Si no nombra ninguno, el primero por orden **y** se reporta
  `WORKSPACE_AUTHORITY_DIVERGENT` sin denegar (es la regla de M-1 en
  `ESPECIFICACIONES_PENDIENTES` §1.c). Con un solo juego, todo es exactamente
  como en `65`.

### 2. Acceso por juego (M-2)

Tabla nueva en `auth.db` (esquema v5): `workspace_access(user_id, workspace,
enabled, granted_by, granted_at)`, única por `(user_id, workspace)`. **Sin
`role_in_workspace`:** el rol se concede por partida (R-2), y tenerlo en dos
sitios sería tener dos respuestas a la misma pregunta.

Quién tiene acceso a un juego, en este orden (`authz/juegos.juegos_accesibles`):

1. Un juego que no es del despliegue no lo tiene nadie.
2. `admin`: todos (docs/v3/65, `admin_full`).
3. Si hay fila para (usuario, juego): lo que diga `enabled`. **Una retirada
   explícita gana a todo lo demás.**
4. Si no hay fila y tiene una partida concedida en ese juego: sí.
5. **Usuario sin ninguna concesión de juego** (ni filas ni partidas de juegos
   del despliegue): el juego por defecto, **solo si alguien lo declaró** (un
   solo juego, o el entorno nombra uno). Es lo que mantiene idéntico un
   despliegue de un juego: antes, todo usuario autenticado veía ese juego.

Conceder una partida exige tener su juego: `/admin/partidas/grant` lo deja
escrito como concesión de juego (auditada) si no había fila, y se niega con un
mensaje claro si el juego se le había retirado.

Pantalla: en la ficha de cada usuario (`/admin/users/{id}`), la tabla «Juegos»
dice si tiene acceso y por qué, con «Dar acceso al juego» y «Retirar el juego»
(`POST /admin/users/{id}/juegos`, auditado como `WORKSPACE_ACCESS_GRANTED` /
`WORKSPACE_ACCESS_REVOKED`).

### 3. Juego activo y su selector (M-3)

* `sessions.active_workspace` (v5). El juego activo es el elegido si sigue
  teniendo acceso; si no, el juego por defecto si lo tiene; si no, el primero
  de los suyos; si no tiene ninguno, **no hay ámbito** y todo falla cerrado
  (409 o vacío), igual que una autoridad sin resolver.
* Se re-verifica **en cada petición**: retirar un juego surte efecto en la
  siguiente petición.
* `POST /juego/select` (auditado `WORKSPACE_SELECTED`) solo acepta un juego que
  la misma autoridad que pinta el selector dice que el usuario tiene. Cambiar
  de juego **limpia la partida activa**.
* El selector («Juego») aparece en la barra superior solo si el usuario tiene
  más de un juego. El selector de partida solo ofrece partidas del juego
  activo, y la partida activa se re-verifica en ese juego.
* El administrador conserva `?workspace=` como selector (docs/v3/65): ve todo.

### 4. Pantallas que asumían un juego (M-4)

Todas las lecturas que filtran por `allowed_workspaces` (proveedor de grafo
filtrado, `/api/*`, `/graph`, `/entity`, revisión V3, panel de revisión,
trabajos, resultado y procedencia, etiquetas de presentación) quedan aisladas
por juego sin tocar ninguna política de visibilidad. Las que tomaban el valor
de `S9K_DEFAULT_WORKSPACE` cuando la petición no pedía uno (`/`, `/reviews`,
`/panel/entities`, `/resultado/…`) toman, **solo con varios juegos**, el juego
activo (`juegos.workspace_por_defecto_de_la_peticion`); con uno, el mismo
valor que antes. `/admin/partidas` trabaja con el juego activo del
administrador. Los nombres humanos de juegos solo se pintan para los juegos a
los que se tiene acceso.

### 5. Alta de varios juegos (M-5)

* Se retira `UnSoloJuego`. El cerrojo global del alta se conserva: serializa
  las altas para que dos simultáneas con el mismo identificador no pasen las
  dos.
* El primer juego de la instalación usa el identificador que declara el
  despliegue; el segundo y siguientes, uno propio que hay que confirmar.
* Se rechaza (`JuegoYaDeclarado`, 409) un identificador que ya declara otra
  carpeta, y **también** el alta mientras alguna carpeta tenga un perfil
  ilegible: no se sabe qué juego declara (decisión conservadora, ver abajo).
* Sigue sin crear carpetas (D03 no está aprobado).

### 6. Permiso de aplicar por juego (M-6)

* `S9K_WRITER_WORKSPACE` admite **uno o varios** identificadores de juego
  separados por comas, sin espacios. El identificador de juego no admite comas
  (`_common-v3.schema.json#/$defs/workspace`), así que la lista no es ambigua y
  un valor sin comas es exactamente lo de siempre.
* `permiso_de_aplicar(juego)`: `S9K_ALLOW_REAL_INGEST` vale exactamente `1` y
  el juego es **exactamente** uno de la lista (no se recortan espacios).
* El gate del writer **no se toca**. El visor le entrega
  `S9K_WRITER_WORKSPACE = <juego del plan>` **solo si** ese juego está
  habilitado (`entorno_del_gate(juego)`); si no, el gate recibe la declaración
  tal cual y la rechaza (`GATE_WORKSPACE_DECLARATION_MISMATCH`). La CLI sigue
  igual: con una lista en el entorno, el gate la rechaza.
* Se lee igual que en P1 (`effective_env_value_exacto`). La pantalla
  «Configuración» lista los juegos habilitados; el preflight del ensayo exige
  que el juego del ensayo esté en la lista.

## Lo ya escrito no cambia de identidad

No hay migración del grafo: la identidad de lo escrito es `(workspace,
entity_id)` y no se toca. La prueba con Neo4j real escribe un juego, luego el
otro, y comprueba que identificador, versión y huella del primero no cambian.

## Decisiones conservadoras que la documentación no tomaba

1. **N-4** (organizador): dos carpetas con el mismo juego → ninguna se carga.
2. **Usuarios que ya existían al dar de alta un segundo juego:** conservan el
   juego por defecto (si está declarado) y **no** reciben el nuevo: el
   administrador lo concede desde su ficha.
3. **Varios juegos y un entorno que no nombra ninguno:** el primero por orden
   abre la pantalla, pero no concede acceso implícito a nadie.
4. **Perfil ilegible en otra carpeta:** cierra el alta hasta que se corrija.
5. **Sin base de autenticación legible** el cálculo de juegos falla cerrado;
   sin base ninguna (solo en pruebas, el middleware no autentica sin base) se
   aplica la regla del usuario sin concesiones.

## Pruebas

* Unidad e integración con la app real: `viewer/tests/test_m1_varios_juegos.py`.
* Neo4j real (ingesta y apply en dos juegos, permiso por juego con el gate
  real, identidad estable, aislamiento de lectura):
  `viewer/tests/test_m1_varios_juegos_neo4j.py`, en «Authz integration (Neo4j
  efímero)».
* Alta del segundo juego y N-4 en la pantalla: `test_p3_juegos_y_glosario.py`.
* Calibración: `scripts/calibracion/mutaciones_m1_varios_juegos.py` (fugas
  entre juegos, juego activo ignorado, permiso de aplicar de otro juego, alta).

## Fuera de este paquete

* Rol por partida (R-2) y `can_view_narrator` (R-1).
* M-7 como prueba E2E con navegador sobre una instalación viva.
* Gobernar la lista de juegos con escritura desde la web (P7).
