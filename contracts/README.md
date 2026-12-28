# Contrato técnico común v1 (`s9k-contrato`)

Contrato ejecutable entre el Equipo A (motor) y el Equipo B (integración y aceptación). Fuente única de los nombres de campo (`docs/CONTRATO.md` §1): si la prosa y este paquete difieren, prevalece este paquete y el organizador corrige la prosa.

## 1. Qué hay aquí

| Ruta | Contenido |
|---|---|
| `s9k_contrato/` | DTO (Pydantic v2), interfaces (`Protocol`), validador y códigos de error |
| `esquemas/v1/` | JSON Schema **generados** desde los DTO. No se editan a mano |
| `ejemplos/v1/` | Ejemplos sintéticos y neutrales, también **generados**. Sirven para integrar, no para medir calidad ni como vocabulario |
| `herramientas/` | Generadores de esquemas y ejemplos. Con `--comprobar` verifican la sincronía |
| `tests/` | Pruebas mínimas de compatibilidad (T01) y de lo común 1.2.0 (`test_comun_1_2.py`). `tests/datos/v1_1_0/` congela los ejemplos tal como eran en 1.1.0 para comprobar que siguen cargando |

## 2. Correspondencia con la orden de B01

| B01 | Materia | Dónde |
|---|---|---|
| §6 | Entrada: texto, PDF, escaneado, imagen y dibujo | `fuente.py`: `SourceChunk`, `SourceRef`, `OffsetSpan`, `VisualRegion`, `OcrInfo`, `PriorContext` |
| §7 | Salida del motor | `conocimiento.py`: `KnowledgeBatch` con menciones, entidades, operaciones de identidad, afirmaciones, eventos, evidencias, contradicciones, incidencias, métricas y estado |
| §8 | Identidades | `Mention` (resuelta, no resuelta o ambigua), `Entity`, `Alias` con evidencia e `IdentityOperation` (crear, vincular, fusionar, separar, corregir). Las correcciones humanas llegan al motor como `EntityCandidate.blocked_merge_ids` |
| §9 | Afirmaciones | `Claim`: sujeto, predicado (código y etiqueta castellana), objeto **o** valor tipado, dirección, polaridad, modalidad, atribución, tiempo, evidencias y `Decision` con `SupportCheck`. Predicados genéricos prohibidos |
| §10 | Almacenamiento y publicación | `publicacion.py`: `KnowledgeWriter` (escritor único de B), `PublicationReceipt`, `Correction`, `clave_logica_afirmacion` (idempotencia) y las etiquetas reservadas de Graphiti. Véase DT-12 |
| §11 | Proveedores de IA | `proveedores.py`: `ProviderConfig`, `puede_enviar` (política de privacidad), `GenerativeModel`, `EmbeddingModel`, `VisionModel`, `Reranker`, `ProviderSet` y `PERFIL_INICIAL` |
| §12 | Ejecución y progreso | `ejecucion.py`: `JobProgress` (estados honestos, plazo de 7200 s, continuación), `DocumentProgress` (estado por documento), `Checkpoint` y `JobOperation` (reanudar, reprocesar) |
| §13 | Web | `web.py`: `VaultSummary`, `DocumentView`, `EntityCard`, `ClaimView` (con estado publicado: vigente, reemplazada o retractada), `EvidenceView`, `GraphView`, `TreeNode`, `TimelineItem` y `AuditEntry`; además `JobProgress`, `Issue`, `ProviderConfig` y `Correction` |
| §14 | Contrato ejecutable | Este paquete: versión, esquemas, DTO, validación (`validacion.py`), errores (`errores.py`), identificadores (`ids.py`), ejemplos y pruebas |
| 1.2.0 | Organización, visibilidad, temporalidad e identidad | `comun.py`: `AmbitoRef`, `NivelVisibilidad` con su orden parcial (`comparar_restriccion`, `combinar_restrictivo`), `ElementoRef`, `Postura`, `Calificador`, `TemporalValue` ampliado (`TipoCalendario`, `Granularidad`, `AnclaRelativa`, `Duracion`), `periodos_comparables` y la normalización canónica (`normalizar_texto`, `valor_canonico`, `tiempo_canonico`, `atribucion_canonica`, `calificador_canonico`); `ids.py`: prefijos `amb`, `ses`, `grp`, `mem`, `usr`, `rev`, `con`, `rvc`, `rvp`, `ambito_raiz`, `sesion_id` y `propuesta_revelacion_id`. Diseño: `docs/PROPUESTA_CONTRATO_1_2.md` |
| v1 §5.1 | Frontera del motor | `motor.py`: `KnowledgeEngine.process(chunks, context) -> KnowledgeBatch`, `EngineContext`, `CandidateLookup` y `EngineSettings` |

## 3. Reglas que el contrato impone

- **Aislamiento:** todo id lleva su bóveda (`<prefijo>:<bóveda>:<hash>`, `ids.py`). Un id ajeno es una violación `AISLAMIENTO_BOVEDA`.
- **Evidencia:** solo `sustentado` puede publicarse. Requiere al menos una evidencia con el anclaje comprobado por código (`anchor_verified`) **y** que se haya comprobado que sustenta la afirmación completa (`support.verdict = sustenta`). Una cita presente no basta. El anclaje es al texto del fragmento o, para imágenes y dibujos, a una región visual; lo que procede de una descripción de visión lo verifica un método distinto del modelo que la generó.
- **Publicación:** regla única `es_publicable`: sustentado **y** (aceptado automáticamente por el motor **o** confirmado por una persona). Lo sustentado sin aceptar queda en revisión pendiente y no cuenta como publicado.
- **Extremos:** un hecho publicable solo apunta a entidades publicables del lote o ya publicadas (`referenced_entity_ids`).
- **Mención ≠ identidad ≠ afirmación.** Una mención no resuelta se conserva sin inventar una identidad.
- **Ontología abierta:** tipo o predicado nuevo con código estable y `label_es`; `is_new` lo marca.
- **Castellano:** etiquetas visibles en castellano; nombres propios y citas en original.
- **Estados honestos:** «completo» exige todos los fragmentos procesados; el plazo agotado produce «parcial» con pendientes.
- **Privacidad:** `reservado` nunca sale a un proveedor externo. Es independiente de la visibilidad (quién puede ver), que decide `NivelVisibilidad`.
- **Visibilidad (1.2.0):** al combinar niveles se toma siempre el más restrictivo; dos niveles incomparables dan `pendiente_clasificacion`, nunca el más permisivo.
- **Identidad (1.2.0):** la clave lógica usa valores canónicos (`valor_canonico`, `tiempo_canonico`), nunca `text_es`; la expresión temporal original solo entra cuando no hay ningún dato estructurado. La fórmula lleva versión (`VERSION_CLAVE_LOGICA`).
- `validar_lote(batch, chunks)` aplica todo lo que el esquema no puede expresar. A la ejecuta antes de entregar y B antes de publicar. `cargar_lote(datos)` convierte un JSON en lote con los códigos `VERSION_INCOMPATIBLE` y `ESQUEMA_INVALIDO`.
- **Autoridad:** los DTO y `validar_lote`. Los JSON Schema son solo estructurales y sirven a herramientas externas; no expresan las reglas entre campos.

## 4. Uso

```
cd contracts
python -m pip install -r requirements.txt
python -m pytest -q                                   # T01
python -m herramientas.exportar_esquemas              # tras cambiar un DTO
python -m herramientas.generar_ejemplos               # tras cambiar un ejemplo
```

Los equipos instalan el paquete (`pip install -e contracts`) y lo importan como `s9k_contrato`. Nunca copian los DTO ni manipulan `sys.path`.

## 5. Versionado y cambios

Versionado semántico (DT-11). Los objetos de intercambio llevan `schema_version` y la implementación rechaza un MAJOR distinto del suyo. Como los DTO prohíben campos desconocidos, un MINOR obliga a actualizar productor y consumidor a la vez; ambos usan el mismo paquete de `main`, así que basta con incorporar `main`.

- **MAJOR:** cambio incompatible (campo obligatorio nuevo, renombrado, cambio de significado).
- **MINOR:** campo opcional, valor de enumeración o código de error nuevos.
- **PATCH:** aclaraciones y correcciones de documentación o validación que no rechazan datos antes válidos.

Un cambio lo solicita el equipo propietario de la materia (`docs/RESPONSABILIDADES.md`) con el procedimiento de `docs/CONTRATO.md` §4. Lo revisa el otro equipo y lo aprueba el organizador; un MAJOR, además, el propietario. Ningún equipo cambia el contrato para tapar un defecto de su implementación.

### Registro de versiones

| Versión | Fecha | Cambio |
|---|---|---|
| 1.0.0 | 19-12-2026 | Versión inicial (B01), con las correcciones de su revisión independiente |
| 1.1.0 | 19-12-2026 | MINOR, retrocompatible (B02.4, DO-12; especificación §7): `EntityProfile`, `RetrievalRoute` y `CandidateLookup.find_contextual` (se conserva `find`); `EntityCandidate` con evidencias, vía de recuperación y similitud; `LibraryRef` y `EngineInfo.libraries` para registrar las tres bibliotecas; `ProviderKind.local_en_proceso` (embeddings o reranking en proceso, sin URL ni credenciales) y `ModelResource` como manifiesto de modelos. Partes de A (`motor.py`, `conocimiento.py`) y de B (`proveedores.py`) en una PR común |
| 1.2.0 | 20-12-2026 | MINOR, retrocompatible (DO-15; `docs/PROPUESTA_CONTRATO_1_2.md`). Parte del organizador: ámbitos, niveles de visibilidad con orden parcial, referencias a elementos, postura y calificadores, temporalidad ampliada con coherencia de calendario, comparación de periodos, normalización canónica, prefijos e ids deterministas de sesión y de propuesta, siete códigos de error y `VERSION_CLAVE_LOGICA = 2`. Un lote 1.1.0 sigue cargando y validando. Las partes de A (`conocimiento.py`, `motor.py`, `validacion.py`) y de B (`fuente.py`, `publicacion.py`, `ejecucion.py`, `web.py`) se materializan encima en la misma rama `contrato/1.2.0` |
| 1.2.1 | 24-12-2026 | PATCH, sin campos nuevos (DO-17). `decidir_visibilidad`: quien tiene `dirigir` ve lo de nivel `grupo` y `personaje` de su ámbito, revelado o no. Lo de nivel `usuario` sigue siendo solo por concesión, y ya no lo ve quien clasifica lo pendiente. `mostrar_afirmacion` cuenta la concesión aunque la afirmación se vea también por su nivel. `denegado`, otras partidas y la perspectiva de un personaje no cambian |

## 6. Plan de integración

1. **B02 (A):** el motor implementa `KnowledgeEngine`, produce `KnowledgeBatch` válidos (`validar_lote` sin violaciones) y usa un `ProviderSet` y un `CandidateLookup` de prueba que el propio A construye en `engine/tests/`.
2. **Preparación de B, en paralelo:** B implementa el origen de `SourceChunk` a partir del material de calibración, el `ProviderSet` real (Ollama local), el `CandidateLookup` y el comparador. Comprueba que los consume con los ejemplos de `ejemplos/v1/`.
3. **H1 (B03):** B ejecuta el motor de A con sus `SourceChunk` y sus proveedores, valida y mide. Primer punto en que se unen las dos implementaciones.
4. **B06-B07:** B implementa `KnowledgeWriter` y las vistas de la web sobre los recibos y el grafo canónico.
