# Propuesta de modificación del contrato común: 1.1.0 → 1.2.0

**Estado:** propuesta de diseño con las decisiones D1-D5 resueltas por el organizador conforme a la orden del propietario del 20-12-2026 (DO-15 en [`DECISIONES_TECNICAS.md`](DECISIONES_TECNICAS.md)) y con las objeciones de la revisión de A y B incorporadas (§9). Materialización pendiente (B02.4, PR común, `CONTRATO.md` §4). Este documento no modifica `contracts/`, `engine/` ni `integration/`.
**Origen:** orden del propietario (20-12-2026): clave lógica de afirmación, temporalidad, organización del conocimiento, visibilidad y revelaciones, en **una única modificación** del contrato. Las referencias «orden §n» remiten a esa orden, que no está versionada en el repositorio.
**Base de trabajo:** repositorio `pjclavero/S9-Knowledge`, rama `organizador/contrato-1.2-propuesta` creada desde `origin/main` = `80d4d565157e5d6309a408cb2a7759d5dfe5cb59`. Leídas sin modificar: `origin/equipo-a/motor` = `035b7c04266bfab2c0b4cdb6d6e6dd95516a0225` y `origin/equipo-b/integracion` = `a15f9ae1847b0b402b2d43245affc93176116b32`. Ninguna de las dos ramas modifica `contracts/`.
**Criterio de las resoluciones:** ante la duda, la opción más restrictiva y determinista; nada que pueda ampliar visibilidad; lo que hoy no se extrae se admite vacío o `None` en B02.4 y se asigna a B04/B05.

## 0. Versión y compatibilidad

**1.2.0 (MINOR)**, decidido (D1): la orden dispone versión menor si puede mantenerse la compatibilidad, y se mantiene.

| Cambio | Clase según `contracts/README.md` §5 |
|---|---|
| Campos nuevos, todos opcionales y con valor por defecto que **no amplía** nada (`None` ⇒ «sin declarar» ⇒ denegación) | MINOR |
| Valores nuevos de enumeración (`TemporalPrecision`, `AttributionKind`, `IdentityOp`, `CorrectionOp`) y prefijos de id nuevos | MINOR |
| Códigos de error nuevos y reglas nuevas de `validar_lote` o de validadores que solo afectan a campos nuevos | MINOR |
| Métodos nuevos u opcionales en `CandidateLookup` y `KnowledgeWriter` (mismo patrón que `find_contextual` en 1.1.0) | MINOR |
| `ClaimView.evidences` admite 0 elementos con fuente de revelación (§5.7): relaja, no rechaza | MINOR |
| **Fórmula de `clave_logica_afirmacion`**: la clave de dos proposiciones distintas deja de coincidir | MINOR (justificación abajo) |

La clave lógica cambia de **valor**, no de **significado**: su definición («misma afirmación lógica ⇒ misma clave») se mantiene; se corrige que la 1.1.0 la incumplía (dos valores de texto distintos del mismo atributo colisionaban). No hay claves persistidas: el escritor canónico es de B06 (no iniciado) y el único consumidor actual es la deduplicación interna del motor (`engine/s9k_engine/engine.py`, `deduplicar`), que ya sortea el defecto añadiendo `original_text` por su cuenta. La clave se versiona (`VERSION_CLAVE_LOGICA = 2`) para que todo cambio futuro sea detectable y migrable (§4.3).

**Compatibilidad de carga:** un lote 1.1.0 se carga en 1.2.0 (mismo MAJOR, campos nuevos con defecto); un lote 1.2.0 **no** se carga en 1.1.0 (los DTO prohíben campos desconocidos). Productor y consumidor incorporan 1.2.0 a la vez desde `main` (DT-11).

## 1. Inventario V3 (solo lectura; nada se importa)

Rutas citadas como `legacy/v3/<ruta>@v3-archivada`. Todas las rutas del encargo existen.

### 1.1 Se conserva (principio o regla, reescrito en el contrato nuevo)

| Regla | Origen |
|---|---|
| Denegación por defecto; la ausencia o un valor inválido nunca equivale al ámbito o nivel más amplio; el ámbito se declara en positivo | `viewer/app/policies/engine.py` (reglas 0, 2b, 2c), `data-engine/app/knowledge_v3/writer/visibility.py` (`scope_props`) |
| Tri-estado de cada dimensión de autorización (valor / no aplica / ausente o inválido ⇒ denegar) | `viewer/app/policies/models.py` (`estado_de_entero_no_negativo`) |
| `known_from_session` = **desde cuándo puede revelarse**, distinto de la sesión a la que pertenece el texto; `0` es una declaración positiva y nunca un valor por defecto | `docs/v3/59-sesion-de-revelacion-hasta-neo4j.md`, `writer/visibility.py` (`revelacion_props`), `viewer/tests/test_t1_party_t2_revelacion.py` |
| El grupo no es una ACL: es fuente de concesiones materializadas para los miembros de ese momento | `viewer/app/policies/engine.py` (regla 5 retirada), `viewer/tests/test_t1_party_t2_revelacion.py` |
| El conocimiento de un personaje no salta la barrera de la sesión de revelación | `viewer/app/policies/engine.py` (regla 4) |
| `deny` terminal y absoluto, también frente a administración | `docs/v3/51-m5b0-knowledge-visibility-contrato.md` §3, `viewer/tests/test_visibility_contract_adapter.py` |
| Llaves independientes para el nivel del director y para el secreto, y la del director limitada a su partida | `viewer/app/policies/models.py` (R-1, R-2), `viewer/tests/test_r1_narrador_separado_de_secreto.py`, `test_r2_narrador_*.py` |
| Lo no visible no se cuenta ni se pagina ni aparece en búsquedas; no visible por id ⇒ 404 indistinguible de inexistente | `viewer/app/authz/filtered_provider.py`, `viewer/tests/test_authz_filtered_provider.py` |
| Una relación es visible solo si lo son sus dos extremos y ella misma | `viewer/app/policies/engine.py` (`filter_edges`) |
| Invariante 1: el resolutor nunca fusiona entre partidas. Invariante 2: escribir cruzando ámbitos es error duro | `docs/v3/49-multipartida-diseno.md` §3, `data-engine/app/tests/test_m2_partida_isolation_adversarial.py`, `test_integracion5_dos_partidas_neo4j_real.py` |
| Una migración de visibilidad nunca amplía; una relación hereda lo más restrictivo de sus extremos | `viewer/app/policies/visibility_migration.py` |
| Tiempo de registro, validez en el mundo y tiempo del acontecimiento son ejes distintos; historia append-only | `data-engine/app/knowledge_v3/ledger/temporal.py`, `ledger/assertions.py` |
| La existencia de una partida es la del par (bóveda, partida) declarado; conceder acceso no crea existencia; la identidad la da la carpeta, no el propio documento | `viewer/app/authz/existencia.py`, `viewer/app/partida_manifest_contract.py` |
| «Ver como personaje»: solo lectura, auditado y con la misma proyección | `viewer/app/authz/simulation.py` |

### 1.2 Se adapta

| V3 | 1.2.0 | Origen |
|---|---|---|
| `known_by` (lista de personajes en el nodo) | Proyección de `Concesion` no revocadas, por elemento, destinatario y ámbito | `contracts/knowledge-visibility/v1/model.py`, `viewer/app/policies/models.py` (`known_by_of`) |
| `known_from_session` por nodo y por corrida | `Concesion.desde_sesion_orden`, **por destinatario**, procedente de una `Revelacion` | `writer/visibility.py`, `docs/v3/59` («carencia que queda abierta») |
| Niveles `player/narrator/secret/reference/deny` (+ `can_view_future`) | `NivelVisibilidad` de 12 valores (§5.1) | `contracts/knowledge-visibility/v1/` |
| Dos capas `juego`/`partida` (`scope`, `partida_id`) | `AmbitoRef` con niveles opcionales y cadena de ancestros | `docs/v3/49` §0-§2, `writer/visibility.py` |
| Defecto del escritor `secret` para lo no declarado | `pendiente_clasificacion`: igual de cerrado, pero distinguible de una decisión | `writer/visibility.py` (`DEFAULT_LEVEL`) |
| `IDENTITY_FIELDS` del ledger (`valid_from` sí; sin valor, modalidad ni atribución) | Clave lógica v2 con vigencia explícita (§4) | `ledger/assertions.py` (`logical_identity`) |
| Filtro «hasta la sesión N» por `session_index` | Tope por sesión de **revelación**, por eje de sesiones; la sesión de origen es otra dimensión | `viewer/app/graph_temporal.py` |

### 1.3 Se sustituye o se descarta

| V3 | Motivo | Origen |
|---|---|---|
| Contrato adyacente `knowledge-visibility/v1` | Un solo contrato: se integra en `s9k_contrato` | `contracts/knowledge-visibility/v1/`, `docs/v3/51` §5 |
| `admin_full` (bypass total) | Sin bypass de contenido; `denegado` absoluto (D4) | `viewer/app/policies/engine.py` (regla 1) |
| Registro sin ámbito tratado como capa compartida visible | Contrario a la denegación por defecto | `viewer/app/authz/scope.py` |
| `known_by_scope`, `known_by_party`, `known_publicly`, `known_by_users`, `knowledge_confidence` | Sustituidos por clasificación + concesiones; sin probabilidades inventadas | `docs/current/KNOWLEDGE_VISIBILITY_DESIGN.md` §4 |
| Relaciones de conocimiento (`HAS_SEEN`, `TELLS`…) como permiso | Son **contenido** (afirmaciones con predicado abierto); el acceso solo nace de una `Revelacion` | `docs/current/KNOWLEDGE_VISIBILITY_DESIGN.md` §3, §12 |
| `local_override_of` (divergencia local del lore) | Fuera de 1.2.0: la afirmación de partida coexiste con la general por ámbito distinto; el enmascarado en la web, en una versión posterior si se pide | `docs/v3/49` §2.5, §12 |

## 2. Modelo conceptual (normativo)

1. **Identidad ≠ visibilidad.** La clave lógica identifica la proposición; la clasificación y las concesiones deciden quién la ve. Ninguna entra en la otra.
2. **Privacidad documental ≠ visibilidad del conocimiento.** `PrivacyClass` (`publico/privado/reservado`) decide solo qué puede enviarse a proveedores de IA (`puede_enviar`, sin cambios). `NivelVisibilidad` decide quién ve el conocimiento. Son independientes, con una sola regla de catálogo que solo restringe (§5.2).
3. **Organización opcional.** Bóveda → (mundo | sistema | obra | ambientación) → campaña → partida. Cada nivel es opcional; una novela usa solo la raíz de la bóveda u `obra`. Sesión, grupo, usuario y personaje **no** son ámbitos: son momentos y sujetos de concesión.
4. **Cinco dimensiones temporales independientes** (§3): tiempo del mundo, vigencia, sesión de origen, momento de revelación por destinatario y tiempo de registro.
5. **El motor (A) transporta y propone; nunca concede ni escribe en Neo4j.** Las concesiones las materializa **solo el escritor de B**, con reglas deterministas (§5.6).
6. **Conocimiento narrativo ≠ permiso administrativo.** Lo que un personaje ha llegado a saber (concesión) no se olvida al salir del grupo ni al cambiar de usuario; solo se anula si la concesión era **incorrecta** (revocación, caso N). Los permisos administrativos (vínculo usuario-personaje, rol de director, pertenencia a una partida, permisos de referencia, secreto, futuro, clasificación o administración) son revocables en cualquier momento: revocarlos quita el acceso de la persona a esa perspectiva, no el conocimiento del personaje. Un cambio de membresía de grupo o de participantes de una sesión solo afecta a materializaciones posteriores; lo ya materializado solo cambia por corrección explícita.

## 3. Temporalidad

| Dimensión | Qué es | Dónde vive | Quién la fija |
|---|---|---|---|
| Tiempo del mundo | **Cuándo ocurrió** el acontecimiento en el mundo narrado | `Claim.valid_time`, `Event.time`, `TypedValue.temporal` | A, solo desde el texto |
| Vigencia | **Durante qué periodo es válida** una afirmación o un estado del mundo (cargo de 1302 a 1305; relación que empieza y termina) | `Claim.vigencia` (nuevo) | A, solo desde el texto |
| Sesión de origen | Sesión de juego a la que pertenece el documento o fragmento | `SourceChunk.session_id`/`session_order` | B (catálogo/carpeta) |
| Momento de revelación | Desde qué sesión puede ver **cada destinatario** un elemento | `Revelacion.session_order` → `Concesion.desde_sesion_orden` | Escritor B |
| Tiempo de registro | Cuándo lo supo el sistema y la historia del registro (publicado, reemplazado por otra versión del documento, retractado o corregido) | `KnowledgeBatch.created_at`, `PublicationReceipt.published_at`, `PublishedState`, `registrado_en`/`registro_cerrado_en` en vistas | Código y escritor B |

Reglas: las cinco dimensiones no se sustituyen entre sí; nunca se usa el tiempo de registro ni una sesión (origen o revelación) como tiempo del mundo o vigencia; nunca se convierte al gregoriano salvo equivalencia inequívoca en la fuente; siempre se conservan la expresión original y la precisión. `PublishedState.vigente` designa el estado del **registro**, no la vigencia en el mundo; las vistas lo etiquetan «registro en vigor».

**Regla de colocación [ORG]** (`valid_time` conserva el nombre por compatibilidad):

| Objeto | Tiempo | Va a |
|---|---|---|
| `Event` y sus participaciones | cualquiera | `valid_time` / `Event.time` |
| Afirmación | intervalo, o inicio o fin («desde», «hasta») | `vigencia` |
| Afirmación | puntual | `valid_time` |

En B02.4, `open_end = False` siempre y **no se infiere nada** (ni fines abiertos ni vigencias ausentes); lo que hoy no se extrae va vacío y su extracción es de B04/B05.

### 3.1 `TemporalValue` ampliado (`comun.py`, organizador)

Sirve para tiempo del mundo y vigencia. Las reglas nuevas solo afectan a campos o valores nuevos: ningún dato 1.1.0 se rechaza.

| Campo | Tipo | Oblig. | Defecto | Regla |
|---|---|---|---|---|
| `precision` | `TemporalPrecision` + `anio`, `periodo`, `duracion`, `orden_narrativo`, `orden_sesion` | sí (existente) | — | — |
| `calendar_kind` | `TipoCalendario`: `gregoriano`, `historico_no_gregoriano`, `ficticio`, `desconocido` | no | `None` | Coherencia con `calendar` (validador del DTO, solo si `calendar_kind` no es `None`): `gregoriano` ⇔ `calendar = "gregoriano"`, y `start`/`end` con forma ISO 8601 (año, año-mes o fecha); `desconocido` ⇔ `calendar = "desconocido"`; `ficticio`/`historico_no_gregoriano` ⇒ `calendar ∉ {gregoriano, desconocido}` y `start`/`end` literales, sin convertir |
| `granularity` | `Granularidad`: `instante`, `dia`, `mes`, `estacion`, `anio`, `decada`, `siglo`, `era`, `sesion`, `desconocida` | no | `None` | **Obligación del motor** (nunca más fina que lo escrito; no se completan día ni mes), medida por B; no es regla de `validar_lote` |
| `open_end` | `bool` | no | `False` | Vigencia que sigue abierta («desde 1302»): `start` sin `end`. En B02.4 siempre `False` |
| `period_entity_id` | `ObjId` (`ent`) | no | `None` | `periodo` ⇒ `period_entity_id` u `original_text` |
| `relative_anchor` | `AnclaRelativa`: `presente_narrativo`, `presente_sesion`, `objeto` | no | `None` | Con `relativa`: `relation` obligatoria; `relative_to_id` obligatorio **solo** si el ancla es `objeto`. Ancla `None` ⇒ regla 1.1.0 (`relative_to_id` + `relation`) |
| `offset` | `Duracion` | no | `None` | Solo con `relativa` («cinco años antes de…») |
| `duration` | `Duracion` | no | `None` | `duracion` ⇒ obligatorio; no implica `start`/`end` |
| `narrative_index` | `int ≥ 0` | no | `None` | `orden_narrativo` ⇒ `narrative_index` o (`relative_to_id` + `relation`) |
| `session_id`, `session_order` | `ObjId` (`ses`), `int ≥ 0` | no | `None` | Van juntos. `orden_sesion` ⇒ obligatorios: el texto sitúa el **acontecimiento** durante esa sesión de juego (no basta con que el fragmento sea de esa sesión) |

`Duracion` (nuevo): `amount: float ≥ 0 | None`, `unit: str` (literal, mín. 1), `original_text: str` (mín. 1), `approximate: bool = False`.

`periodos_comparables(a, b) -> "solapan" | "disjuntos" | "indeterminado"` (`comun.py`): pura; `indeterminado` si los calendarios difieren, alguno no es comparable sin conversión o falta un extremo. Una contradicción solo es `incompatibles` con vigencias que `solapan` (o ambas ausentes); con `disjuntos` son estados sucesivos; con `indeterminado`, `temporal` y sin descartar ninguna.

Reglas de `validar_lote` (códigos nuevos, §5.1):
- `TIEMPO_SIN_EXPRESION_ORIGINAL`: temporalidad con `precision ≠ desconocida` sin `original_text`.
- `TIEMPO_DE_INGESTA`: `start` o `end` coincide, **a la granularidad del valor** (año con año, año-mes con año-mes, fecha con fecha), con `created_at` del lote o del fragmento, **y** ninguna secuencia de dígitos del valor aparece en `original_text`.

### 3.2 Ejemplo normativo: el asesinato (orden)

Un asesinato ocurrió cinco años antes del presente de la partida. Muerte conocida en la sesión 1, carta en la 4, asesino en la 7, motivo en la 10.

| Elemento | Tiempo del mundo | Sesión de origen | Revelación |
|---|---|---|---|
| E «asesinato de V» (evento) | `relativa`, `relative_anchor = presente_narrativo`, `relation = antes`, `offset` 5 años; `original_text` «hace cinco años» | La del fragmento que lo narra | — |
| C1 «V murió» | el de E | 1 | Grupo presente, sesión 1 |
| C2 «existe una carta de V» + su contenido | el de la carta | 4 | Quien la lee, sesión 4 |
| C3 «A asesinó a V» | el de E | notas del director (`secreto`) o 7 | Personaje X, sesión 7 |
| C4 «A lo hizo por M» | el de E | notas del director o 10 | Quien lo descubra, sesión 10 |

Con tope 6, X ve C1 y C2 y no C3; con tope 7 ve C3; nadie más ve C3 sin concesión propia. Ninguna sesión es el tiempo del mundo de E. C3 y C4 son `secreto` hasta su revelación y quedan excluidas de la revelación automática (§5.6.3). Una reingesta no cambia ninguna sesión de revelación (caso M).

## 4. Clave lógica de afirmación (v2)

### 4.1 Campos nuevos que entran en la identidad

- `Claim.vigencia: TemporalValue | None = None` (A): vigencia **explícita** en la fuente. Dos afirmaciones con vigencias explícitas distintas son proposiciones distintas; una vigencia ausente no se inventa ni se rellena.
- `Claim.qualifiers: list[Calificador] = []` (A). `Calificador`: `code: CodigoSemantico`, `label_es: str`, y exactamente uno de `entity_id: ObjId` o `value: TypedValue`. Todo calificador es identitario (cargo «en» un lugar, «como» una función, condición, grado); lo que no distingue proposiciones no va aquí.
- `Attribution.stance: Postura | None = None` (A). `Postura`: `afirma`, `cree`, `sospecha`, `rumorea`, `supone`. `AttributionKind` gana `rumor` (voz común sin hablante identificable).
- Ámbito: el del lote (`KnowledgeBatch.ambito`, §5.3).

### 4.2 Fórmula (normativa; `publicacion.py`, B)

```python
VERSION_CLAVE_LOGICA = 2

def clave_logica_afirmacion(claim: Claim, ambito_id: str | None = None) -> str:
    vault = vault_de(claim.claim_id)
    ambito = ambito_id or ambito_raiz(vault)            # ids.py; el escritor pasa SIEMPRE el del lote
    s, o = claim.subject_id, objeto_canonico(claim)     # entidad o valor_canonico(object_value)
    if claim.symmetric and claim.object_entity_id:
        s, o = sorted([s, o])
    material = {
        "v": 2, "b": vault, "a": ambito,
        "s": s, "p": claim.predicate.code, "o": o, "sym": claim.symmetric,
        "pol": claim.polarity, "mod": claim.modality,
        "attr": atribucion_canonica(claim.attribution),
        "t": tiempo_canonico(claim.valid_time),
        "vig": tiempo_canonico(claim.vigencia),
        "q": sorted(calificador_canonico(q) for q in claim.qualifiers),
    }
    return "sha256:" + sha256(json.dumps(material, sort_keys=True, ensure_ascii=False))
```

Funciones auxiliares (`comun.py`, organizador; deterministas, sin modelos, sin reglas de idioma):

- `atribucion_canonica(a)`: `None` si no hay atribución; si no, `{"k": kind, "e": speaker_entity_id, "st": postura}` sin `verb_es`, donde `postura = stance`, salvo que `stance` sea `None` y `kind ∈ {narrador, documento}`, en cuyo caso `afirma`. Para `personaje`, `fuente` y `rumor`, `None` se queda `None` (no se supone que afirma).
- `normalizar_texto(t)`: NFC, `casefold`, espacios colapsados, sin comillas ni puntuación en los extremos. **Conserva** tildes y orden de palabras.
- `valor_canonico(v)`: `{"k": kind, ...}` con `texto`/`enumerado` → `normalizar_texto(original_text)`; `numero` → número canónico (`repr` de `float`, sin `.0`); `cantidad` → número canónico + `normalizar_texto(unit)` (**sin conversión de unidades**); `booleano` → `true`/`false`; `fecha` → `tiempo_canonico(temporal)`. `text_es` nunca entra (lo genera un modelo).
- `tiempo_canonico(t)`: todos los campos estructurados de §3.1 (`precision`, `calendar_kind`, `calendar` normalizado, `start`, `end`, `open_end`, `granularity`, `relation`, `relative_anchor`, `relative_to_id`, `period_entity_id`, `offset`, `duration`, `narrative_index`, `session_id`) y **además** `normalizar_texto(original_text)` cuando no hay ningún dato estructurado. Así «1204» y «el año 1204» con `start = 1204` coinciden, y dos expresiones vagas distintas no colisionan.
- **Correcciones de la revisión independiente (prevalecen sobre los tres puntos anteriores):**
  - `normalizar_texto` conserva el guion que es signo de un número («-5») o va pegado al final («B-»), y no vacía un texto formado solo por signos.
  - Toda unidad declarada entra en la identidad, también con `numero`. En un símbolo de hasta 3 caracteres la caja distingue (mW ≠ MW).
  - `TypedValue.comparator` (opcional) distingue «al menos 12» de «12».
  - `start` y `end` conservan el signo del año y pierden los ceros a la izquierda.
  - Lo no declarado y su equivalente explícito coinciden: `calendar_kind` ausente o `desconocido`, `gregoriano` deducido de `calendar`, granularidad igual a la que ya muestra la fecha, y una fecha exacta que solo da el año.
  - La mención literal de un hablante sin resolver (`Attribution.speaker_text`) entra en la atribución.
  - `VERSION_CLAVE_LOGICA` sigue en 2: ninguna clave v2 se ha persistido.

**Excluidos a propósito:** `claim_id`, evidencias, `decision`, `contradicts`, `predicate.label_es`, `predicate_original`, `text_es`, `verb_es`, y todo lo de visibilidad: clasificación, concesiones, revelaciones, sesión de origen y registro. Dos evidencias de la misma proposición (también en sesiones o reingestas distintas) se consolidan; dos proposiciones distintas no; el mismo cargo en dos vigencias explícitas distintas son dos hechos sucesivos, no una contradicción (§3.1).

**Hecho con tiempo frente al mismo hecho sin tiempo:** claves distintas; la clave no subsume. La subsunción (el hecho sin tiempo queda ligado como «precisado por» el que lo tiene, sin fundirse ni ampliar visibilidad) es una regla del escritor en B06; el comparador de B no la cuenta como duplicado del motor.

### 4.3 Migración de claves e ids

Situación medida: **no hay claves publicadas por el producto nuevo** (sin escritor hasta B06). El grafo de producción de la versión anterior **no se migra ni se recalcula**: tiene su propio esquema de ids (V3) y queda fuera de este contrato.

Requisitos para el escritor (B06), para que esta y cualquier futura migración sea posible:

1. Persistir por afirmación `clave_logica`, `clave_logica_version` y la versión de instrucciones del extractor (`EngineInfo.instructions_version`, §5.3) y, por cada apoyo, la afirmación del lote completa (`claim_id` del lote y su contenido identitario), no solo la evidencia.
2. El id canónico publicado de una afirmación es el `claim_id` del primer lote que la publicó y **no se recalcula**. Una fusión de entidades recalcula la clave con el id superviviente y guarda la anterior en `claves_anteriores`.
3. Herramienta `migrar_claves` (B06), `--simular` por defecto; agrupa los apoyos por la clave nueva:
   - **1:1:** solo se reescribe la clave.
   - **Separación** (una clave antigua → varias nuevas): el id se queda en el grupo con el apoyo registrado antes, desempate por `evidence_id`; los demás reciben id nuevo determinista y `separada_de`; las concesiones de la afirmación original se replican en cada parte, nunca se amplían.
   - **Unión** (varias claves antiguas → una nueva; p. ej. unidades en distinta caja o calendario normalizado): el id superviviente es el del apoyo registrado antes; los demás quedan como `unida_a`. La unión **nunca amplía** concesiones ni visibilidad: cada evidencia conserva su clasificación y cada concesión sigue ligada a su afirmación de origen, de modo que solo da acceso a las evidencias que ya eran visibles para su beneficiario.
4. **Reclasificar el ámbito** (p. ej. de cuarentena a partida) cambia la clave: es una migración explícita, trazable (autor, motivo, clave anterior) y con las mismas garantías.
5. **Idempotente:** solo toca registros con `clave_logica_version` o ámbito distintos del destino; una segunda ejecución no cambia nada. **Verificable:** antes y después, número de apoyos, cada evidencia en exactamente una afirmación, manifiesto `evidence_id → clave` reproducible y comparación con la simulación; una transacción por bóveda; la clave anterior queda en `claves_anteriores` para deshacer.
6. Ejecutarla sobre datos publicados requiere autorización expresa del propietario (AGENTS.md §4).

## 5. Cambios por archivo del contrato

### 5.1 `comun.py`, `ids.py`, `errores.py`, `version.py` — organizador

- `ids.py`: prefijos `amb` (ámbito), `ses` (sesión), `grp` (grupo), `mem` (membresía), `usr` (usuario de la web), `rev` (revelación), `con` (concesión), `rvc` (revocación de concesión), `rvp` (revelación propuesta); el personaje es una entidad (`ent`). `ambito_raiz(vault_id) = derive_id("amb", vault_id, "raiz")`. `sesion_id(vault_id, ambito_id, orden) = derive_id("ses", vault_id, ambito_id, str(orden))`.
- `comun.py`:
  - `NivelVisibilidad`: `general`, `referencia`, `campana`, `partida`, `grupo`, `personaje`, `usuario`, `director`, `secreto`, `futuro`, `pendiente_clasificacion`, `denegado`.
  - Orden parcial de restricción: cadena `general < campana < partida < grupo < personaje`; `general < referencia`; `general < usuario`; `director < futuro`; `director < secreto`; todo `< pendiente_clasificacion < denegado`. `comparar_restriccion(a, b)` devuelve `menor`, `igual`, `mayor` o `incomparable`. `combinar_restrictivo(*niveles)` (uso interno del escritor) devuelve el más restrictivo y, ante incomparables, `pendiente_clasificacion`; nunca el más permisivo. En la salida del motor, una propuesta incomparable con su fuente es `VISIBILIDAD_AMPLIADA` (§5.5).
  - `NivelAmbito`: `boveda`, `mundo`, `sistema`, `obra`, `ambientacion`, `campana`, `partida`. `AmbitoRef`: `ambito_id: ObjId` (`amb`), `nivel: NivelAmbito`, `cadena: list[ObjId]` (ancestros desde la raíz, sin el propio, máx. 8). Reglas: misma bóveda en todos; `boveda` ⇒ cadena vacía; `campana`/`partida` son particulares, el resto general.
  - `TipoElemento`: `entidad`, `nombre`, `alias`, `atributo`, `relacion`, `evento`, `participante`, `equivalencia_identidad`, `afirmacion`, `descripcion`, `evidencia`, `documento`, `fragmento`, `imagen`, `region`. `ElementoRef`: `tipo`, `id: ObjId`, `subclave: str | None`. `subclave` es obligatoria para `nombre` y `alias` (`sha256` de `normalizar_texto(texto)`, 32 hex) y para `descripcion` (el `NivelVisibilidad` de esa descripción: una por nivel); prohibida en los demás tipos.
  - `TemporalValue`, `Duracion`, `AnclaRelativa`, `periodos_comparables`, `Calificador`, `Postura`, `normalizar_texto`, `valor_canonico`, `tiempo_canonico`, `atribucion_canonica` (§3.1, §4).
- `errores.py`: `AISLAMIENTO_AMBITO`, `TIEMPO_SIN_EXPRESION_ORIGINAL`, `TIEMPO_DE_INGESTA`, `VISIBILIDAD_AMPLIADA`, `EQUIVALENCIA_EXPUESTA`, `REVELACION_INDEBIDA`, `CLASIFICACION_INVALIDA`, con mensaje en castellano.
- `version.py`: `1.2.0`. `contracts/README.md`: registro de versiones y tabla de §2. Esquemas y ejemplos se **regeneran** (nuevos: `revelacion`, `concesion`, `revocacion_concesion`, `sesion`, `grupo`, `membresia`, `estado_elemento`, `contexto_lector`; ejemplos sintéticos y neutrales `source_chunk_partida`, `knowledge_batch_partida` con una revelación propuesta, `revelacion_grupal`).

### 5.2 `fuente.py` — B

`SourceChunk` (todos opcionales):

| Campo | Tipo | Defecto | Regla |
|---|---|---|---|
| `ambito` | `AmbitoRef \| None` | `None` | Desde 1.2.0, B lo declara siempre (raíz si la bóveda no se organiza). `None` solo por compatibilidad: el escritor lo trata como cuarentena (`pendiente_clasificacion`). Ids de la misma bóveda (`AISLAMIENTO_BOVEDA`) |
| `session_id`, `session_order` | `ObjId` (`ses`), `int ≥ 0` | `None` | Juntos; solo si `ambito.nivel ∈ {campana, partida}`. Sesión de **origen**: nunca tiempo del mundo, vigencia ni revelación |
| `visibilidad_documental` | `NivelVisibilidad \| None` | `None` ⇒ `pendiente_clasificacion` | Clasificación del conocimiento del documento (carpeta, catálogo o persona) |

**Regla de catálogo** (validador del DTO, solo sobre el campo nuevo): `visibilidad_documental ∈ {secreto, director, futuro}` ⇒ `privacy ∈ {privado, reservado}`. Solo restringe el envío a proveedores; nunca lo amplía.

**`chunk_id` no incluye el ámbito**, y no hace falta para la idempotencia: el fragmento identifica texto y posiciones, que no cambian al reclasificar; la idempotencia del conocimiento la da la clave lógica, que sí incluye el ámbito; un documento pertenece a un solo ámbito a la vez; y la reclasificación es una migración explícita (§4.3.4). Para que no se reutilice un resultado con el ámbito anterior, **la clave de checkpoint y la de caché de B incluyen el ámbito y la clasificación**.

`VisualRegion.visibilidad: NivelVisibilidad | None = None`: una región puede ser más restrictiva que su fragmento; la efectiva es `combinar_restrictivo(fragmento, región)`.
`PriorContext`: solo fragmentos de la cadena de ámbitos del fragmento y con clasificación igual o menos restrictiva que la suya (lo comprueba `validar_lote` con el mapa de fragmentos: `AISLAMIENTO_AMBITO`, `VISIBILIDAD_AMPLIADA`).

### 5.3 `conocimiento.py` — A

| Objeto | Campo | Tipo | Defecto | Regla |
|---|---|---|---|---|
| `KnowledgeBatch` | `ambito` | `AmbitoRef \| None` | `None` | Igual al de **todos** los fragmentos procesados; un lote = un ámbito (`AISLAMIENTO_AMBITO`) |
| `KnowledgeBatch` | `revelaciones_propuestas` | `list[RevelacionPropuesta]` | `[]` | §5.3.1; vacía en B02.4 |
| `EngineInfo` | `instructions_version` | `str \| None` | `None` | Versión de instrucciones del extractor; el escritor la persiste con la clave |
| `Claim` | `vigencia` | `TemporalValue \| None` | `None` | §3, §4.1 |
| `Claim` | `qualifiers` | `list[Calificador]` | `[]` | §4.1 |
| `Attribution` | `stance` | `Postura \| None` | `None` | `AttributionKind.rumor` nuevo |
| `Entity`, `Alias`, `Claim`, `Event`, `IdentityOperation` | `restriccion_propuesta` | `RestriccionPropuesta \| None` | `None` | Solo **restringe** (§5.5) |
| `Entity` | `description_evidence_ids` | `list[ObjId]` | `[]` | Evidencias usadas para `description_es`; vacío ⇒ el escritor la clasifica con lo más restrictivo de **todas** las evidencias de la entidad |
| `IdentityOp` | valor `equivalencia` | — | — | Entre exactamente **2** `entity_ids` distintos, que **siguen separados**, con su propia visibilidad. No puede coexistir en el lote con un `fusionar` sobre el mismo par |

`RestriccionPropuesta`: `nivel: NivelVisibilidad` (nunca `denegado`), `origen` (`heredada_de_fuente`, `indicada_en_texto`, `modelo`), `reason_code`, `reason_es`, `evidence_ids` (obligatorias si `origen = modelo`).

Regla `EQUIVALENCIA_EXPUESTA`: un `fusionar` sustentado solo por evidencias más restrictivas que las de alguna entidad fusionada debe proponerse como `equivalencia`. Fusionar revelaría el alias secreto a todo el que ve la entidad pública.

**Comportamiento del motor (obligación de A, no del validador):** el motor filtra antes de emitir. Un elemento que violaría una regla (ámbito ajeno, restricción ampliada, equivalencia expuesta, revelación indebida) no se emite: queda en cuarentena con una `Issue` (`code` y motivo) y el lote sigue siendo válido. La caché de respuestas del motor se separa por ámbito y por clasificación del lote.

**Rumores y creencias.** Lo que cree, sospecha o rumorea alguien es una afirmación distinta de la verdad (atribución y postura en la clave), y coexiste con ella. La evolución por personaje se representa como contenido: «X cree R» con su `vigencia` (p. ej. `orden_sesion` 2 → 7) y, aparte, la concesión de la verdad a X desde la sesión 7. Ninguna concesión de un rumor arrastra la de la verdad.

**Identidades secretas** (ejemplo de la orden: Akira / El Cuervo). Son dos entidades con sus nombres y evidencias; la `IdentityOperation` `equivalencia` entre ellas lleva su clasificación (`secreto` o `director`). El motor puede resolverla si tiene evidencia, pero el escritor no fusiona: quien no tiene concesión sobre la equivalencia ve dos entidades sin alias cruzados ni identificadores comunes; quien la tiene las ve unidas.

#### 5.3.1 `RevelacionPropuesta` (A identifica y propone; nunca concede)

| Campo | Tipo | Regla |
|---|---|---|
| `proposal_id` | `ObjId` (`rvp`) | Determinista: sesión + **identidad lógica** de los elementos (clave lógica v2 para afirmaciones; tipo, id y subclave para los demás) + destinatario normalizado. Lo calcula `validacion.proposal_id_de`; si no coincide, `REVELACION_INDEBIDA`. Nunca de `claim_id`: una reingesta da la misma propuesta |
| `elementos` | `list[ElementoRef]` (mín. 1) | Del lote o referenciados |
| `destinatario` | `tipo` (`personaje`, `grupo`, `participantes_sesion`; **nunca `usuario`**, que es una persona real y no se infiere del texto), `entity_id` o `grupo_id` (si resuelto), `texto` literal, `resolution` (`resuelta`, `no_resuelta`, `ambigua`) | `participantes_sesion` = todos los participantes autorizados de la sesión |
| `session_id`, `session_order` | `ObjId`, `int ≥ 0` | Los del fragmento si el texto narra la comunicación en esa sesión; si no, `None` |
| `comunicacion` | `inequivoca`, `ambigua`, `no_determinada` | La proposición que se verifica es «X comunicó R a D»; `inequivoca` solo si esa proposición está sustentada. Su extracción y verificación son de B04/B05 |
| `evidence_ids` | `list[ObjId]` (mín. 1) | Ancladas |
| `decision` | `Decision` | `REVELACION_INDEBIDA` si `auto_accepted = true`, si `decided_by = humano` en salida del motor o si el destinatario es `usuario` |

### 5.4 `motor.py` — A

- `EngineContext.ambito: AmbitoRef | None = None` y `EngineContext.nivel_lote: NivelVisibilidad | None = None` (clasificación de los fragmentos del lote). Los fija B y coinciden con los fragmentos.
- **Entrada:** fragmentos de ámbitos distintos en una misma llamada a `process`, o distintos del de `EngineContext`, se **rechazan** con `AISLAMIENTO_AMBITO`, igual que `AISLAMIENTO_BOVEDA`: sin partición silenciosa.
- `AlcanceConsulta` (nuevo): `vault_id`, `ambito_id`, `cadena`, `nivel_lote`.
- `CandidateLookup.find`, `get` y `find_contextual` ganan `*, alcance: AlcanceConsulta | None = None`. B devuelve solo entidades, alias, evidencias y equivalencias **de la cadena de ámbitos** (nunca de una partida hermana) y **visibles al nivel del lote**: los permisos se aplican antes de recuperar. `None` ⇒ solo la raíz y `general`, nunca todo.
- `EntityCandidate`: `ambito_id: ObjId | None = None` (ámbito de nacimiento), `nivel_visibilidad: NivelVisibilidad | None = None` (`None` ⇒ `pendiente_clasificacion`), `equivalent_entity_ids: list[ObjId] = []` (equivalencias visibles en el alcance) y `privacy: PrivacyClass = reservado` (propuesta R2.6 de B, confirmada).

### 5.5 `validacion.py` — A

Añade a `validar_lote` las reglas de §3.1, §5.2, §5.3 y §5.3.1 con sus códigos, y además:
- `VISIBILIDAD_AMPLIADA`: `restriccion_propuesta` menos restrictiva que la fuente más permisiva que sustenta el elemento, o **incomparable** con ella.
- `CLASIFICACION_INVALIDA`: el motor propone `denegado`, o una `restriccion_propuesta` con `origen = modelo` sin `evidence_ids`.
- `equivalencia` con un número de entidades distinto de 2, con entidades repetidas o junto a un `fusionar` del mismo par ⇒ `ESQUEMA_INVALIDO` (validador del DTO) o `EQUIVALENCIA_EXPUESTA` (lote).

Lo que el validador no puede ver sin el grafo (ámbito de nacimiento de una entidad referenciada, cruce entre partidas en una fusión con entidades publicadas) lo comprueba el escritor (§5.6) con los mismos códigos.

### 5.6 `publicacion.py` — B

- `clave_logica_afirmacion` v2 y `VERSION_CLAVE_LOGICA` (§4). El escritor la calcula **siempre** con el ámbito del lote.

#### 5.6.1 Catálogo: `Sesion`, `Grupo`, `Membresia`

- `Sesion`: `session_id` (`ses`, determinista: bóveda + ámbito + orden), `ambito_id` (campaña o partida), `orden: int ≥ 0` (**único por ámbito**), `titulo`, `fecha_juego: date | None` (fecha real de la partida: **no** es tiempo del mundo), `compartida: bool = False`, `participantes_autorizados: list[ObjId]` (personajes), `registrada_por`, `registrada_en`.
- **Ejes de sesiones:** cada ámbito con sesiones tiene su propio eje. El tope del lector se refiere a las sesiones de **su partida**; las sesiones de campaña se ordenan en su propio eje y solo se comparan con un tope de campaña declarado en el contexto. Una concesión cuyo eje no tiene tope en el contexto se deniega.
- `Grupo`: `grupo_id` (`grp`, determinista: bóveda + ámbito + nombre normalizado), `ambito_id`, `nombre`, `registrado_por`, `registrado_en`, `estado` (`vigente`, `anulado`).
- `Membresia`: `membresia_id` (`mem`), `ambito_id`, `grupo_id`, `personaje_id`, `desde_sesion_orden: int ≥ 0`, `hasta_sesion_orden: int | None` (**exclusivo**; `None` = abierta), `registrada_por`, `registrada_en`, `estado` (`vigente`, `anulada`). Prohibidas las membresías vigentes **solapadas** del mismo personaje en el mismo grupo.
- Editar participantes, membresías o grupos **después** de materializar no cambia las concesiones ya hechas: solo produce correcciones explícitas (revelación corregida o revocación).

#### 5.6.2 `Revelacion`, `Concesion`, `RevocacionConcesion`

- `Revelacion` (`schema_version`): `revelacion_id` (`rev`), `vault_id`, `ambito_id` (campaña o partida, obligatorio), `elementos: list[ElementoRef]` (mín. 1, explícitos: ninguna expansión automática a alias, equivalencias ni extremos; en la revelación manual la web propone el cierre mínimo y una persona lo confirma), `destinatario: Destinatario` (`personaje | grupo | participantes_sesion | usuario` + id), `session_id`/`session_order` (obligatorios si el ámbito tiene sesiones; `0` solo declarado), `concedida_por: str` (usuario de la web o `regla:sesion_compartida`), `fuente` (`evidence_ids`, `document_id` o `nota_es`; al menos uno), `procedencia` (`manual`, `propuesta_aceptada`, `regla_sesion_compartida`, `importada`), `propuesta_id` (obligatorio salvo `manual`), `registrada_en`, `estado` (`vigente`, `corregida`, `revocada`), `corrige_a`, `revoca_a`, `motivo_es`, `miembros_materializados: list[ObjId]` (lo rellena el escritor).
- `Concesion` (**inmutable, solo se añade**): `concesion_id` (`con`, determinista: revelación + elemento + beneficiario), `vault_id`, `ambito_id` (la concesión solo vale dentro de ese ámbito y sus descendientes; nunca en una partida hermana), `elemento`, `beneficiario` (`personaje | usuario`), `revelacion_id`, `desde_sesion_orden: int | None`, `registrada_en`.
- `RevocacionConcesion` (inmutable, solo se añade): `revocacion_id` (`rvc`), `concesion_id`, `causa` (`concesion_incorrecta`, `revelacion_corregida`, `revelacion_revocada`), `revocada_por`, `revocada_en`, `motivo_es`. Una concesión es efectiva si no tiene revocación. **Corregir o revocar una revelación revoca en cascada todas sus concesiones** (una `RevocacionConcesion` por cada una) y, si se corrige, la revelación nueva materializa las suyas; el historial completo se conserva. La revocación anula una concesión incorrecta; no es olvido narrativo.
- **`desde_sesion_orden = None`** (fijado de forma restrictiva): solo es válido si el ámbito de la concesión no tiene eje de sesiones. Con tope del lector en estado `valor` ⇒ denegar; con `no_aplica` ⇒ visible solo si el ámbito no tiene sesiones; con `ausente` ⇒ denegar. `desde_sesion_orden = N` con tope `no_aplica` o `ausente` ⇒ denegar.

#### 5.6.3 `materializar_concesiones` y revelación automática

`materializar_concesiones(revelacion, sesion, membresias, registrada_en) -> ResultadoMaterializacion(concesiones, pendiente)`: pura e idempotente (mismo resultado con las mismas entradas; `registrada_en` es parámetro, no reloj). Reglas dentro de la función:
- `personaje`/`usuario`: una concesión por elemento.
- `grupo`: una por miembro con `Membresia` vigente que cubra `session_order` (`desde ≤ orden < hasta`) y por elemento; quien entra después no hereda (caso F).
- `participantes_sesion`: los `participantes_autorizados` de la sesión.
- Grupo o sesión sin miembros o participantes: ninguna concesión y `pendiente` con motivo `sin_destinatarios`.

**Revelación automática por sesión compartida (D2 + [ORG]).** El escritor convierte una `RevelacionPropuesta` en `Revelacion` (`procedencia = regla_sesion_compartida`) sin intervención manual solo si concurren **todas**:

1. **Interruptor:** la regla está activada en esa partida por su director. Solo puede activarse cuando el evaluador independiente ha registrado una precisión medida **≥ 98 %** de la detección de `comunicacion = inequivoca` (mismo criterio que la aceptación automática). Hasta entonces la regla **solo propone** (una detección sin medir es ambigua).
2. **Autorización completa:** la propuesta cita una `Sesion` registrada con `compartida = true` y `participantes_autorizados` no vacío, y el destinatario es `participantes_sesion`, un grupo cuyos miembros de esa sesión son todos participantes autorizados, o un personaje participante.
3. **Comunicación inequívoca:** `comunicacion = inequivoca` y `destinatario.resolution = resuelta`.
4. **Evidencia sustentada:** `decision.status = sustentado`, `support.verdict = sustenta` y al menos una evidencia anclada de un fragmento de esa sesión.
5. **Nivel admisible:** ningún elemento es `secreto`, `director` ni `futuro` (estos solo se revelan por persona).
6. **Cierre mínimo:** la revelación incluye solo los elementos propuestos; una afirmación revelada arrastra solo los extremos y evidencias necesarios para mostrarla **que ya sean visibles** para todos los destinatarios. Nunca equivalencias, alias ni evidencias ocultas. Si falta alguno, no se aplica.

Si la sesión se registra (o se marca como compartida) **después** del lote, el escritor reevalúa las propuestas pendientes de esa sesión con las mismas condiciones. En cualquier otro caso el conocimiento **se conserva**, su visibilidad queda restringida a su clasificación, la propuesta queda `pendiente` con `motivo_no_aplicada` (`regla_no_activada`, `sesion_no_compartida`, `destinatarios_no_autorizados`, `destinatario_no_resuelto`, `comunicacion_ambigua`, `evidencia_insuficiente`, `nivel_no_admisible`, `cierre_incompleto`, `elemento_no_publicado`, `sin_destinatarios`) y se resuelve puntualmente desde la web (`propuesta_aceptada` o descarte). El motor nunca materializa concesiones.

#### 5.6.4 Resto y reglas del escritor

- `Clasificacion` (registro por elemento): `elemento`, `nivel`, `ambito_id`, `origen` (`fuente`, `motor`, `humano`), `decidida_por`, `registrada_en`.
- `CorrectionOp` gana `revelar` y `revocar_revelacion`; `cambiar_visibilidad` reclasifica. `KnowledgeWriter.apply_revelation(revelacion) -> PublicationReceipt`.
- `PublicationReceipt` gana `revelaciones_aplicadas`, `revelaciones_pendientes`, `concesiones_creadas`, `concesiones_revocadas`, `objetos_en_cuarentena` (≥ 0, defecto 0) y `clave_logica_version` (defecto 2).
- Reglas: guarda ámbito y clasificación por elemento y por evidencia; una afirmación consolidada **no** adopta la política más permisiva de sus evidencias; deduplica por clave dentro de bóveda y ámbito; nunca resuelve ni fusiona entre partidas hermanas (`AISLAMIENTO_AMBITO`); una entidad general admite afirmaciones de una partida, que llevan el ámbito de la partida; lo `pendiente_clasificacion` queda en cuarentena visible solo a quien clasifica; una fusión de entidades o afirmaciones no amplía nada: cada concesión sigue ligada a su elemento de origen y cada evidencia y alias conservan su clasificación; una reingesta no crea revelaciones ni concesiones nuevas ni cambia sus sesiones (ids deterministas).

### 5.7 `web.py` y `ejecucion.py` — B

- `ContextoLector`: `usuario_id: ObjId | None` (anónimo = `None`), `vault_id`, `acceso_boveda` (`ninguno`, `publico`, `miembro`), `pertenencias: list[ObjId]` (campañas y partidas a las que pertenece), `ambito_activo_id`, `cadena_ambitos`, `personaje_activo_id`, `topes: dict[ObjId, TopeSesion]` (por eje de sesiones; `TopeSesion` en tri-estado `valor`, `no_aplica`, `ausente`), `permisos_por_ambito: dict[ObjId, set[Permiso]]` con `Permiso`: `ver_referencia`, `dirigir`, `ver_secreto`, `ver_futuro`, `clasificar`, `administrar`. Pertenecer a un grupo **no** concede nada.
- **Anónimo:** denegado por defecto. Solo si la bóveda está declarada pública (`acceso_boveda = publico`) ve los niveles `general` y `referencia`, y nada más (ni concesiones ni ámbitos particulares).
- `EstadoElemento` (DTO): `elemento: ElementoRef`, `vault_id`, `ambito_id`, `nivel: NivelVisibilidad | None` (`None` ⇒ `pendiente_clasificacion`), `concesiones: list[Concesion]` (ya sin las revocadas), `eje_sesiones: ObjId | None`.
- `decidir_visibilidad(estado: EstadoElemento, ctx: ContextoLector) -> DecisionVisibilidad(visible, motivo)`, pura, **única** para escritor, API, búsqueda, exportación y web. Orden (la primera negativa gana): `denegado` ⇒ nunca, también con `administrar`; bóveda; ámbito en la cadena del lector (nunca partida hermana); permisos solo del ámbito del elemento o sus ancestros; `pendiente_clasificacion` ⇒ solo `clasificar` en ese ámbito; nivel (`general` con acceso a la bóveda; `referencia` con `ver_referencia` o bóveda pública; `campana`/`partida` con pertenencia; `director` con `dirigir`; `secreto` con `dirigir` + `ver_secreto`; `futuro` con `dirigir` + `ver_futuro`; `grupo`/`personaje` con concesión efectiva o, desde 1.2.1, con `dirigir` en su ámbito (DO-17); `usuario` solo con concesión efectiva); revelación: concesión del ámbito con `desde_sesion_orden` y tope según §5.6.2. Una concesión abre su elemento aunque su nivel sea `secreto` o `futuro`, pero nunca salta bóveda, ámbito, tope ni `denegado`. **El `motivo` es solo para auditoría y registros: nunca llega al cliente** (la API responde 404 indistinguible).
- `mostrar_afirmacion(afirmacion, sujeto, objeto, evidencias, ctx) -> DecisionVisibilidad` (función propia de dependencias): la afirmación, el sujeto y el objeto deben ser visibles, y al menos **una evidencia visible que la sustente por sí sola** (anclada y `sustenta`); si no hay ninguna pero sí una concesión efectiva, se muestra **sin cita** con la fuente «revelado por la dirección en la sesión N» (D3). Recuentos, estado y soporte se recalculan solo con lo visible.
- **Perspectiva:** con `personaje_activo_id` solo cuentan las concesiones de **ese** personaje; las de tipo `usuario` (material fuera de la ficción) solo en la perspectiva sin personaje. Una persona con dos personajes obtiene dos proyecciones independientes.
- **Administración (D4):** sin bypass de contenido. `administrar` da las funciones administrativas (ámbitos, sesiones, grupos, vínculos, clasificación, reprocesado, revocación de permisos); al adoptar la perspectiva de un personaje («ver como», auditado y de solo lectura), obtiene **exactamente la misma proyección** que ese personaje (orden §32).
- Vistas: `ClaimView` gana `ambito_id`, `vigencia`, `qualifiers`, `revelada_desde_sesion`, `fuente_revelacion_es`, `registrado_en`, `registro_cerrado_en` y `nivel_visibilidad` (solo con `dirigir`); `ClaimView.evidences` admite 0 elementos **solo** si `fuente_revelacion_es` está presente (validador del DTO); `EntityCard.ambito_id`; `TimelineItem.dimension` (`mundo`, `vigencia`, `sesion_origen`, `revelacion`, `registro`) y `session_order`. Nuevos: `AmbitoView`, `SesionView`, `GrupoView` con `Membresia`, `VinculoUsuarioPersonaje`, `RevelacionView`, `PropuestaRevelacionView` (con `motivo_no_aplicada`).
- `ejecucion.py`: `JobProgress.ambito_id: ObjId | None = None` (visible solo a quien administra o dirige ese ámbito).

### 5.8 Prevención de revelaciones indirectas (orden §31; tolerancia cero; B07)

Requisito propio, independiente de los casos A-O: **ninguna** salida puede revelar la existencia, el número, el nombre ni el contenido de algo no visible.

1. **Contadores y estadísticas** (`VaultSummary`, árbol, `GraphView.truncated`, paginación, métricas, `JobProgress`): sobre el conjunto ya filtrado.
2. **Nombres y alias:** solo los que tienen alguna evidencia visible; `preferred_label` se sustituye por un nombre visible; una equivalencia no visible deja las entidades separadas, sin alias cruzados ni identificadores comunes.
3. **Rutas y vecindad del grafo:** solo a través de nodos y aristas visibles; sin «hay N relaciones ocultas».
4. **Autocompletado y búsqueda semántica:** índice filtrado **antes** de ordenar; la puntuación se calcula solo con representaciones visibles para el lector.
5. **Errores:** no visible ⇒ 404 idéntico al de inexistente; 403 solo por falta de rol; sin mensajes ni motivos que nombren el objeto.
6. **Referencias cruzadas:** `contradicts`, `IdentityOperation`, auditoría y motivos de corrección se filtran como su objeto.
7. **Textos sintetizados** (`description_es`): uno por nivel de clasificación, con lo más restrictivo de sus fuentes.
8. **Evidencias:** una cita solo con su documento, fragmento o región visibles.
9. **Exportación:** pasa por `decidir_visibilidad` como cualquier lectura.
10. **Proveedores de IA y contexto del motor:** el alcance (§5.4) impide que un lote `general` reciba contexto `secreto`.

## 6. Pruebas

Pocas y calibradas: cada una debe ponerse roja con la mutación que protege. «Contrato» = `contracts/tests/` (organizador, en B02.4). Lo marcado B06 o B07 se prueba allí con persistencia o web reales y lo **certifica el evaluador independiente** (Equipo B de evaluación, orden §52), no quien lo implementa. Todos los casos A-O son verificables en contrato con `EstadoElemento`, `ContextoLector`, `decidir_visibilidad`, `mostrar_afirmacion` y `materializar_concesiones`.

### 6.1 Identidad (clave v2) — contrato

ID-01 dos valores de texto distintos del mismo atributo (varias profesiones o cargos) ⇒ claves distintas (defecto 6g). ID-02 mismo valor con mayúsculas o espacios distintos ⇒ igual. ID-03 mismo cargo con vigencias explícitas distintas ⇒ distintas y no contradictorias (`periodos_comparables = disjuntos`). ID-04 números `12`/`12.0` iguales; `12`/`13` distintos. ID-05 cantidades con unidad distinta ⇒ distintas (sin conversión). ID-06 fechas: «1204» y «el año 1204» con el mismo `start` ⇒ igual; dos expresiones vagas distintas ⇒ distintas; hecho con tiempo y sin tiempo ⇒ distintas. ID-07 `valid_time` distinto ⇒ distinta. ID-08 negación ⇒ distinta, comparable para contradicción. ID-09 modalidad. ID-10 atribución: narrador / personaje X / personaje Y / postura `cree` frente a `afirma` ⇒ distintas; narrador con `stance = None` ≡ narrador con `afirma`; personaje con `None` ≢ personaje con `afirma`; `verb_es` distinto ⇒ igual. ID-11 calificadores distintos ⇒ distintas; orden irrelevante. ID-12 **misma afirmación del lote ⇒ misma clave**: otro `claim_id`, evidencias, decisión, `label_es` o `predicate_original` no la cambian (el comparador de B separa «misma proposición con distinto `p`», defecto de canonización del motor, de un fallo de clave). ID-13 clasificación, concesiones, sesión de origen y registro no alteran la clave. ID-14 aislamiento: la misma proposición en raíz, partida P1 y partida P2 ⇒ tres claves; otra bóveda ⇒ otra clave; simetría intacta. ID-15 vector fijo de material → hash, para detectar cambios involuntarios de fórmula.

### 6.2 Temporalidad (orden §44)

Requieren un **gold v2** con vigencia, calificadores y postura para medir la extracción (B, evaluación); las comprobaciones de contrato no dependen de él.

| Caso | Contrato | Después |
|---|---|---|
| 1. Acontecimiento histórico descubierto posteriormente | Ejemplo §3.2: `relativa` con `presente_narrativo` ≠ sesión de origen ≠ revelación; `TIEMPO_DE_INGESTA` | B05 (extracción) |
| 2. Sesión de origen ≠ sesión de revelación | `SourceChunk.session_order` y `Concesion.desde_sesion_orden` independientes | B06 |
| 3. Navegación por sesiones anteriores | `decidir_visibilidad` con tope 6 / 7 (ejemplo §3.2) | B07 (selector) |
| 4. Ocultación de acontecimientos futuros | `futuro` y tope: no visible sin `dirigir` + `ver_futuro` o concesión en rango | B07 |
| 5. Cambios de estado | Regla de colocación; vigencias explícitas distintas ⇒ claves distintas, sin contradicción | B05 |
| 6. Cambios de cargo | Ídem, con calificadores (cargo en lugar) | B05 |
| 7. Cambios de ubicación | Ídem | B05 |
| 8. Relaciones que comienzan y terminan | `vigencia` con `start`/`end`; `open_end` | B05, B07 (línea temporal) |
| 9. Calendarios ficticios | `ficticio` exige `calendar` coherente y no convierte | — |
| 10. Fechas relativas | `relativa` con ancla (`presente_narrativo`, `presente_sesion`, `objeto`), relación y `offset` | — |
| 11. Fechas desconocidas | `desconocida` sin fechas; `TIEMPO_SIN_EXPRESION_ORIGINAL` en el resto | — |
| 12. Afirmaciones contradictorias en periodos diferentes | `periodos_comparables`: `disjuntos` ⇒ no `incompatibles`; `indeterminado` ⇒ `temporal` | B05 (detección) |
| 13. Corrección posterior de un conocimiento | `Correction` y estado del registro; corregir la visibilidad no cambia la clave; reclasificar el ámbito es migración (§4.3.4) | B06 (historia y deshacer) |
| 14. Conservación del historial de descubrimientos | `Revelacion`, `Concesion` y `RevocacionConcesion` solo se añaden | B06, B07 (vista de historial) |

Comprobaciones de DTO complementarias (contrato): exacta, aproximada, solo año sin completar, intervalo, periodo, duración, orden narrativo, orden de sesiones con sesión identificada, coherencia `calendar`/`calendar_kind`, calendario histórico no gregoriano sin conversión, `TIEMPO_DE_INGESTA` a la granularidad del valor.

### 6.3 Visibilidad (orden §45)

| Caso | Contrato | Después |
|---|---|---|
| A. Dos partidas comparten mundo y conocimiento general; lo particular de una no aparece en la otra | `AISLAMIENTO_AMBITO` (entrada y lote); `decidir_visibilidad` por cadena de ámbitos; concesión ligada a su ámbito; clave distinta por ámbito | B06 (lookup y escritor con Neo4j real), B07 |
| B. Secreto del director inaccesible por grafo, API, buscador, alias, evidencias, estadísticas o exportación | `decidir_visibilidad` (`secreto`) | B07 + §5.8 completo |
| C. Descubrimiento individual en la sesión 3; los demás no lo conocen | Concesión de X desde 3; Y sin concesión ⇒ no visible | B07 |
| D. Otro personaje lo descubre en la 5; con tope 4 sigue sin conocerlo | Concesión de Y desde 5, tope 4 ⇒ no visible | B07 |
| E. Revelación grupal a los miembros actuales | `materializar_concesiones` con membresías y sesión; regla automática solo con interruptor y las seis condiciones | B06 |
| F. Quien entra en el grupo en la 8 no recibe los secretos de la 3 | `Membresia` desde 8 (`hasta` exclusivo) ⇒ sin concesión de la revelación de 3 | B06 |
| G. Identidad oculta resuelta por el motor, oculta para quien no la conoce | `IdentityOp.equivalencia` (2 entidades), `EQUIVALENCIA_EXPUESTA` | B06 (sin fusión), B07 (dos fichas) |
| H. Atributo secreto de un personaje visible para todos | Afirmación `secreto` sobre entidad `general` ⇒ entidad sí, atributo no | B07 |
| I. Rumor falso conocido por el grupo, verdad del director; el jugador no recibe la verdad | Claves distintas (atribución/postura); concesión del rumor no arrastra la verdad; la verdad `secreto` queda fuera de la regla automática | B07 |
| J. Un director de una partida no accede a los secretos de otra | `dirigir` y `ver_secreto` por ámbito | B07 |
| K. Acceso directo por identificador no autorizado: denegado | `decidir_visibilidad`; el motivo no se expone | B07 (404 indistinguible) |
| L. Una fusión no amplía permisos ni revela evidencias ocultas | `EQUIVALENCIA_EXPUESTA`; unión de claves sin ampliar (§4.3.3); regla §5.6.4 | B06 |
| M. La reingesta no duplica revelaciones ni cambia sus sesiones | `proposal_id` por identidad lógica; ids de revelación y concesión deterministas; `materializar_concesiones` idempotente | B06 (reingesta real) |
| N. Revocación de una concesión incorrecta; las consultas posteriores la respetan | `RevocacionConcesion` ⇒ no visible; cascada al corregir la revelación; historial conservado | B06, B07 |
| O. Una persona con dos personajes: cada perspectiva conserva su conocimiento | `decidir_visibilidad` por `personaje_activo_id` | B07 |

Además (contrato): una prueba por cada condición ausente de la regla automática; `REVELACION_INDEBIDA`; `CLASIFICACION_INVALIDA`; `VISIBILIDAD_AMPLIADA` con niveles incomparables; `puede_enviar` no depende de `NivelVisibilidad` ni la visibilidad de `PrivacyClass`, salvo la regla de catálogo que solo restringe; `denegado` invisible también con `administrar`; anónimo denegado y bóveda pública limitada a `general`/`referencia`; tabla de `desde_sesion_orden = None` frente al tope de tres estados; salir del grupo o perder el vínculo usuario-personaje no borra concesiones. B07: «ver como» = misma proyección.

### 6.4 Fugas indirectas (orden §31; B07; tolerancia cero)

Una prueba por regla de §5.8, contra la API y la web reales, con un secreto sembrado: contadores y estadísticas, alias, rutas, autocompletado, búsqueda semántica, errores (404 idéntico y sin motivo), referencias cruzadas, descripciones, evidencias y exportación. Cualquier fuga es fallo, sin umbral. La certifica el evaluador independiente.

## 7. Reparto por bloque

| Bloque | Trabajo |
|---|---|
| **B02.4 (ahora)** | Organizador: materializa 1.2.0 en una PR común (A en `conocimiento.py`, `motor.py`, `validacion.py`; B en `fuente.py`, `publicacion.py`, `web.py`, `ejecucion.py`; organizador en lo común, pruebas, esquemas y ejemplos) y añade las pruebas de contrato de §6. A: transporta ámbito, sesión de origen y temporalidad ampliada; rechaza entradas de ámbito mixto; aplica la regla de colocación sin inferir; usa la clave v2 y **retira** el parche de `deduplicar`; emite `qualifiers` y `stance` cuando ya los extrae; filtra a cuarentena con incidencia; separa la caché por ámbito; pasa `alcance`. `revelaciones_propuestas` y `restriccion_propuesta` pueden ir vacías, y `vigencia`, `open_end` y los campos nuevos de tiempo, en `None` o falso. B: declara `ambito` (raíz) y `visibilidad_documental` en el material de calibración; `alcance` en su `CandidateLookup`; checkpoint y caché con ámbito; el comparador independiente reconoce vigencia, calificadores, postura y temporalidad ampliada, mide colisiones de proposiciones distintas y separa defectos de canonización de fallos de clave |
| B04/B05 (A) | Extracción de vigencias, calificadores, postura, calendarios, anclas, duraciones y orden; proposición «X comunicó R a D» y propuestas de revelación y de restricción desde el texto |
| **B06 (B)** | Catálogo de ámbitos, sesiones (compartida, participantes), grupos y membresías; escritor con clasificación por elemento y evidencia, cuarentena, revelaciones, concesiones y revocaciones, regla automática con interruptor, subsunción por tiempo, clave v2 persistida con versión de instrucciones, `migrar_claves`; gold v2 de evaluación; pruebas con Neo4j real de los casos marcados B06 |
| **B07 (B)** | `decidir_visibilidad` y `mostrar_afirmacion` en API, búsqueda, exportación y web; selector de ámbito, personaje y tope de sesión; panel de clasificación, revelación, propuestas pendientes e interruptor de la regla automática; «ver como» auditado; §5.8 y §6.4 |

## 8. Decisiones (resueltas por el organizador conforme a la orden)

- **D1. Versión:** 1.2.0 MINOR.
- **D2. Revelación automática:** permitida sin activación caso por caso solo con las condiciones de §5.6.3; la materializa el escritor de B con reglas deterministas; mientras la detección de comunicación inequívoca no tenga precisión medida ≥ 98 %, la regla solo propone [ORG]; en cualquier otro caso queda pendiente con su motivo y se resuelve desde la web.
- **D3. Revelación como fuente:** sí, sin cita: «revelado por la dirección en la sesión N».
- **D4. Administración:** sin bypass de contenido; `denegado` absoluto; en la perspectiva de un personaje, la misma proyección que ese personaje (orden §32).
- **D5. Vigencia:** periodo de validez de una afirmación o estado del mundo, independiente del momento del acontecimiento y del tiempo de registro; entra en la clave cuando es explícita; regla de colocación [ORG] en §3.
- **R2.6 de B:** `EntityCandidate.privacy` (por defecto `reservado`), confirmado.

Sin decisiones abiertas para el propietario.

## 9. Revisión de A y B: objeción → resolución

| # | Objeción | Resolución |
|---|---|---|
| A1.1 | Postura `None` en la clave | `atribucion_canonica`: `None` ⇒ `afirma` para `narrador`/`documento`; `None` para `personaje`, `fuente` y `rumor` (§4.2, ID-10) |
| A1.2 | Persistir la versión de instrucciones | `EngineInfo.instructions_version` (§5.3); el escritor la guarda con la clave (§4.3.1) |
| A1.3 | Hecho con tiempo frente a sin tiempo | Clave sin cambios (distintas); subsunción como regla del escritor en B06; el comparador no la cuenta como duplicado del motor (§4.2) |
| A1.4 | Alcance de ID-12 | «Misma afirmación del lote ⇒ misma clave»; el comparador separa defecto de canonización de fallo de clave (§6.1) |
| A2 [ORG] | Colocación de `valid_time` y `vigencia` | Evento y participaciones → `valid_time`; afirmación con intervalo, inicio o fin → `vigencia`; puntual → `valid_time`; en B02.4 `open_end = False` y sin inferencias (§3) |
| A3.1 | Ancla relativa | `relative_anchor` (`presente_narrativo`, `presente_sesion`, `objeto`); `relative_to_id` solo con `objeto`; ejemplo del asesinato representable (§3.1, §3.2) |
| A3.2 | Coherencia `calendar`/`calendar_kind` | Validador del DTO (§3.1) |
| A3.3 | `granularity` | Obligación del motor, no regla de `validar_lote` (§3.1) |
| A3.4 | `TIEMPO_DE_INGESTA` | Comparación a la granularidad del valor y solo si ninguna secuencia de dígitos del valor aparece en `original_text` (§3.1) |
| A4.1 | Niveles incomparables | `VISIBILIDAD_AMPLIADA` en la salida del motor; `combinar_restrictivo` interno del escritor sigue cerrando en `pendiente_clasificacion` (§5.1, §5.5) |
| A4.2 | `proposal_id` | Derivado de la identidad lógica de los elementos y del destinatario normalizado, no de `claim_id` (§5.3.1) |
| A4.3 | Qué se verifica en una comunicación | La proposición «X comunicó R a D»; coste en B04/B05 (§5.3.1, §7) |
| A5.1 | Nivel del candidato | `EntityCandidate.nivel_visibilidad`; `None` ⇒ `pendiente_clasificacion` (§5.4) |
| A5.2 | Forma de `equivalencia` | Exactamente 2 `entity_ids` distintos; prohibida junto a `fusionar` del mismo par (§5.3, §5.5) |
| A6.1 | `CLASIFICACION_INVALIDA` | Propuesta `denegado`, o restricción de origen `modelo` sin evidencias (§5.5) |
| A6.2 | `AISLAMIENTO_AMBITO` en la entrada | Rechazo como `AISLAMIENTO_BOVEDA`, sin partición silenciosa (§5.4) |
| A6.3 | Lote inválido frente a filtrar | El motor filtra antes de emitir: cuarentena con incidencia; el lote sigue siendo válido (§5.3) |
| A6.4 | Compatibilidad de carga | 1.1.0 se carga en 1.2.0; no al revés (§0) |
| A6.5 | Caché del motor | Separada por ámbito y clasificación del lote (§5.3) |
| B7.1 | `Grupo` | DTO nuevo con id determinista, ámbito, registro y estado (§5.6.1) |
| B7.2 | `Membresia` | Id, ámbito, registro y estado; `hasta` exclusivo; sin solapes del mismo personaje en el mismo grupo (§5.6.1) |
| B7.3 | Orden y tope | `orden` único por ámbito; tope por eje de sesiones (partida del lector; campaña en su propio eje; sin tope declarado ⇒ denegar) (§5.6.1, §5.7) |
| B7.4 | Id de sesión | `sesion_id(bóveda, ámbito, orden)` determinista (§5.1) |
| B7.5 | Edición posterior de participantes | No cambia concesiones ya hechas; solo correcciones explícitas (§2.6, §5.6.1) |
| B8.1 | `participantes_sesion` | Añadido al destinatario de `Revelacion` (§5.6.2) |
| B8.2 | Corrección de una revelación | Revoca en cascada sus concesiones con `RevocacionConcesion`; historial conservado (§5.6.2) |
| B8.3 | `desde_sesion_orden = None` | Solo válido sin eje de sesiones; tabla restrictiva frente al tope de tres estados (§5.6.2) |
| B8.4 | Cierre mínimo automático | Solo extremos y evidencias necesarios ya visibles para todos los destinatarios; nunca equivalencias, alias ni evidencias ocultas; si falta, no se aplica (§5.6.3) |
| B8.5 | `subclave` | Normalizada (hash de `normalizar_texto`) para nombre y alias; `descripcion` por nivel (§5.1) |
| B8.6 | Concesión y ámbito | `ambito_id` obligatorio; nunca vale en una partida hermana (§5.6.2) |
| B8.7 | Mutabilidad | `Concesion` y `RevocacionConcesion` inmutables, solo se añaden (§5.6.2) |
| B9.1 | Entradas de `materializar_concesiones` | Recibe sesión y membresías; la regla F queda dentro (§5.6.3) |
| B9.2 | Idempotencia | `registrada_en` como parámetro (§5.6.3) |
| B9.3 | Grupo sin miembros | Sin concesiones; pendiente con motivo `sin_destinatarios` (§5.6.3) |
| B10.1 | `EstadoElemento` y dependencias | DTO definido; `mostrar_afirmacion` como función propia (§5.7) |
| B10.2 | Pertenencia y acceso a la bóveda | `acceso_boveda` y `pertenencias` en el contexto (§5.7) |
| B10.3 | Anónimo | Denegado por defecto; bóveda pública solo `general` y `referencia` (§5.7) |
| B10.4 | `clasificar` y `ver_secreto` | Por ámbito (`permisos_por_ambito`) (§5.7) |
| B10.5 | Motivo de la decisión | Solo auditoría; nunca al cliente (§5.7, §5.8) |
| B11 [ORG] | Regla de sesión compartida | Excluye `secreto`, `director` y `futuro`; reevaluación al registrar la sesión después del lote; solo propuesta hasta precisión medida ≥ 98 %; interruptor por partida del director (§5.6.3, D2) |
| B12.1 | Uniones en la migración | Posibles; nunca amplían concesiones ni visibilidad; cada evidencia conserva su restricción (§4.3.3) |
| B12.2 | Reclasificación de ámbito | Cambia la clave; migración explícita y trazable (§4.3.4) |
| B13.1 | `chunk_id` y ámbito | No se incluye; justificado; checkpoint y caché incluyen ámbito y clasificación (§5.2) |
| B13.2 | `ClaimView.evidences` vacío | Solo con `fuente_revelacion_es` (§5.7) |
| B13.3 | `JobProgress.ambito_id` y política de catálogo | Campo añadido; `secreto` ⇒ privacidad al menos `privado`, extendido a `director` y `futuro` por el criterio más restrictivo (§5.2, §5.7) |
| B14.1 | Verificabilidad de A-O | Todos verificables con `EstadoElemento` y las funciones puras (§6) |
| B14.2 | Quién certifica B06/B07 | El evaluador independiente (orden §52) (§6) |
| B14.3 | Gold de temporalidad | Casos 1-14 requieren gold v2 con vigencia, calificadores y postura (§6.2) |

### 9.1 Revisión independiente (23-12-2026): apto con correcciones

| Hallazgo | Resolución |
|---|---|
| A2 — Una cita secreta compartida por las dos entidades anulaba `EQUIVALENCIA_EXPUESTA` | Se compara con el nivel más permisivo de cada entidad (`fusion_revela_equivalencia`). Si ese nivel no consta en el lote, `EQUIVALENCIA_NO_COMPROBABLE`: lo comprueba el escritor con el nivel publicado |
| A4, M1 — La clave fundía hechos distintos y separaba fechas equivalentes | §4, «Correcciones de la revisión independiente» |
| M2, M3 — Contexto previo y cadena de ámbitos sin contrastar | `validar_lote` aplica a `prior_context` las reglas de ámbito y nivel, y exige que la cadena del lote y la de sus fragmentos coincidan |
| M9 — Un lote 1.1.0 válido se rechazaba | Las exigencias nuevas de tiempo y procedencia solo se aplican a lotes 1.2.0 |
| M10 — Nivel de la región visual ignorado | El nivel de una evidencia es el más restrictivo entre fragmento y región |
| Dos alias de una entidad daban la misma propuesta | La identidad de un elemento incluye tipo y subclave |
| Hablante sin resolver | `Attribution.speaker_text`, solo en `personaje` o `fuente` |
| A1 — El tope de sesión se medía en el eje del elemento | Cada concesión se mide con el tope del eje de su propio ámbito; sin tope en ese eje se deniega. Prevalece sobre §5.6 y §5.7 |
| A3 — «Ver como personaje» conservaba permisos de dirección | Con personaje activo se ignoran todos los permisos de contenido |
| M4 — Elegir sesión podía ampliar | `ContextoLector.sesion_pedida` se separa de `topes` (máximo autorizado) y se aplica el menor |
| M5 — Afirmaciones con hablante, calificador o referencia temporal ocultos | `mostrar_afirmacion` exige sus estados; si alguno está oculto, se oculta la afirmación entera |
| M6 — La ficha web exponía campos del motor | `AliasView` y `AtribucionView`; ningún DTO web usa modelos del motor |
| M7 — Combinar niveles incomparables abría el elemento a quien clasifica | `EstadoElemento.niveles_origen`: para clasificar hay que poder ver además cada nivel de origen |
| M8 — Rematerializar, revelar tras revocar y registros de revocación | Se respetan los miembros ya materializados; `generacion` permite conceder de nuevo con otro id; un registro con `revoca_a` nunca concede |
| M10 — Región más restringida que la privacidad del fragmento | Una región `secreto`, `director` o `futuro` en un fragmento `publico` se rechaza |
| Regla automática sin mirar el ámbito de la membresía | Solo cuentan las membresías del ámbito de la sesión |

### 9.2 Segunda revisión (23-12-2026)

- **Violaciones y avisos.** `validar_lote` solo devuelve lo que invalida un lote. Lo que el motor no puede comprobar sale en `pendientes_del_escritor(lote, chunks)`, con código, elemento y motivo:
  - `CONTEXTO_NO_COMPROBABLE`: el contexto previo de un fragmento no consta o no declara ámbito o nivel;
  - `EQUIVALENCIA_NO_COMPROBABLE`: una fusión sin apoyo visible para todos afecta a una entidad cuyo nivel no consta en el lote.
  **El escritor (B06) no publica un elemento con pendientes sin resolver.**
- **Contexto previo:** cada previo se compara con el nivel de su propio fragmento, no con el de todos los del lote.
- **Versión declarada:** un lote que usa campos o valores de 1.2.0 recibe sus reglas aunque se declare 1.1.0.
- **Unidades y signos:** se ignora la caja en las palabras («Año») y se respeta en los símbolos (mW y MW). El signo menos vale en cualquiera de sus grafías.
- **`presente_sesion`** exige `session_id`.
- **Cadena del lector:** `ContextoLector.niveles_ambito` declara el nivel de cada ámbito. Se rechaza una cadena con ámbitos hermanos, y un nivel que no coincide con el que conoce el escritor deniega.
- **Elementos anidados:** `ids_referidos` recorre todos los ids de una afirmación, incluidos los de sus tiempos y calificadores.
- **Clasificar combinaciones:** sin `niveles_origen` hacen falta todos los permisos de contenido. Con ellos solo se exigen los que dependen de permisos: los de grupo, personaje y usuario se ven por concesión. *(Desde 1.2.1, DO-17: también se exigen los de grupo y personaje, que ve quien dirige; una nota privada de nivel `usuario` no la ve nadie para clasificarla.)*
- **Personaje activo:** no se aplica ningún permiso del usuario, tampoco `ver_referencia`.
- **Volver a revelar:** una `generacion` mayor que 0 cita la revocación previa (`tras_revocacion`), y solo la última generación es efectiva. `concesiones_efectivas` recibe las revelaciones.

### 9.3 Verificación final (23-12-2026): apto

El revisor dio el contrato por apto con dos arreglos previos (F1 y F2). Se han hecho esos dos y los que podían esperar:

- **F1:** `niveles_origen` vacío equivale a no declararlo: cierra.
- **F2:** un lote 1.1.0 con contexto más restringido y sin nivel declarado produce un pendiente.
- **F3:** una fusión con una entidad consolidada, o cuyo resultado ya está publicado, también da `EQUIVALENCIA_NO_COMPROBABLE`.
- **F4:** `pendientes_del_escritor` exige los fragmentos y señala el elemento afectado. `KnowledgeWriter.publish` recibe los fragmentos y no publica elementos con pendientes.
- **F5:** una revelación no vigente, o con un registro que la revoca, no deja concesiones efectivas.

**Obligaciones de B06 y B07** que el contrato no puede comprobar solo:

- construir la cadena de ámbitos del lector desde el catálogo, nunca desde lo que envíe el cliente;
- comprobar que la revocación citada en `tras_revocacion` existe y corresponde a esa revelación;
- resolver cada pendiente antes de publicar el elemento afectado.
