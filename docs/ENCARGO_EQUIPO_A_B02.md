# Encargo del Equipo A — B02.4: implementación del motor integrado

**Estado:** autorizado (19-12-2026, DO-12). B02.3 está cerrado: **no hay otra ronda de selección**.

**Rama:** `equipo-a/motor`.

**Normas:** `AGENTS.md`, [`CONTRATO.md`](CONTRATO.md), [`GUIA_EQUIPO_A.md`](GUIA_EQUIPO_A.md) y la ficha B02 de [`PLAN_DE_BLOQUES.md`](PLAN_DE_BLOQUES.md).

**Referencia de implementación obligatoria** (léela entera antes de empezar): [`IMPLEMENTACION_MOTOR_INTEGRADO.md`](IMPLEMENTACION_MOTOR_INTEGRADO.md). Este encargo no la repite: fija qué te toca y dónde detenerte.

## 1. Objetivo

Implementar en `engine/` el motor de DO-12 sobre las interfaces públicas de **Stanza**, **LangExtract** y **Sentence Transformers**. El recorrido es `SourceChunk` → `KnowledgeEngine.process()` → `KnowledgeBatch` válido.

Se aprovecha lo que ya hacen las bibliotecas. Solo se desarrollan las adaptaciones y las decisiones de conocimiento que faltan. El código que escribas es el del producto, no un prototipo desechable.

## 2. Qué te toca (especificación §3 a §6 y §11, pasos 1 a 3)

| Tarea | Contenido | Especificación |
|---|---|---|
| A0 | Precondiciones del motor, junto con B: versiones compatibles de Python, PyTorch (CPU), Transformers, PEFT y las tres bibliotecas; lock reproducible; paquetes de Stanza imprescindibles por idioma (castellano, francés e inglés); licencias de pesos; telemetría y código remoto desactivados | §1.1, §11 paso 1, §14 |
| A1 | Adaptador de Stanza: `Pipeline` sin descargas en ejecución, `Document`, entidades, `CorefChain` y `CorefMention`, y offsets en coordenadas del documento. Se conservan todas las menciones, también las que no tienen relaciones. Ninguna agrupación se da por correcta automáticamente y no se fabrican citas para sujetos omitidos | §3 |
| A2 | Adaptador de LangExtract: puente `BaseLanguageModel` → `ProviderSet` de B; pasadas E y R como dos invocaciones independientes (nunca `extraction_passes` > 1); `suppress_parse_errors=False`; sin el cliente ni el modelo por defecto; anclaje verificado por código. Una respuesta truncada o con error JSON nunca cuenta como procesada | §4 |
| A3 | Identidades: decisión con evidencia sobre los candidatos que devuelve la búsqueda de B. Nunca se funde por nombre ni solo por similitud. `ambigua` cuando no está claro; se respetan `blocked_merge_ids`; sin transitividad | §5.2 y §5.4 |
| A4 | Mapeo al contrato: `Entity`, `Mention`, `Alias`, `IdentityOperation`, `Claim`, `Event`, `Evidence`, `TemporalValue` y `Contradiction`, con polaridad, modalidad y atribución. Un rumor o una acusación nunca pasa a hecho | §6.1 y §6.3 |
| A5 | Verificación semántica focalizada y agrupada por fragmento mediante el proveedor autorizado; sin repetir la extracción completa | §6.2 |
| A6 | `KnowledgeEngine.process()`; lote, plazo, métricas y estado parcial calculados por código; `validar_lote` sin violaciones | §2.2 y §8 |
| T | T02 y T03 (especificación §12), pocas y útiles, en `engine/tests/`. Las pruebas con IA simulada no acreditan calidad semántica | §12 |

**Contrato:** las extensiones mínimas (búsqueda contextual de candidatos con evidencia, metadatos de las tres bibliotecas y sus modelos) se acuerdan con B en **una PR común** coordinada por el organizador, con versión 1.1.0 (`CONTRATO.md` §4, especificación §7). Tú defines la necesidad en `motor.py` y `conocimiento.py`; no modificas el contrato por tu cuenta.

## 3. Archivos

| Puedes crear o modificar | No puedes modificar |
|---|---|
| `engine/**` (paquete `s9k_engine`, `tests/`, `requirements*.txt` o lock) | `integration/`, `evaluation/`, `web/`, `deploy/`, `docs/`, `.github/` y `legacy/` (solo lectura). `contracts/`, solo mediante la PR común |

## 4. Recursos y límites

- **Modelos:** los de SD-05, **aprobada** el 19-12-2026 (Stanza es/fr/en con correferencia, `multilingual-e5-small` y XLM-RoBERTa Large), ya instalados con hash en la máquina del proyecto. Nada se descarga en ejecución. Las pruebas de CI siguen usando objetos construidos sin modelo (por ejemplo, un `Document` de Stanza montado a partir de tokens) y un proveedor simulado.
- **Inferencia real:** saldo de B02 de unos **18,2 min** (no se reinicia). Una petición simultánea, fuera de la franja 01:30-03:45, coordinada con B. Se registran llamadas, tokens, tiempos, errores, carga en frío y tiempo total. El bloqueo de carga de Ollama se resolvió con una precarga controlada (`ESTADO_DEL_PROYECTO.md` §5); la carga en frío sigue siendo de varios minutos y se coordina antes de cada uso.
- Sin proveedores generativos externos, sin acceso a Nextcloud, Neo4j ni servicios: solo las interfaces del contrato.
- Nada de perfiles, glosarios ni ontologías de una obra; ejemplos e instrucciones genéricos.

## 5. Lugar de trabajo (DO-13, desde el 19-12-2026)

- **Máquina:** la máquina dedicada del proyecto, VM110. El desarrollo, las pruebas y la evaluación se ejecutan allí; el servidor de IA solo se consume por la API de Ollama, sin ejecutar código en él.
- **Usuarios separados por equipo.** Cada equipo trabaja con su propio usuario y su propio clon o worktree; el entorno virtual común (idéntico al lock) y los modelos compartidos son de solo lectura para los equipos.
- **Material reservado:** **inaccesible para A por permisos** del sistema, no solo por norma. A no intenta leerlo ni pide copias.
- **Cerrojo para tareas pesadas.** La máquina tiene 8 GB de RAM y Stanza con correferencia alcanza unos 4,3 GB de memoria residente. Las tareas pesadas (cargar modelos de Stanza o de embeddings, pruebas con modelos reales, evaluación) se ejecutan **de una en una**, tomando antes el cerrojo común acordado entre A y B; las pruebas de CI con objetos simulados no lo necesitan.
- Sin cambios de recursos ni de configuración de la máquina, sin servicios permanentes y sin instalación definitiva antes de B08.

## 6. Cuándo detenerse

- Si hace falta un modelo, una biblioteca principal o un servicio no autorizados, o superar el saldo de inferencia.
- Si una capacidad obligatoria no cabe en el contrato sin pérdida: se propone una extensión puntual, nunca se fuerza a una relación genérica.
- Si una biblioteca no ofrece la interfaz que da por hecha la especificación: se adapta a la API estable y se informa, sin fork ni rama de desarrollo.

## 7. Entrega

PR de `equipo-a/motor` con la entrega de AGENTS.md §5. Después viene la comprobación funcional conjunta (especificación §11, paso 3; orden del 19-12-2026 §12) y luego H1, que hace B.
