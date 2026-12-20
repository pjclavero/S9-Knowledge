# Propuesta de modificación del contrato común: 1.1.0 → 1.2.0

**Estado:** PROPUESTA (`CONTRATO.md` §4). No se ejecuta sin «Aprobada». Solo diseño: este documento no modifica `contracts/`, `engine/` ni `integration/`.
**Origen:** orden del propietario al organizador (20-12-2026): clave lógica de afirmación, temporalidad, organización del conocimiento, visibilidad y revelaciones, en **una única modificación** del contrato.
**Base de trabajo:** repositorio `pjclavero/S9-Knowledge`, rama `organizador/contrato-1.2-propuesta` creada desde `origin/main` = `80d4d565157e5d6309a408cb2a7759d5dfe5cb59`. Leídas sin modificar: `origin/equipo-a/motor` = `035b7c04266bfab2c0b4cdb6d6e6dd95516a0225` y `origin/equipo-b/integracion` = `a15f9ae1847b0b402b2d43245affc93176116b32`. Ninguna de las dos ramas modifica `contracts/`.

## 0. Versión propuesta y compatibilidad

**1.2.0 (MINOR)**, con una salvedad que decide el propietario (D1).

| Cambio | Clase según `contracts/README.md` §5 |
|---|---|
| Campos nuevos, todos opcionales y con valor por defecto que **no amplía** nada (`None` ⇒ «sin declarar» ⇒ denegación) | MINOR |
| Valores nuevos de enumeración (`TemporalPrecision`, `AttributionKind`, `IdentityOp`, `CorrectionOp`) y prefijos de id nuevos | MINOR |
| Códigos de error nuevos y reglas nuevas de `validar_lote` que solo se aplican con esos códigos | MINOR |
| Métodos nuevos u opcionales en `CandidateLookup` y `KnowledgeWriter` (mismo patrón que `find_contextual` en 1.1.0) | MINOR |
| **Fórmula de `clave_logica_afirmacion`**: la clave de dos proposiciones distintas deja de coincidir | Ver abajo |

La clave lógica cambia de **valor**, no de **significado**: su definición («misma afirmación lógica ⇒ misma clave») se mantiene; lo que se corrige es que la 1.1.0 la incumplía (dos valores de texto distintos del mismo atributo colisionaban). No hay claves persistidas: el escritor canónico es de B06 (no iniciado) y el único consumidor actual es la deduplicación interna del motor (`engine/s9k_engine/engine.py`, `deduplicar`), que ya sortea el defecto añadiendo `original_text` a la clave por su cuenta. Ningún dato válido en 1.1.0 se rechaza en esquema; los lotes 1.1.0 se siguen cargando (mismo MAJOR). La clave se versiona (`VERSION_CLAVE_LOGICA = 2`) para que cualquier cambio futuro sea detectable y migrable (§4).

Como los DTO prohíben campos desconocidos, productor y consumidor incorporan 1.2.0 a la vez desde `main` (DT-11).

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
| Tiempo de registro, tiempo de validez y tiempo del acontecimiento son ejes distintos; historia append-only | `data-engine/app/knowledge_v3/ledger/temporal.py`, `ledger/assertions.py` |
| La existencia de una partida es la del par (bóveda, partida) declarado; conceder acceso no crea existencia; la identidad la da la carpeta, no el propio documento | `viewer/app/authz/existencia.py`, `viewer/app/partida_manifest_contract.py` |
| «Ver como personaje»: solo lectura y auditado | `viewer/app/authz/simulation.py` |

### 1.2 Se adapta

| V3 | 1.2.0 | Origen |
|---|---|---|
| `known_by` (lista de personajes en el nodo) | Proyección de `Concesion` vigentes, por elemento y destinatario | `contracts/knowledge-visibility/v1/model.py`, `viewer/app/policies/models.py` (`known_by_of`) |
| `known_from_session` por nodo y por corrida | `Concesion.desde_sesion_orden`, **por destinatario**, procedente de una `Revelacion` | `writer/visibility.py`, `docs/v3/59` («carencia que queda abierta») |
| Niveles `player/narrator/secret/reference/deny` (+ `can_view_future`) | `NivelVisibilidad` de 12 valores (§5.1) | `contracts/knowledge-visibility/v1/` |
| Dos capas `juego`/`partida` (`scope`, `partida_id`) | `AmbitoRef` con niveles opcionales y cadena de ancestros | `docs/v3/49` §0-§2, `writer/visibility.py` |
| Defecto del escritor `secret` para lo no declarado | `pendiente_clasificacion`: igual de cerrado, pero distinguible de una decisión | `writer/visibility.py` (`DEFAULT_LEVEL`) |
| `IDENTITY_FIELDS` del ledger (sin valor, sin modalidad, sin atribución) | Clave lógica v2 (§4) | `ledger/assertions.py` (`logical_identity`) |
| Filtro «hasta la sesión N» por `session_index` | Tope por sesión de **revelación**; la sesión de origen es otra dimensión | `viewer/app/graph_temporal.py` |

### 1.3 Se sustituye o se descarta

| V3 | Motivo | Origen |
|---|---|---|
| Contrato adyacente `knowledge-visibility/v1` | Un solo contrato: se integra en `s9k_contrato` | `contracts/knowledge-visibility/v1/`, `docs/v3/51` §5 |
| `admin_full` (bypass total) | Sin bypass de contenido; `denegado` absoluto; la administración clasifica y simula, auditada (D4) | `viewer/app/policies/engine.py` (regla 1) |
| Registro sin ámbito tratado como capa compartida visible | Contrario a la denegación por defecto | `viewer/app/authz/scope.py` |
| `known_by_scope`, `known_by_party`, `known_publicly`, `known_by_users`, `knowledge_confidence` | Sustituidos por clasificación + concesiones; sin probabilidades inventadas | `docs/current/KNOWLEDGE_VISIBILITY_DESIGN.md` §4 |
| Relaciones de conocimiento (`HAS_SEEN`, `TELLS`…) como permiso | Son **contenido** (afirmaciones con predicado abierto); el acceso solo nace de una `Revelacion` | `docs/current/KNOWLEDGE_VISIBILITY_DESIGN.md` §3, §12 |
| `local_override_of` (divergencia local del lore) | Fuera de 1.2.0: la afirmación de partida coexiste con la general por ámbito distinto; el enmascarado en la web queda para una versión posterior si se pide | `docs/v3/49` §2.5, §12 |

## 2. Modelo conceptual (normativo)

1. **Identidad ≠ visibilidad.** La clave lógica identifica la proposición; la clasificación y las concesiones deciden quién la ve. Ninguna entra en la otra.
2. **Privacidad documental ≠ visibilidad del conocimiento.** `PrivacyClass` (`publico/privado/reservado`) decide solo qué puede enviarse a proveedores de IA (`puede_enviar`, sin cambios). `NivelVisibilidad` decide quién ve el conocimiento. Son independientes: un documento `publico` puede contener conocimiento `director`, y uno `reservado` conocimiento `general`.
3. **Organización opcional.** Bóveda → (mundo | sistema | obra | ambientación) → campaña → partida. Cada nivel es opcional; una novela usa solo la raíz de la bóveda u `obra`. Sesión, grupo, usuario y personaje **no** son ámbitos: son momentos y sujetos de concesión.
4. **Cinco dimensiones temporales independientes** (§3): tiempo del mundo, sesión de origen, momento de revelación por destinatario, tiempo de registro y vigencia.
5. **El motor (A) transporta y propone; nunca concede ni escribe en Neo4j.** Transporta ámbito, sesión de origen y temporalidad; propone restricciones y revelaciones. Solo el escritor de B aplica revelaciones registradas por una persona autorizada (o por la política de D2, si se aprueba).

## 3. Temporalidad

| Dimensión | Qué es | Dónde vive | Quién la fija |
|---|---|---|---|
| Tiempo del mundo | Cuándo ocurre o es verdad el hecho dentro del mundo narrado (instante o intervalo de validez en el mundo) | `Claim.valid_time`, `Event.time`, `TypedValue.temporal` (`TemporalValue` ampliado) | A, solo desde el texto |
| Sesión de origen | Sesión de juego a la que pertenece el documento o fragmento | `SourceChunk.session_id`/`session_order` | B (catálogo/carpeta) |
| Momento de revelación | Desde qué sesión puede ver **cada destinatario** un elemento | `Revelacion.session_order` → `Concesion.desde_sesion_orden` | Persona autorizada (escritor B) |
| Tiempo de registro | Cuándo lo supo el sistema | `KnowledgeBatch.created_at`, `PublicationReceipt.published_at`, `registrado_en` en vistas | Código |
| Vigencia | Intervalo en que el registro publicado es la versión en vigor (`vigente`/`reemplazada`/`retractada`) | `PublishedState` + `vigente_desde`/`vigente_hasta` en vistas | Escritor B |

Reglas: nunca se usa el tiempo de registro ni la sesión de origen o de revelación como tiempo del mundo; nunca se convierte al gregoriano salvo equivalencia inequívoca en la fuente; siempre se conserva la expresión original y la precisión. La validez en el mundo de un estado («fue regente de X a Y») es tiempo del mundo (intervalo), no vigencia (D5).

### 3.1 `TemporalValue` ampliado (`comun.py`, organizador)

| Campo | Tipo | Oblig. | Defecto | Regla |
|---|---|---|---|---|
| `precision` | `TemporalPrecision` + `anio`, `periodo`, `duracion`, `orden_narrativo`, `orden_sesion` | sí (existente) | — | — |
| `calendar_kind` | `TipoCalendario`: `gregoriano`, `historico_no_gregoriano`, `ficticio`, `desconocido` | no | `None` (= desconocido) | `gregoriano` ⇒ `start`/`end` con forma ISO 8601 (año, año-mes o fecha). `ficticio`/`historico_no_gregoriano` ⇒ `calendar` ≠ `desconocido` (nombre o código del calendario del documento); `start`/`end` literales, sin convertir |
| `granularity` | `Granularidad`: `instante`, `dia`, `mes`, `estacion`, `anio`, `decada`, `siglo`, `era`, `sesion`, `desconocida` | no | `None` | Nunca más fina que lo escrito: no se completan día ni mes |
| `period_entity_id` | `ObjId` (`ent`) | no | `None` | `periodo` ⇒ `period_entity_id` u `original_text` |
| `offset` | `Duracion` | no | `None` | Solo con `relativa` («dos años después de…») |
| `duration` | `Duracion` | no | `None` | `duracion` ⇒ obligatorio; no implica `start`/`end` |
| `narrative_index` | `int ≥ 0` | no | `None` | `orden_narrativo` ⇒ `narrative_index` o (`relative_to_id` + `relation`) |
| `session_id`, `session_order` | `ObjId` (`ses`), `int ≥ 0` | no | `None` | Van juntos. `orden_sesion` ⇒ obligatorios: el texto sitúa el **acontecimiento** durante esa sesión de juego (no basta con que el fragmento sea de esa sesión) |

`Duracion` (nuevo): `amount: float ≥ 0 | None`, `unit: str` (literal, mín. 1), `original_text: str` (mín. 1), `approximate: bool = False`.

Reglas de `validar_lote` (códigos nuevos, §6): `TIEMPO_SIN_EXPRESION_ORIGINAL` si una temporalidad con `precision ≠ desconocida` no trae `original_text`; `TIEMPO_DE_INGESTA` si `start`/`end` coincide con la fecha de `created_at` del lote o del fragmento y esa fecha no figura en `original_text`.

## 4. Clave lógica de afirmación (v2)

### 4.1 Campos nuevos que entran en la identidad

- `Claim.qualifiers: list[Calificador] = []` (A). `Calificador`: `code: CodigoSemantico`, `label_es: str`, y exactamente uno de `entity_id: ObjId` o `value: TypedValue`. Todo calificador es identitario por definición (cargo «en» un lugar, «como» una función, condición, grado); lo que no distingue proposiciones no va aquí.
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
        "attr": None if not claim.attribution else
                {"k": kind, "e": speaker_entity_id, "st": stance},          # sin verb_es
        "t": tiempo_canonico(claim.valid_time),
        "q": sorted(calificador_canonico(q) for q in claim.qualifiers),
    }
    return "sha256:" + sha256(json.dumps(material, sort_keys=True, ensure_ascii=False))
```

Funciones auxiliares (`comun.py`, organizador; deterministas, sin modelos, sin reglas de idioma):

- `normalizar_texto(t)`: NFC, `casefold`, espacios colapsados, sin comillas ni puntuación en los extremos. **Conserva** tildes y orden de palabras.
- `valor_canonico(v)`: `{"k": kind, ...}` con `texto`/`enumerado` → `normalizar_texto(original_text)`; `numero` → número canónico (`repr` de `float`, sin `.0`); `cantidad` → número canónico + `normalizar_texto(unit)` (**sin conversión de unidades**); `booleano` → `true`/`false`; `fecha` → `tiempo_canonico(temporal)`. `text_es` nunca entra (lo genera un modelo).
- `tiempo_canonico(t)`: todos los campos estructurados de §3.1 (`precision`, `calendar_kind`, `calendar` normalizado, `start`, `end`, `granularity`, `relation`, `relative_to_id`, `period_entity_id`, `offset`, `duration`, `narrative_index`, `session_id`) y **además** `normalizar_texto(original_text)` cuando no hay ningún dato estructurado (sin `start`, `end`, `period_entity_id`, `duration`, `narrative_index` ni `session_id`). Así «1204» y «el año 1204» con `start = 1204` coinciden, y dos expresiones vagas distintas no colisionan.

**Excluidos a propósito:** `claim_id`, evidencias, `decision`, `contradicts`, `predicate.label_es`, `predicate_original`, `text_es`, `verb_es`, y todo lo de visibilidad: clasificación, concesiones, revelaciones, sesión de origen, registro y vigencia. Dos evidencias de la misma proposición (también en sesiones o reingestas distintas) se consolidan; dos proposiciones distintas no.

### 4.3 Migración de claves e ids

Situación medida: **no hay claves publicadas por el producto nuevo** (sin escritor hasta B06). El grafo de producción de la versión anterior **no se migra ni se recalcula**: tiene su propio esquema de ids (V3) y queda fuera de este contrato.

Requisitos para el escritor (B06), para que esta y cualquier futura migración sea posible:

1. Persistir por afirmación `clave_logica`, `clave_logica_version` y, por cada apoyo, la afirmación del lote completa (`claim_id` del lote y su contenido identitario), no solo la evidencia.
2. El id canónico publicado de una afirmación es el `claim_id` del primer lote que la publicó y **no se recalcula**. Una fusión de entidades recalcula la clave con el id superviviente y guarda la anterior en `claves_anteriores`.
3. Herramienta `migrar_claves` (B06): `--simular` por defecto; agrupa los apoyos por la clave nueva. Casos: 1:1 (solo se reescribe la clave); **separación** (una clave antigua → varias nuevas: el id se queda en el grupo con el apoyo registrado antes, desempate por `evidence_id`; los demás grupos reciben id nuevo determinista y `separada_de`); unión (imposible de v1 a v2, que es más fina; si aparece, se detiene y se informa).
4. **Idempotente:** solo toca registros con `clave_logica_version` < destino; una segunda ejecución no cambia nada. **Verificable:** antes y después, número de apoyos, cada evidencia en exactamente una afirmación, manifiesto `evidence_id → clave` reproducible y comparación con la simulación; una transacción por bóveda; la clave anterior queda en `claves_anteriores` para deshacer.
5. Ejecutarla sobre datos publicados requiere autorización expresa del propietario (AGENTS.md §4).

## 5. Cambios por archivo del contrato

### 5.1 `comun.py`, `ids.py`, `errores.py`, `version.py` — organizador

- `ids.py`: prefijos `amb` (ámbito), `ses` (sesión), `grp` (grupo), `usr` (usuario de la web), `rev` (revelación), `con` (concesión), `rvp` (revelación propuesta); el personaje es una entidad (`ent`). `ambito_raiz(vault_id) = derive_id("amb", vault_id, "raiz")`.
- `comun.py`:
  - `NivelVisibilidad`: `general`, `referencia`, `campana`, `partida`, `grupo`, `personaje`, `usuario`, `director`, `secreto`, `futuro`, `pendiente_clasificacion`, `denegado`.
  - Orden parcial de restricción y `combinar_restrictivo(*niveles)`: cadena `general < campana < partida < grupo < personaje`; `general < referencia`; `general < usuario`; `director < futuro`; `director < secreto`; todo `< pendiente_clasificacion < denegado`. **Dos niveles incomparables se combinan en `pendiente_clasificacion`** (requiere decisión humana; nunca el más permisivo).
  - `NivelAmbito`: `boveda`, `mundo`, `sistema`, `obra`, `ambientacion`, `campana`, `partida`. `AmbitoRef`: `ambito_id: ObjId` (`amb`), `nivel: NivelAmbito`, `cadena: list[ObjId]` (ancestros desde la raíz, sin el propio, máx. 8). Reglas: misma bóveda en todos; `boveda` ⇒ cadena vacía; `campana`/`partida` son particulares, el resto general.
  - `TipoElemento`: `entidad`, `nombre`, `alias`, `atributo`, `relacion`, `evento`, `participante`, `equivalencia_identidad`, `afirmacion`, `descripcion`, `evidencia`, `documento`, `fragmento`, `imagen`, `region`. `ElementoRef`: `tipo`, `id: ObjId`, `subclave: str | None` (hash del texto para `nombre`, `alias`, `descripcion`).
  - `TemporalValue`, `Duracion`, `Calificador`, `Postura`, `normalizar_texto`, `valor_canonico`, `tiempo_canonico` (§3.1, §4).
- `errores.py`: `AISLAMIENTO_AMBITO`, `TIEMPO_SIN_EXPRESION_ORIGINAL`, `TIEMPO_DE_INGESTA`, `VISIBILIDAD_AMPLIADA`, `EQUIVALENCIA_EXPUESTA`, `REVELACION_INDEBIDA`, `CLASIFICACION_INVALIDA`, con mensaje en castellano.
- `version.py`: `1.2.0`. `contracts/README.md`: registro de versiones y tabla de §2. Esquemas y ejemplos se **regeneran** (nuevos: `revelacion`, `concesion`, `contexto_lector`; ejemplos sintéticos y neutrales `source_chunk_partida`, `knowledge_batch_partida` con una revelación propuesta, `revelacion_grupal`).

### 5.2 `fuente.py` — B

`SourceChunk` (todos opcionales):

| Campo | Tipo | Defecto | Regla |
|---|---|---|---|
| `ambito` | `AmbitoRef \| None` | `None` | Desde 1.2.0, B lo declara siempre (raíz si la bóveda no se organiza). `None` solo por compatibilidad: el escritor lo trata como cuarentena (`pendiente_clasificacion`). Ids de la misma bóveda (`AISLAMIENTO_BOVEDA`) |
| `session_id`, `session_order` | `ObjId` (`ses`), `int ≥ 0` | `None` | Juntos; solo si `ambito.nivel ∈ {campana, partida}`. Sesión de **origen**: nunca tiempo del mundo ni revelación |
| `visibilidad_documental` | `NivelVisibilidad \| None` | `None` ⇒ `pendiente_clasificacion` | Clasificación del conocimiento del documento (carpeta, catálogo o persona). Independiente de `privacy` |

`VisualRegion.visibilidad: NivelVisibilidad | None = None`: una región puede ser más restrictiva que su fragmento; la efectiva es `combinar_restrictivo(fragmento, región)`.
`PriorContext`: solo fragmentos de la cadena de ámbitos del fragmento y con clasificación igual o menos restrictiva que la suya (lo comprueba `validar_lote` con el mapa de fragmentos: `AISLAMIENTO_AMBITO`, `VISIBILIDAD_AMPLIADA`).

### 5.3 `conocimiento.py` — A

| Objeto | Campo | Tipo | Defecto | Regla |
|---|---|---|---|---|
| `KnowledgeBatch` | `ambito` | `AmbitoRef \| None` | `None` | Igual al de **todos** los fragmentos procesados; un lote = un ámbito (`AISLAMIENTO_AMBITO`) |
| `KnowledgeBatch` | `revelaciones_propuestas` | `list[RevelacionPropuesta]` | `[]` | §5.3.1 |
| `Claim` | `qualifiers` | `list[Calificador]` | `[]` | §4.1 |
| `Attribution` | `stance` | `Postura \| None` | `None` | `AttributionKind.rumor` nuevo |
| `Entity`, `Alias`, `Claim`, `Event`, `IdentityOperation` | `restriccion_propuesta` | `RestriccionPropuesta \| None` | `None` | Solo **restringe**: nunca menos restrictiva que la fuente más permisiva que lo sustenta (`VISIBILIDAD_AMPLIADA`) |
| `Entity` | `description_evidence_ids` | `list[ObjId]` | `[]` | Evidencias usadas para `description_es`; vacío ⇒ el escritor la clasifica con lo más restrictivo de **todas** las evidencias de la entidad |
| `IdentityOp` | valor `equivalencia` | — | — | Equivalencia entre entidades que **siguen separadas**, con su propia visibilidad |

`RestriccionPropuesta`: `nivel: NivelVisibilidad`, `origen` (`heredada_de_fuente`, `indicada_en_texto`, `modelo`), `reason_code`, `reason_es`, `evidence_ids`.

Regla `EQUIVALENCIA_EXPUESTA`: un `fusionar` sustentado solo por evidencias más restrictivas que las de alguna entidad fusionada debe proponerse como `equivalencia`. Fusionar revelaría el alias secreto a todo el que ve la entidad pública.

#### 5.3.1 `RevelacionPropuesta` (A propone; nunca concede)

`proposal_id` (`rvp`); `elementos: list[ElementoRef]` (mín. 1, del lote o referenciados); `destinatario`: `tipo` (`personaje` o `grupo`; **nunca `usuario`**, que es una persona real y no se infiere del texto), `entity_id | grupo_id | None`, `texto` literal y `resolution` (`resuelta`, `no_resuelta`, `ambigua`); `session_id`/`session_order` del fragmento si el texto narra la revelación en esa sesión, si no `None`; `evidence_ids` (mín. 1); `decision: Decision`. `REVELACION_INDEBIDA` si `auto_accepted = true`, si `decided_by = humano` en salida del motor o si el destinatario es `usuario`.

### 5.4 `motor.py` — A

- `EngineContext.ambito: AmbitoRef | None = None` y `EngineContext.nivel_lote: NivelVisibilidad | None = None` (clasificación de los fragmentos del lote). Los fija B y coinciden con los fragmentos.
- `AlcanceConsulta` (nuevo): `vault_id`, `ambito_id`, `cadena`, `nivel_lote`.
- `CandidateLookup.find`, `get` y `find_contextual` ganan `*, alcance: AlcanceConsulta | None = None`. B devuelve solo entidades, alias, evidencias y equivalencias **de la cadena de ámbitos** (nunca de una partida hermana) y **visibles al nivel del lote**: los permisos se aplican antes de recuperar. `None` ⇒ solo la raíz y `general`, nunca todo.
- `EntityCandidate`: `ambito_id: ObjId | None = None` (ámbito de nacimiento), `equivalent_entity_ids: list[ObjId] = []` (equivalencias visibles en el alcance) y `privacy: PrivacyClass = reservado` (propuesta R2.6 de B, incorporada aquí para no abrir otra modificación).

### 5.5 `validacion.py` — A

Añade a `validar_lote` las reglas de §3.1, §5.2, §5.3 y §5.3.1 con sus códigos. Lo que el validador no puede ver sin el grafo (ámbito de nacimiento de una entidad referenciada, cruce entre partidas en una fusión con entidades publicadas) lo comprueba el escritor (§5.6) con los mismos códigos.

### 5.6 `publicacion.py` — B

- `clave_logica_afirmacion` v2 y `VERSION_CLAVE_LOGICA` (§4). El escritor la calcula **siempre** con el ámbito del lote.
- `Revelacion` (nuevo; `schema_version`): `revelacion_id` (`rev`), `vault_id`, `ambito_id` (campaña o partida, obligatorio), `elementos: list[ElementoRef]` (mín. 1, explícitos: ninguna expansión automática a alias, equivalencias ni extremos; la web propone el cierre mínimo y la persona lo confirma), `destinatario: Destinatario` (`personaje | grupo | usuario` + id), `session_id`/`session_order` (obligatorios si el ámbito tiene sesiones; `0` solo declarado), `concedida_por: str` (usuario de la web), `fuente` (`evidence_ids`, `document_id` o `nota_es`; al menos uno), `procedencia` (`manual`, `propuesta_aceptada`, `politica_automatica`, `importada`), `propuesta_id` (obligatorio si `propuesta_aceptada`), `registrada_en`, `estado` (`vigente`, `corregida`, `revocada`), `corrige_a`, `revoca_a`, `motivo_es`, `miembros_materializados: list[ObjId]` (solo grupo; lo rellena el escritor).
- `Concesion` (nuevo): `concesion_id` (`con`, determinista de revelación + elemento + beneficiario), `vault_id`, `ambito_id`, `elemento`, `beneficiario` (`personaje | usuario`), `revelacion_id`, `desde_sesion_orden: int | None`, `registrada_en`, `estado` (`vigente`, `revocada`), `revocada_en`, `revocada_por`.
- `materializar_concesiones(revelacion, miembros_en_sesion) -> list[Concesion]`: pura e idempotente. Un grupo produce una concesión por miembro **de ese momento** (membresía con `desde`/`hasta` sesión); quien entra después no hereda.
- `Clasificacion` (registro por elemento): `elemento`, `nivel`, `ambito_id`, `origen` (`fuente`, `motor`, `humano`), `decidida_por`, `registrada_en`.
- `CorrectionOp` gana `revelar` y `revocar_revelacion`; `cambiar_visibilidad` reclasifica. `KnowledgeWriter.apply_revelation(revelacion) -> PublicationReceipt`.
- `PublicationReceipt` gana `revelaciones_aplicadas`, `concesiones_creadas`, `objetos_en_cuarentena` (≥ 0, defecto 0) y `clave_logica_version` (defecto 2).
- Reglas nuevas del escritor: guarda ámbito y clasificación por elemento y por evidencia; una afirmación consolidada **no** adopta la política más permisiva de sus evidencias; deduplica por clave dentro de bóveda y ámbito; nunca resuelve ni fusiona entre partidas hermanas (`AISLAMIENTO_AMBITO`); una entidad general admite afirmaciones de una partida, que llevan el ámbito de la partida; lo `pendiente_clasificacion` queda en cuarentena visible solo a quien clasifica; una `RevelacionPropuesta` nunca se aplica sola: solo con `procedencia ∈ {manual, propuesta_aceptada}` de una persona autorizada en ese ámbito, o `politica_automatica` si D2 se aprueba; una propuesta `ambigua` o `no_resuelta` nunca se aplica.

### 5.7 `web.py` — B

- `ContextoLector`: `usuario_id: ObjId | None` (anónimo = `None`), `vault_id`, `ambito_activo_id`, `cadena_ambitos`, `personaje_activo_id`, `tope_sesion` en tri-estado (`valor`, `no_aplica`, `ausente`), `permisos`: `ver_referencia`, `dirigir` (ámbito activo), `ver_secreto`, `ver_futuro`, `clasificar`, `administrar`. Pertenecer a un grupo **no** concede nada.
- `decidir_visibilidad(estado, ctx) -> DecisionVisibilidad(visible, motivo)`, pura, **única** para escritor, API y web. Orden (la primera negativa gana): `denegado` ⇒ nunca (también con `administrar`); bóveda; ámbito en la cadena del lector (nunca partida hermana); `pendiente_clasificacion` ⇒ solo `clasificar`; nivel (`general` con acceso a la bóveda; `referencia` con `ver_referencia`; `campana`/`partida` con pertenencia; `director` con `dirigir`; `secreto` con `dirigir` + `ver_secreto`; `futuro` con `dirigir` + `ver_futuro`; `grupo`/`personaje`/`usuario` solo con concesión vigente del personaje activo o del usuario); revelación: concesión con `desde_sesion_orden ≤ tope_sesion` (tope ausente ⇒ denegar). Una concesión abre su elemento aunque su nivel sea `secreto` o `futuro`, pero nunca salta bóveda, ámbito, tope ni `denegado`.
- Dependencias: una afirmación se muestra solo si son visibles sujeto, objeto y **al menos una evidencia que la sustente por sí sola** (anclada y `sustenta`), o una revelación visible como fuente (D3). Recuentos, estado y soporte se recalculan solo con lo visible.
- Vistas: `ClaimView` gana `ambito_id`, `qualifiers`, `revelada_desde_sesion`, `registrado_en`, `vigente_desde`, `vigente_hasta` y `nivel_visibilidad` (solo con `dirigir`); `EntityCard.ambito_id`; `TimelineItem.dimension` (`mundo`, `sesion_origen`, `revelacion`, `registro`) y `session_order`. Nuevos: `AmbitoView`, `SesionView`, `GrupoView` con `Membresia` (desde/hasta sesión), `VinculoUsuarioPersonaje`, `RevelacionView`, `PropuestaRevelacionView`.

### 5.8 Prevención de revelaciones indirectas (B; normativo)

1. **Contadores y totales** (`VaultSummary`, árbol, `GraphView.truncated`, paginación): sobre el conjunto ya filtrado.
2. **Nombres y alias:** solo los que tienen alguna evidencia visible; `preferred_label` se sustituye por un nombre visible; una equivalencia no visible deja las entidades separadas, sin alias cruzados ni identificadores comunes.
3. **Rutas y vecindad del grafo:** solo a través de nodos y aristas visibles; sin «hay N relaciones ocultas».
4. **Autocompletado y búsqueda semántica:** índice filtrado **antes** de ordenar; la puntuación se calcula solo con representaciones visibles para el lector (nada de descripciones o embeddings de texto oculto).
5. **Errores:** no visible ⇒ 404 idéntico al de inexistente; 403 solo por falta de rol; sin mensajes que nombren el objeto.
6. **Referencias cruzadas:** `contradicts`, `IdentityOperation`, auditoría y motivos de corrección se filtran como su objeto.
7. **Textos sintetizados** (`description_es`): una por nivel de clasificación, con lo más restrictivo de sus fuentes.
8. **Evidencias:** una cita solo con su documento, fragmento o región visibles.
9. **Proveedores de IA y contexto del motor:** el alcance (§5.4) impide que un lote `general` reciba contexto `secreto`.

## 6. Pruebas contractuales (en `contracts/tests/`, organizador)

Pocas y calibradas: cada una debe ponerse roja con la mutación que protege.

**Identidad (clave v2).** ID-01 dos valores de texto distintos del mismo atributo (varias profesiones o cargos) ⇒ claves distintas (caso del defecto 6g). ID-02 mismo valor con mayúsculas o espacios distintos ⇒ igual. ID-03 mismo cargo en tiempos distintos ⇒ distintas y sin contradicción. ID-04 números `12`/`12.0` iguales; `12`/`13` distintos. ID-05 cantidades con unidad distinta ⇒ distintas (sin conversión). ID-06 fechas: «1204» y «el año 1204» con el mismo `start` ⇒ igual; dos expresiones vagas distintas ⇒ distintas. ID-07 `valid_time` distinto ⇒ distinta. ID-08 negación ⇒ distinta, comparable para contradicción. ID-09 modalidad. ID-10 atribución: narrador / personaje X / personaje Y / postura `cree` frente a `afirma` ⇒ distintas; `verb_es` distinto ⇒ igual. ID-11 calificadores distintos ⇒ distintas; orden irrelevante. ID-12 evidencias múltiples y reingesta (otro `claim_id`, evidencias, decisión, `label_es`, `predicate_original`) ⇒ igual. ID-13 clasificación, concesiones, sesión de origen y registro no alteran la clave. ID-14 aislamiento: la misma proposición en raíz, partida P1 y partida P2 ⇒ tres claves; otra bóveda ⇒ otra clave; simetría intacta. ID-15 vector fijo de material → hash, para detectar cambios involuntarios de fórmula.

**Temporalidad** (numeración propia: el texto «§44» del propietario no está en el repositorio; el organizador la concilia antes de materializar). T-01 fecha exacta gregoriana. T-02 aproximada. T-03 solo año, sin completar mes ni día. T-04 intervalo. T-05 periodo nombrado (entidad o texto). T-06 relativa con referencia, relación y desplazamiento. T-07 duración sin fechas. T-08 orden narrativo. T-09 orden de sesiones que exige identificar la sesión. T-10 calendario ficticio propio, sin conversión. T-11 calendario histórico no gregoriano, sin conversión. T-12 `TIEMPO_DE_INGESTA` y sesión de descubrimiento ≠ tiempo del mundo. T-13 desconocida sin fechas. T-14 `TIEMPO_SIN_EXPRESION_ORIGINAL`.

**Visibilidad** (numeración propia A-O, igual salvedad). Contractuales: V-A `puede_enviar` no depende de `NivelVisibilidad` y la visibilidad no depende de `PrivacyClass`. V-B sin clasificación ⇒ `pendiente_clasificacion`; incomparables ⇒ `pendiente_clasificacion`. V-C `VISIBILIDAD_AMPLIADA`. V-D concesión individual con tope `N` visible y `N-1` no. V-E `materializar_concesiones`: miembro posterior no hereda; idempotente. V-F concesión revocada ⇒ no visible. V-G `EQUIVALENCIA_EXPUESTA`. V-H rumor y verdad coexisten con claves distintas y visibilidad independiente. V-I afirmación con dos evidencias de distinta clasificación: visible solo por la que el lector ve y la sustenta. V-J `AISLAMIENTO_AMBITO` en fragmento, lote y contexto previo. V-K entidad general visible desde P2 sin la afirmación de P1. V-L `futuro` solo con `dirigir` + `ver_futuro` o concesión. V-M `denegado` invisible también con `administrar`. V-O `REVELACION_INDEBIDA` y propuesta ambigua que nunca se materializa.
Asignadas a bloques posteriores: V-G en pantalla y V-J en el buscador de candidatos y el escritor (B06); V-N fugas indirectas de §5.8 (B07); migración de claves (B06).

## 7. Reparto por bloque

| Bloque | Trabajo |
|---|---|
| **B02.4 (ahora)** | Organizador: materializa 1.2.0 en una PR común (A en `conocimiento.py`, `motor.py`, `validacion.py`; B en `fuente.py`, `publicacion.py`, `web.py`; organizador en lo común, pruebas, esquemas y ejemplos). A: transporta ámbito, sesión de origen y temporalidad ampliada; usa la clave v2 y **retira** el parche de `deduplicar`; emite `qualifiers` y `stance` cuando ya los extrae; pasa `alcance`. Sin capacidad de extracción nueva obligatoria: `revelaciones_propuestas` y `restriccion_propuesta` pueden ir vacías. B: declara `ambito` (raíz) y `visibilidad_documental` en el material de calibración; `alcance` en su `CandidateLookup`; el comparador independiente reconoce calificadores, postura y temporalidad ampliada y mide colisiones de proposiciones distintas |
| B04/B05 (A) | Extracción de calificadores, postura, calendarios, duraciones y orden; propuestas de revelación y de restricción desde el texto |
| **B06 (B)** | Catálogo de ámbitos, sesiones, grupos y membresías desde carpetas/manifiestos; escritor con clasificación por elemento y evidencia, cuarentena, revelaciones y concesiones, clave v2 persistida, `migrar_claves`; pruebas con Neo4j real de aislamiento entre partidas, revelación por sesión y materialización grupal |
| **B07 (B)** | `decidir_visibilidad` en API y web, selector de ámbito, personaje y tope de sesión, panel de clasificación y revelación, «ver como» auditado, §5.8 y sus pruebas (V-N) |

## 8. Decisiones abiertas para el propietario

- **D1. Versión.** 1.2.0 MINOR (recomendado: no hay claves persistidas y no se rechaza ningún dato 1.1) o 2.0.0 por el cambio de valor de la clave lógica.
- **D2. Revelación automática.** ¿Se permite que el director active, por partida, la aplicación automática de propuestas **resueltas, sin ambigüedad y sustentadas** (`politica_automatica`), o solo revelación manual o propuesta aceptada una a una? Recomendado: desactivada por defecto y activable por partida.
- **D3. Revelación como fuente.** Si un lector tiene concesión sobre una afirmación pero ninguna evidencia visible, ¿se muestra con «revelado por la dirección en la sesión N» como fuente, o no se muestra? Recomendado: se muestra, sin cita.
- **D4. Administración.** Confirmar que no existe bypass total de contenido: la administración clasifica, gestiona y simula (auditado), pero solo ve contenido con los permisos del contexto, y nunca `denegado`.
- **D5. Vigencia.** Confirmar la interpretación: «vigencia» = vigencia del registro publicado; la validez de un estado en el mundo es tiempo del mundo (intervalo).
