# Encargo del Equipo B — B02.4: proveedores, búsqueda de identidades, procesamiento documental y evaluación

**Estado:** autorizado (19-12-2026, DO-12). Se continúa el trabajo de la PR #325; no se rehace.

**Rama:** `equipo-b/integracion`.

**Normas:** `AGENTS.md`, [`CONTRATO.md`](CONTRATO.md), [`GUIA_EQUIPO_B.md`](GUIA_EQUIPO_B.md), [`PLAN_DE_PRUEBAS.md`](PLAN_DE_PRUEBAS.md) y [`CRITERIOS_DE_ACEPTACION.md`](CRITERIOS_DE_ACEPTACION.md).

**Referencia de implementación obligatoria** (léela entera antes de empezar): [`IMPLEMENTACION_MOTOR_INTEGRADO.md`](IMPLEMENTACION_MOTOR_INTEGRADO.md).

## 1. Objetivo

Que el motor de A funcione sobre interfaces reales de B sin tocar Neo4j ni servicios externos. Para ello B prepara:
- los proveedores;
- los embeddings y la búsqueda de candidatos con Sentence Transformers;
- el procesamiento documental recuperado de la V3.

En paralelo, B completa el corpus y el comparador independiente para H1.

## 2. Qué te toca

| Tarea | Contenido | Especificación |
|---|---|---|
| B0 | Precondiciones, junto con A: lock común y la **solicitud única de modelos** (SD-05): paquetes de Stanza por idioma y un modelo de embeddings, con versión, licencia, tamaño, memoria estimada y finalidad. Propuesta inicial: `intfloat/multilingual-e5-small`. Solo metadatos, sin descargar nada. Inventario de RAM, swap, disco y presión real del anfitrión. *Hecho:* lock común en el contrato 1.1.0 (PR #330) y SD-05 aprobada el 19-12-2026; los modelos están instalados con hash en VM110 | §1.1, §5.3, §14 |
| B1 | Contrato y proveedores: PR común coordinada para la búsqueda contextual en `CandidateLookup`, el proveedor local de embeddings en proceso (`ProviderKind`) y los metadatos de versiones. Tú implementas `proveedores.py`; A define la necesidad en `motor.py` | §7 |
| B2 | `EmbeddingModel` con `SentenceTransformer.encode()`, y `CandidateLookup` con coincidencia textual más `semantic_search()` y `pairwise_cos_sim()`, **filtrando por bóveda antes de buscar**. Almacenamiento de evaluación aislado, nunca el Neo4j de VM105. Sin otro algoritmo de similitud ni agrupación usada como confirmación | §5.1 a §5.3 |
| B3 | Procesamiento documental: recuperar de `legacy/v3/` los lectores de PDF, el OCR, la normalización, la fragmentación, los offsets, las regiones visuales, la detección de bóvedas, los proveedores, la seguridad, la cola y el worker. Se adaptan para producir `SourceChunk` y `ProviderSet` (Ollama local, `puede_enviar`, concurrencia 1, `num_ctx` explícito y `finish_reason` honesto). Se copian solo las funciones necesarias, citando su origen | §8, §9 |
| B4 | Corpus y comparador: continuar la PR #325 con el gold del reservado, la adjudicación pendiente y la línea base; comparador independiente calibrado con los ocho errores sembrados. Corpus y comparador se **congelan antes de recibir resultados de A** | §12, §13 |
| B5 | Preparar la ruta `SourceChunk → motor real → KnowledgeBatch` para la comprobación conjunta, sin escritor de producción ni despliegue | §11, pasos 2 y 3 |

## 3. Archivos

| Puedes crear o modificar | No puedes modificar |
|---|---|
| `integration/**` y `evaluation/**` (esquemas, manifiestos, comparador y `BASELINE.md`). En `contracts/`, `proveedores.py`, `fuente.py`, `ejecucion.py`, `publicacion.py` y `web.py`, solo mediante la PR común | `engine/`, `web/` y `deploy/` (B07 y B08), `docs/`, `.github/` y `legacy/` (solo lectura) |

El corpus, el gold, el reservado y los documentos de terceros quedan **fuera** del repositorio. Al equipo A no se le entregan el gold ni el reservado.

## 4. Límites

- Solo los modelos de SD-05 (aprobada), ya instalados; nada se descarga en ejecución. Las pruebas de CI usan vectores simulados deterministas; las métricas reales llegan con los modelos reales.
- Nada de despliegue definitivo (B08), escritura en el Neo4j de producción ni modificación de VM105. La producción de VM105 sigue activa sin cambios hasta su sustitución (DO-13).
- No se envía material reservado ni privado a proveedores externos.
- El equipo B detecta errores del motor; no corrige sus resultados.

## 5. Lugar de trabajo (DO-13, desde el 19-12-2026)

- **Máquina:** la máquina dedicada del proyecto, VM110. El desarrollo, las pruebas y la evaluación se ejecutan allí; el servidor de IA solo se consume por la API de Ollama, sin ejecutar código en él.
- **Usuarios separados por equipo.** Cada equipo trabaja con su propio usuario y su propio clon o worktree; el entorno virtual común (idéntico al lock) y los modelos compartidos son de solo lectura para los equipos.
- **Material reservado:** B lo custodia en la máquina del proyecto con permisos que lo hacen **inaccesible para el usuario de A**. Nunca se copia al repositorio ni a las rutas compartidas.
- **Cerrojo para tareas pesadas.** La máquina tiene 8 GB de RAM y Stanza con correferencia alcanza unos 4,3 GB de memoria residente. Las tareas pesadas (cargar modelos de Stanza o de embeddings, pruebas con modelos reales, evaluación) se ejecutan **de una en una**, tomando antes el cerrojo común acordado entre A y B; las pruebas de CI con objetos simulados no lo necesitan.
- Sin cambios de recursos ni de configuración de la máquina, sin servicios permanentes y sin instalación definitiva antes de B08.
- **Nextcloud:** montaje en solo lectura con el usuario de servicio, sin `--allow-other`; B lo usa para el corpus y la ingesta, nunca para escribir.

## 6. Entrega

PR de `equipo-b/integracion` con la entrega de AGENTS.md §5. Incluye el estado del corpus, los componentes recuperados (con su origen), los proveedores, la búsqueda de candidatos, el comparador y el estado de preparación de H1.
