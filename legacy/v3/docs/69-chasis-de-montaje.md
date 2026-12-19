# 69 — Chasis de montaje del visor

Contrato común sobre el que se montan cuatro funcionalidades futuras
(**C = Review**, **B = Operations**, **F = Sources**, **G = Entities**) sin
renegociar prefijos, guardas ni navegación. Este documento describe el chasis;
**no** describe ninguna de las cuatro funcionalidades, que aún no existen.

Piezas:

| Fichero | Papel |
| --- | --- |
| `viewer/app/chassis.py` | Contrato en datos: `FEATURE_SLOTS`, `NAV`, enumeración de rutas y resolución de la navegación |
| `viewer/app/routers/chassis_slot.py` | Fábrica del router de un hueco (guarda + contexto + plantilla) |
| `viewer/app/routers/chassis_{review,operations,sources,entities}.py` | Los cuatro huecos, montados y vacíos |
| `viewer/app/templates/chassis/_slot.html` | Estados explícitos: `error`, `empty`, `ready` |
| `viewer/app/main.py` | Montaje derivado del contrato + instalación de la navegación |
| `viewer/app/templates/base.html` | Menú recorrido desde el registro, sin enlaces a mano |
| `viewer/tests/test_chassis_mount_contract.py` | Las pruebas del contrato, contra la app real, más la copia a mano del contrato publicado |
| `viewer/.env.example` | Los cinco interruptores: `S9K_PANEL_<KEY>_ENABLED` de los cuatro huecos y `S9K_PANEL_RESULTADO_ENABLED`, encendidos en la plantilla (sin la clave, apagados) |

## 1. Contrato de montaje

| | C — Review | B — Operations | F — Sources | G — Entities |
| --- | --- | --- | --- | --- |
| **Router** | `app.routers.chassis_review:router` | `app.routers.chassis_operations:router` | `app.routers.chassis_sources:router` | `app.routers.chassis_entities:router` |
| **Prefix** | `/panel/review` | `/panel/operations` | `/panel/sources` | `/panel/entities` |
| **Route name** | `chassis_review` | `chassis_operations` | `chassis_sources` | `chassis_entities` |
| **Role (quién puede)** | `reviewer` | `admin` | `reviewer` | `viewer` |
| **Template** | `chassis/review.html` | `chassis/operations.html` | `chassis/sources.html` | `chassis/entities.html` |
| **Nav item** | «Panel · Review» (orden 10) | «Panel · Operaciones» (11) | «Panel · Fuentes» (12) | «Panel · Entidades» (13) |
| **Estado vacío** | `data-state="empty"` — «Sin revisiones pendientes» | «Sin operaciones registradas» | «Sin fuentes» | «Sin entidades» |
| **Estado de error** | `data-state="error"` con el motivo, sin traza | ídem | ídem | ídem |
| **Test** | `test_chassis_mount_contract.py`, parametrizado por hueco (`[C]`) | `[B]` | `[F]` | `[G]` |

Sobre los prefijos: `/entities`, `/sources` y `/reviews` ya los ocupa el visor
de solo lectura, y un `/sources/panel` quedaría **capturado** por la ruta
dinámica `/sources/{source_id}` — la pantalla nueva no se serviría jamás y no
habría error en ninguna parte. Por eso los cuatro huecos viven bajo `/panel/…`,
libre de colisiones por construcción y comprobado en
`test_slot_prefixes_do_not_collide`.

Sobre los roles: el campo `role` toma valores de `app.auth.models.ROLES`
(`admin > reviewer > viewer`) y la decisión la ejecutan guardas **que ya
existían**: `app.auth.dependencies.require_admin` para los huecos `admin` y
`app.routers.readonly.html_role_guard` para los demás (ver §1 bis). **El chasis
no define ningún concepto de permiso nuevo**; el filtrado del menú delega en los
métodos del propio `User` (`can_access_admin`, `can_see_reviews`).

Este contrato está duplicado a mano en la propia suite
(`CONTRATO_PUBLICADO` en `test_chassis_mount_contract.py`) y se compara contra
`FEATURE_SLOTS`. La duplicación es deliberada: sin ella los tests leían
`slot.role` y `slot.prefix` del mismo dato que afirmaban —autorreferencia— y
cambiar el rol de B a `viewer`, el de G a `admin` o el prefijo de C a
`/panel/revision` pasaba **en verde** (medido: 40/2 skipped, 42 y 41 passed).
Cambiar el contrato debe costar tocar tres sitios: el dato, la tabla y este
documento.

### 1 bis. Guarda de cada hueco y por qué B es distinto

`chassis_slot.slot_guard(slot)` elige guarda **existente** según el rol
declarado:

| Rol del hueco | Guarda | Postura con `S9K_AUTH_ENABLED` ausente |
| --- | --- | --- |
| `admin` (B) | `app.auth.dependencies.require_admin` | 302 a `/login`, igual que `/admin/users` y `/admin/partidas` |
| `reviewer`, `viewer` (C, F, G) | `app.routers.readonly.html_role_guard` | no-op (comportamiento público), igual que `/sources` y `/reviews` |

Motivo, medido: con auth desactivada `html_role_guard` es no-op, así que el
hueco B —el panel de **administración**— devolvía **200 a un anónimo** mientras
sus pares del área de administración devolvían **302**. No era vocabulario de
autorización nuevo, pero sí una degradación respecto a sus pares. Cada hueco
queda ahora a la altura de las pantallas equivalentes que ya existen; la
comparación la hace `test_admin_slot_denies_anonymous_with_auth_disabled`
contra los pares reales, no contra una constante escrita en el test.

Recordatorio para quien monte encima: `Depends(guarda)` **no deniega por sí
solo**. Devuelve un `RedirectResponse` que el handler tiene que devolver. Si el
carril reescribe el handler y se come ese `return`, el anónimo entra.

### 1 ter. Interruptor por hueco: apagar un panel a medio construir

Cada hueco tiene su variable de entorno, `S9K_PANEL_<KEY>_ENABLED`
(`S9K_PANEL_C_ENABLED`, `…_B_…`, `…_F_…`, `…_G_…`).

- **Falla cerrado**: el panel se sirve si y sólo si el valor es exactamente
  `true` o `1` (`FLAG_ON_VALUES`, sin distinguir mayúsculas ni espacios).
  Ausente, vacío, `false`, `yes`, `0`, `quizas` → **404**. La ausencia de dato
  nunca es permiso máximo, y un valor que no se entiende es un dato ausente.
- **Sin la clave, el hueco está apagado** (fallo cerrado del código). Nacieron
  apagados porque servían una pantalla vacía. Desde P1 · A15 los cuatro están
  construidos y las plantillas de instalación (`deploy/config/viewer.env.example`
  y `viewer/.env.example`) los declaran **encendidos**: una instalación normal
  los sirve de serie, y se apagan poniendo `false`. Encenderlos no cambia quién
  entra: la guarda de rol sigue antes del interruptor.
- **El hueco sigue MONTADO aunque esté apagado.** Desmontarlo lo devolvería al
  fallo que este chasis existe para impedir (ruta muerta, censo que miente). Lo
  que se apaga es el servicio de la pantalla, no el montaje.
- **El interruptor se evalúa DESPUÉS de la guarda**: encender un panel no es
  autorizar a nadie, y un flag jamás puede ser una puerta lateral
  (`test_flag_does_not_bypass_authorization`).
- **Un panel apagado desaparece del menú**, porque enlazar un 404 es el enlace
  roto de siempre. Es la **única** omisión que `nav_for` admite —hueco declarado
  y explícitamente apagado—; cualquier otro enlace sin ruta sigue levantando
  `ChassisContractError`.
- El valor se lee en **cada petición**: apagar un panel no exige reiniciar
  el proceso.
- **`viewer/.env` GOBIERNA este interruptor** (corte "el `.env` gobierna lo
  que dice gobernar"). Copiar `S9K_PANEL_C_ENABLED=true` a `.env` y reiniciar
  enciende el panel C, igual que `S9K_AUTH_ENABLED` enciende la
  autenticación. Esto **no era cierto antes de ese corte**: `slot_enabled`
  leía `os.environ` sin pasar nunca por `.env` (pydantic-settings no exporta
  el fichero al entorno del proceso), así que un operador que seguía al pie
  de la letra "instalación cerrada de fábrica" —copiar la plantilla, poner
  los cuatro a `true`, arrancar— veía **404 en silencio**, sin log ni aviso,
  mientras la auth del mismo fichero sí se aplicaba. Autoridad única ahora:
  `app.config.effective_env_value`, la misma que usa
  `resultado._encendido` para `S9K_PANEL_RESULTADO_ENABLED`.
- **Precedencia**: entorno del proceso primero (si la variable existe ahí
  —aunque sea a cadena vacía— gana, sin mirar `.env`); si el entorno no la
  define, se lee `.env`; si ninguno la define, apagado. Esto no es un detalle
  interno: es lo que mantiene vivo el despliegue real, donde
  `s9-knowledge-viewer.service` fija estas variables por
  `EnvironmentFile=/etc/s9-knowledge/viewer.env` y una release que además
  trajera un `viewer/.env` propio no puede pisarlo (por eso
  `deploy/ansible/roles/viewer/tasks/main.yml` falla a propósito si encuentra
  un `.env` dentro de la release).
- **La comparación de nombres de clave es insensible a mayúsculas/minúsculas**,
  en el entorno del proceso y en `.env`: misma librería (`dotenv_values`) y
  misma precedencia POR CLAVE que `pydantic-settings`
  (`case_sensitive=False`, el default de `Settings`/`AuthSettings`). Sin esto,
  `s9k_panel_c_enabled=true` en minúsculas en `.env` dejaba la auth aplicada
  (`AuthSettings` sí es insensible a mayúsculas) y el panel apagado EN
  SILENCIO — la misma firma del defecto original, por caja de la clave en vez
  de por fichero.
  **La paridad NO cubre el empate**: si la misma clave aparece escrita dos
  veces con distinta caja en el mismo `.env`, este visor elige SIEMPRE la
  ortografía canónica en mayúsculas; `pydantic-settings` en cambio toma la
  última línea del fichero, lo que lo hace no determinista frente a un simple
  reordenamiento de líneas. Elección deliberada: la canónica es predecible
  con independencia del orden, y ese orden es justo lo que un `.env` editado
  a mano no garantiza.
- **Techo declarado de `S9K_PANEL_RESULTADO_ENABLED`** (`/panel/resultado`,
  no es un hueco del chasis pero comparte la misma autoridad): encendida y
  apagada son indistinguibles por HTTP cuando el identificador pedido no
  existe (mismo 404, mismo cuerpo, a propósito: "un recurso no autorizado es
  indistinguible de uno inexistente"). Verificar por HTTP que esta clave
  concreta gobierna la pantalla exigiría un `apply_id` real en un almacén de
  procedencia; no se ha ejercido ese camino. Sólo está probado a nivel de
  unidad (`resultado._encendido()` directo).

Plantilla de despliegue: `viewer/.env.example`.

## 2. Cómo monta un carril su funcionalidad

1. Sustituye el cuerpo del handler de su módulo `chassis_<feature>.py` (o
   reemplaza el módulo entero, conservando `router`).
2. Mantiene prefijo, nombre de ruta, rol y plantilla. Cambiarlos exige cambiar
   también `FEATURE_SLOTS`, la tabla `CONTRATO_PUBLICADO` de la suite y este
   documento; los tests lo obligan.
2 bis. Enciende su panel con `S9K_PANEL_<KEY>_ENABLED=true` cuando esté listo
   para que alguien lo vea. Mientras tanto queda montado y apagado (404).
3. Pasa a la plantilla, como mínimo, las claves de `SLOT_CONTEXT_KEYS`:
   `auth_user`, `slot`, `items`, `error`. **`auth_user` no es negociable**:
   `base.html` pinta la barra superior con ese nombre exacto.
4. No toca `base.html` ni `main.py`: el montaje y el menú se derivan del
   contrato.

## 2 ter. Escritura: de `panel = sólo lectura` a `panel = consola de operador`

**El contrato de este chasis cambió en el Slice 2** (ver
`docs/86-consola-de-operador-alta-de-fuente.md`). Antes los cuatro huecos
servían GET y nada más. Ahora:

```
GET                  -> observación
POST / mutaciones    -> SÓLO capacidades de producto explícitamente declaradas,
                        autenticadas, autorizadas, CSRF protegidas, AUDITABLES
```

**Lectura por defecto, sin excepciones**: un hueco sin entrada en
`app.chassis.WRITE_CAPABILITIES` no admite ni un método de escritura en todo su
espacio de URL. Hoy sólo el hueco **B** declara una capacidad
(`ingesta_de_fuente`, `POST /panel/operations/ingestas`); **C, F y G** siguen
siendo de solo lectura por construcción.

Cómo monta un carril una mutación:

1. La declara como dato en `WRITE_CAPABILITIES` (hueco, ruta, métodos, rol,
   `audited=True`, resumen). El constructor rechaza un rol fuera de `ROLES`,
   métodos que no escriban, una ruta fuera del espacio de su hueco y
   `audited=False`.
2. Monta la ruta en ese path exacto, con la guarda del hueco (`slot_guard`), el
   interruptor (`slot_enabled`) y validación CSRF.
3. Deja rastro de auditoría en el servidor.

| Regla | Mecanismo | Prueba |
| --- | --- | --- |
| Ninguna mutación sin declarar | `chassis.undeclared_writes(app, slot)` enumera el espacio de URL y falla cerrado ante rutas no enumerables | `test_ninguna_escritura_sin_declarar_bajo_el_espacio_del_panel` |
| Lo declarado está montado de verdad | Se comparan declaración y montaje en ambos sentidos | `test_la_unica_escritura_montada_es_la_capacidad_declarada` |
| Un hueco sin capacidades sigue cerrado | `capabilities_for_slot()` vacío ⇒ cualquier escritura es hallazgo | `test_lectura_por_defecto_los_demas_huecos_siguen_cerrados` |
| «Auditable» no es prosa | `WriteCapability.__post_init__` rechaza `audited=False` | `test_una_capacidad_no_auditable_no_se_puede_declarar` |

## 3. Las tres reglas y su mecanismo

| Regla | Mecanismo | Prueba |
| --- | --- | --- |
| Un router declarado y no montado es detectable | El montaje se **deriva** de `FEATURE_SLOTS`; un módulo que no importa o no exporta `router` aborta el arranque con `ChassisContractError` | `test_every_declared_slot_is_actually_mounted`, `test_mounted_slot_path_matches_declared_prefix` |
| Un enlace de menú a una ruta inexistente rompe | El menú resuelve **nombres** contra las rutas realmente montadas y levanta `ChassisContractError` si falta una; no se autocensura | `test_every_nav_item_resolves_to_a_mounted_route`, `test_nav_raises_loudly_when_a_route_is_missing`, `test_base_html_has_no_hardcoded_nav_links` |
| Toda ruta montada pasa por autorización; sin contexto se deniega | Barrido de **todas** las rutas montadas con auth activada y sin sesión: ninguna puede devolver 200. La excepción es una lista **blanca** (`/login`, `/logout`, `/static`, `/favicon.ico`) | `test_no_mounted_route_serves_200_to_anonymous`, `test_slot_denies_anonymous`, `test_slot_denies_insufficient_role` |
| Estados vacío y de error explícitos | `_slot.html` evalúa `error` → `empty` → `ready`; el caso sin datos es el camino por defecto, no el olvidado | `test_slot_renders_empty_state_instead_of_exploding`, `test_slot_template_has_an_error_state` |

### Nota técnica: por qué el chasis aplana el censo él mismo

Con FastAPI 0.139 las rutas incluidas no cuelgan de `app.routes`: se insertan
envoltorios `_IncludedRouter` cuyas rutas efectivas hay que pedir con
`effective_candidates()`. Medido: `len(app.routes)` = **27** frente a **68**
rutas reales. Sin aplanar, una ruta puede esconderse de cualquier barrido que
recorra sólo el primer nivel, y el barrido de autorización es uno de ellos —la
ablación lo demuestra: sin aplanar se cuela una ruta sin guarda—.

**Corrección de una afirmación anterior.** Este documento y el docstring de
`_walk` decían que `app.url_path_for` no encuentra las rutas de un router
incluido. **Es falso**, y se ha medido en FastAPI 0.139.0 / Starlette 1.3.1:

```
app.url_path_for("chassis_review") -> /panel/review/
app.url_path_for("entities_page")  -> /entities
```

El índice propio se conserva por dos razones que sí se sostienen: (1) es el
**mismo** censo aplanado que usa el barrido de autorización, así que una ruta no
puede aparecer en un censo y faltar en el otro —resolver la navegación con
Starlette y auditar con `_walk` serían dos censos capaces de discrepar—; y (2)
`url_path_for` devuelve la variante con barra final (`/panel/review/`) mientras
que el canónico para un enlace de menú es el otro.

### Nota técnica: los dos puntos ciegos que tenía el censo

Aplanar no bastaba. `iter_mounted_routes` lo usan **tres** consumidores a la vez
—el barrido de autorización de arriba, `route_index` y el gate de solo lectura
del hueco C—, así que un punto ciego del censo era un punto ciego de los tres.
Un revisor independiente midió dos, y los dos dejaban la suite en **48/48
VERDE**:

**R9 — el `path` de una sub-app montada es RELATIVO al punto de montaje.**
`_walk` sí descendía por los `Mount`, pero emitía el path tal cual. Medido:

```
app.mount("/panel/review/admin", subapp)   # subapp con POST /aprobar
POST /panel/review/admin/aprobar -> 200, y escribió en disco
en el censo esa ruta aparecía como: '/aprobar'
```

El censo la veía **con el nombre equivocado**, así que todo consumidor que
filtre por `path.startswith(prefijo)` la descartaba. Ahora `_walk` arrastra el
path de cada `Mount` y emite la **URL efectiva** (`MountedRoute`); el envoltorio
sólo se construye cuando hay prefijo que componer, de modo que una app sin
`Mount` produce exactamente el mismo censo que antes.

**R10 — ausencia de `methods` no es ausencia de escritura.**
`APIWebSocketRoute` **no tiene** atributo `methods` (verificado:
`hasattr(...) is False`), así que `getattr(r, "methods", set())` devolvía
`set()`, la intersección con los métodos de escritura salía vacía y un canal de
escritura perfectamente capaz quedaba invisible **en silencio**. Lo mismo vale
para un `Mount` opaco (`StaticFiles`), cuya app ASGI el censo no puede enumerar.

El chasis expone ahora `enumerable_methods` (devuelve `None` cuando no se puede
saber, distinto de "cero métodos") y `write_methods`, que **falla CERRADO**:
sin métodos enumerables devuelve `(METHODS_NOT_ENUMERABLE,)`, nunca la tupla
vacía. Es la misma doctrina que `slot_enabled` y el tope tri-estado — la
ausencia de dato no se interpreta como el valor benigno. El barrido de
autorización aplica el mismo criterio: una ruta que no puede sondear se declara
y revienta, y eximirla exige meterla a mano en `ANON_ALLOWED_PATHS`.

¿Es lícito un `Mount` de estáticos bajo el prefijo de un hueco? **No.** El censo
no puede *demostrar* que una app ASGI montada sea de solo lectura; que
`StaticFiles` hoy sirva sólo GET/HEAD es una propiedad de la clase que el censo
no ve y que un cambio de clase invalidaría sin ruido. Se falla cerrado.

Necesidad medida por **ablación** (reversión byte a byte verificada por sha256):
quitar la composición de prefijo deja colarse R9 y R11 (`Mount` anidado a dos
niveles); quitar el fallo cerrado por métodos deja colarse R10, R13 (`Mount` de
estáticos) y R14 (WebSocket ante el barrido de autorización). Ninguno de los dos
criterios es redundante.

**Cuidado con el control negativo (R12).** `include_router` con prefijo dentro de
otro router no era punto ciego **cuando lo que anida son `APIRoute`s**: FastAPI
resuelve esos prefijos dentro del `path` de cada una. **No vale generalizarlo**:
con un `Mount` dentro sí estaba abierto, y eso es la vía M-G de abajo. Un control
negativo mal generalizado es peor que ninguno, porque desactiva la sospecha justo
donde hacía falta.

### Nota técnica: M-G, el `path` también es tri-estado

Misma clase que R9, por otra vía. FastAPI sólo rellena el
`_EffectiveRouteContext` para las `APIRoute`; si el contexto envuelve un `Mount`
—`r.mount("/m", sub); app.include_router(r, prefix="/panel/review/inc")`— llega
con **`path=''`**. Medido:

```
POST /panel/review/inc/m/aprobar -> 200, y escribió
el censo lo emitía como _EffectiveRouteContext con path=''
el filtro de C lo descartaba:  ''.startswith('/panel/review') -> False
el barrido de autorización lo saltaba: `if not path: continue`
```

El fallo cerrado por métodos **no salvaba nada**, porque el filtro por path corre
primero y el path era indeterminable. Era la doctrina `None != frozenset()`
aplicada a `methods` **pero no a `path`**: un path irresoluble se trataba como
`''`, benigno y fuera de todo prefijo. Dos capas:

- **(a)** `_walk` sustituye ese contexto por su `starlette_route`, que **sí** trae
  el path compuesto (`Mount(path='/panel/review/inc/m')`), y el descenso normal
  por `Mount` hace el resto. Sólo se dispara cuando el path es falsy.
- **(b)** `effective_path` devuelve `None` cuando no se puede resolver, y
  `route_in_prefix` declara esa ruta **dentro de cualquier espacio**: no saber
  dónde está una ruta no la pone fuera de tu frontera, la pone en todas. El
  barrido de autorización, en vez de `if not path: continue`, la declara y
  revienta.

Ablación medida, y dice algo preciso: **quitar sólo (a) no deja pasar M-G**
(la capa (b) lo atrapa igualmente), y **quitar sólo (b) tampoco** (la capa (a) lo
resuelve). Con **las dos quitadas, M-G vuelve a colarse en VERDE**. Lo que (a)
aporta por encima de (b) es *nombrar* la ruta con su URL real en vez de reportar
un anónimo `<PATH-NO-RESOLUBLE>`; lo que (b) aporta es el suelo para cualquier
tipo de ruta futuro que llegue sin path resoluble.

### Nota técnica: M-E, la frontera es de SEGMENTO

El filtro usaba `startswith` a secas, así que `POST /panel/reviewXYZ/borrar` se
imputaba al espacio de `/panel/review` sin serlo: un **falso positivo**. Un rojo
por el motivo equivocado es más peligroso que un verde — entrena a ignorar el
gate. `path_in_prefix` compara por segmentos (`path == base` o
`path.startswith(base + "/")`), y se calibra en las dos bandas: R18 exige que el
gate **no** acuse al vecino, y `test_el_gate_si_reclama_lo_que_es_suyo` exige que
la frontera no se convierta en un "siempre False" que apague el gate. Importa
ya: B, F y G van a tener prefijos vecinos.

Sobre la app real, el censo corregido mide **exactamente las mismas cifras** que
antes (69 rutas aplanadas, 62 nombres en `route_index`, 3 rutas bajo
`/panel/review`, 1 sin `methods`), con **0 objetos `MountedRoute` emitidos** y
**0 rutas con path irresoluble**: hoy el único `Mount` del visor es `/static`, en
el primer nivel y ya en la lista blanca. El arreglo no destapa hallazgos nuevos
en producción; cierra el hueco por el que B, F y G iban a copiar el patrón.

## 4. Regla de las pruebas

Todo lo que sea HTTP se prueba contra `app.main.app`, la aplicación **real**.
Nunca contra un `FastAPI()` construido dentro del test. Una app privada comparte
el código de los routers pero no el montaje, y el montaje es exactamente lo que
aquí se afirma. Ese atajo ya escondió un defecto real: un handler pasaba `admin`
a la plantilla mientras `base.html` leía `auth_user`, la barra superior salía
vacía y ningún test se enteró porque ninguno pintaba la plantilla real.
`test_slot_renders_topbar_identity` reproduce ese caso y lo caza.

## 5. Calibración

Cada mecanismo se validó introduciendo la violación, comprobando el rojo,
revirtiendo y comprobando el verde. Salidas reales sobre
`viewer/tests/test_chassis_mount_contract.py`:

| # | Violación introducida | Resultado | Prueba que se puso roja (primera) |
| --- | --- | --- | --- |
| 1 | `_mount_feature_slots`: `FEATURE_SLOTS[1:]` (hueco C sin montar) | 26 failed, 14 passed | `test_every_declared_slot_is_actually_mounted` — «Huecos declarados en FEATURE_SLOTS pero sin ruta montada: ['C']» |
| 2 | `NAV`: «Grafo» → `graph_view_renombrado` | 22 failed, 18 passed | `test_every_nav_item_resolves_to_a_mounted_route` — «Enlaces de navegación sin ruta montada: ['Grafo']» |
| 3 | `chassis_slot`: handler sin `Depends(html_role_guard(...))` | 12 failed, 28 passed | `test_no_mounted_route_serves_200_to_anonymous` — «Rutas que sirven 200 a un anónimo: ['GET /panel/review/', …]» |
| 4 | `slot_context`: `auth_user` → `admin` | 8 failed, 32 passed | `test_slot_renders_topbar_identity[C]` — «el nombre del usuario no aparece; la plantilla no recibió `auth_user`» |
| 5 | `_slot.html`: `{{ items[0].nombre }}` incondicional | 8 failed | `test_slot_allows_declared_role[C]` — 500; `jinja2.UndefinedError: list object has no element 0` |

### 5 bis. Segunda ronda: lo que la primera NO medía

Un revisor independiente encontró que la suite anterior pasaba **en verde** con
el rol y el prefijo del contrato cambiados, y que los interruptores por hueco
sencillamente no existían. Mutaciones y resultado **después** del arreglo (suite
completa: **67 passed, 1 skipped**):

| # | Mutación | Antes | Ahora | Prueba que se pone roja |
| --- | --- | --- | --- | --- |
| 6 | rol de B: `admin` → `viewer` | 40 passed, 2 skipped (**verde**) | **2 failed** | `test_feature_slots_match_the_published_contract`; `test_published_role_is_the_minimum_not_a_wider_one[B]` — «el contrato publica 'admin' como mínimo, pero 'reviewer' entra» |
| 7 | rol de G: `viewer` → `admin` | 42 passed (**verde**) | **3 failed** | `test_published_prefix_and_role_are_served_as_such[G]` — «el rol publicado 'viewer' recibe 403 en /panel/entities» |
| 8 | prefijo de C: `/panel/review` → `/panel/revision` | 41 passed, 1 skipped (**verde**) | **3 failed** | `test_published_prefix_and_role_are_served_as_such[C]` — «el contrato publica '/panel/review' para 'chassis_review'» |
| 9 | rol de F: `reviewer` → `viewer` | — | **2 failed** | `test_published_role_is_the_minimum_not_a_wider_one[F]` |
| 10 | prefijo de B: `/panel/operations` → `/panel/ops` | — | **3 failed** | `test_published_prefix_and_role_are_served_as_such[B]` |
| 11 | nombre de ruta de C: `chassis_review` → `chassis_revision` | — | **2 failed** | `test_feature_slots_match_the_published_contract` |
| 12 | `slot_enabled`: flag ausente → encendido | — | **5 failed** | `test_slot_is_off_when_flag_is_absent[C/B/F/G]`, `test_disabled_slot_is_not_linked_in_the_nav` |
| 13 | `slot_enabled`: cualquier valor no vacío enciende | — | **5 failed** | `test_slot_is_off_when_flag_is_garbage[quizas/false/TRUE-ish/0/yes]` |
| 14 | handler sin comprobar el interruptor | — | **10 failed** | las nueve anteriores + `[]` (valor vacío) |
| 15 | hueco `admin` con `html_role_guard` (la guarda débil) | — | **1 failed** | `test_admin_slot_denies_anonymous_with_auth_disabled` — «con auth desactivada responde 200 a un anónimo; sus pares responden [302, 302]» |

**El superviviente, ya sin serlo.** Mover la comprobación del interruptor por
delante de la guarda no ponía nada rojo, y esta nota decía que "no es un
defecto". La afirmación era correcta en lo importante —con el panel apagado
nadie lo recibe— pero **no estaba medida**, y le faltaba la cifra: bajo esa
mutación, con C encendido y B/F/G apagados, un anónimo obtiene

```
/panel/review 302 · /panel/operations 404 · /panel/sources 404 · /panel/entities 404
```

es decir, **enumera qué paneles están encendidos** sin identificarse. Con el
orden actual los cuatro responden `302`, variante con barra final incluida.

Ya no es prosa: `test_disabled_slots_are_not_enumerable_by_an_anonymous` afirma
que un anónimo recibe el **mismo** estado para un panel encendido y uno apagado
—indistinguibilidad, no un código escrito a mano— y la mutación del orden pone
esa prueba en **ROJO** (mutación 16). Un carril futuro que reordene esas dos
líneas se entera.

| # | Mutación | Resultado | Prueba que se pone roja |
| --- | --- | --- | --- |
| 16 | interruptor comprobado ANTES de la guarda | **1 failed** (antes de esta prueba: verde) | `test_disabled_slots_are_not_enumerable_by_an_anonymous` — «Un anónimo distingue paneles encendidos de apagados y puede enumerarlos: {C: 302, B: 404, F: 404, G: 404}» |
| 17 | el 404 vuelve a nombrar `S9K_PANEL_<KEY>_ENABLED` | **4 failed** | `test_slot_is_off_when_flag_is_absent[C/B/F/G]` |

Tras revertir cada una de las cinco primeras: **41 passed, 1 skipped** (el skip es
`test_slot_denies_insufficient_role[G]`: `viewer` es el rol más bajo, no existe
uno inferior con el que probar la denegación).

## 6. Lo que este chasis NO hace

- **No implementa C, B, F ni G.** Los cuatro huecos sirven una pantalla vacía.
- **No define autorización.** Reutiliza roles y guardas existentes. No introduce
  vocabulario paralelo: nada de `scope`, `visibility`, `known_by` ni contratos
  de visibilidad, que son de otros carriles.
- **No toca la política de visibilidad de contenido** (`app/policies`,
  `app/authz`, `neo4j_provider`). Un hueco que necesite filtrar material del
  grafo usará `get_filtered_provider`, como el resto del visor.
- **No SONDEA WebSockets ni apps ASGI opacas por HTTP** — no se puede lanzar un
  `GET` contra un WebSocket. Lo que sí hace desde el arreglo de R10 es
  **declararlas y fallar cerrado** en vez de darlas por buenas: antes
  desaparecían del barrido en silencio. Sondearlas de verdad (abrir el canal y
  comprobar la guarda) sigue pendiente y es trabajo del carril de auditoría de
  rutas (K).
- **No arregla el CUARTO censo.** `scripts/route_map/route_map.py:iter_effective_routes`
  es un enumerador independiente del del chasis, con **tres** huecos medidos:
  (1) no desciende por los `Mount` —emite una fila opaca—, (2) `r.methods or
  {"GET"}` es fail-**open**, y (3) `APIWebSocketRoute` no encaja en ninguna de
  sus ramas, así que **desaparece del censo entero**. Y es justo el instrumento
  que emite los hallazgos `SIN-AUTH` / `MUERTA` / `HUERFANA`. **Atenuante
  decisivo: no está cableado en `ci.yml`** — es auditoría bajo demanda, no
  puerta de merge. Alcance de la anotación: **ese mapa no se puede citar como
  garantía** hasta que se alinee con `iter_mounted_routes`; el censo del chasis
  es el que manda.
- **No cambia `viewer/tests/test_readonly.py`.** Repite el patrón fail-open
  `getattr(route, "methods", set()) or set()` y enumera el MÓDULO
  (`readonly.router.routes`), no el espacio de URL. Gravedad **baja y acotada**:
  las 10 rutas de ese router declaran `methods`, así que el fail-open no se
  dispara hoy. El riesgo real es que **es un patrón copiable por grep**.
- **No comprueba el rol correcto de las rutas preexistentes**, sólo que ninguna
  sirve 200 a un anónimo. Afinar rol por rol en todo el visor es trabajo del
  carril de auditoría de rutas (K).
- **No oculta los ocho `paths` `/panel/*` de `openapi.json`.** Un panel apagado
  sigue apareciendo en el esquema, porque el hueco sigue montado y el esquema se
  construye del montaje, no del entorno. Decisión consciente y no un descuido:
  (1) con auth activada, `/openapi.json` devuelve 404 salvo
  `S9K_AUTH_EXPOSE_DOCS=true`, y aun entonces sólo lo ve un `admin` (con auth
  desactivada el visor entero es público, que es otro asunto); (2) los cuatro
  prefijos ya son públicos en
  este mismo documento; y (3) esconderlos del esquema en función del entorno
  reintroduciría exactamente el problema del chasis —un censo que no coincide
  con el montaje—. Lo que sí está medido es que apagado ⇒ **404**, y que un
  anónimo no distingue encendido de apagado.
- **El cuerpo del 404 no nombra la variable de entorno del hueco.** No es un
  secreto (está aquí y en `.env.example`), pero una respuesta de error no es el
  sitio donde publicarlo; lo afirma `test_slot_is_off_when_flag_is_absent`.
- **No despliega nada.** Sin cambios en producción, VM105, Neo4j ni backups.
