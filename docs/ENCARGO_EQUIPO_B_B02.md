# Encargo del Equipo B — preparación paralela a B02 (corpus, evaluador e integración reutilizable)

**Estado:** se ejecuta cuando el propietario apruebe B01. **Rama:** `equipo-b/integracion`, creada por el organizador desde el mismo commit de `main` que `equipo-a/motor`, con su propio worktree. **Normas:** `AGENTS.md`, [`CONTRATO.md`](CONTRATO.md), [`GUIA_EQUIPO_B.md`](GUIA_EQUIPO_B.md) y [`PLAN_DE_PRUEBAS.md`](PLAN_DE_PRUEBAS.md).

## 1. Objetivo

Que al terminar B02 todo esté listo para ejecutar H1 en cuanto se apruebe:

- corpus de calibración congelado y reservado comprometido;
- comparador calibrado;
- línea base completa;
- componentes de integración capaces de producir `SourceChunk` reales y de dar al motor sus proveedores.

Sin desplegar nada, sin escribir en Neo4j y sin integrar Graphiti.

## 2. Qué leer antes de empezar

1. `contracts/README.md` y `contracts/s9k_contrato/` (sobre todo `fuente.py`, `proveedores.py`, `ejecucion.py`, `publicacion.py` y `validacion.py`).
2. [`PLAN_DE_PRUEBAS.md`](PLAN_DE_PRUEBAS.md) §3 a §5 (auditoría, partición, calendario, gold, equivalencia y comparador) y [`CRITERIOS_DE_ACEPTACION.md`](CRITERIOS_DE_ACEPTACION.md).
3. `evaluation/BASELINE.md`.
4. [`INVENTARIO_REUTILIZACION.md`](INVENTARIO_REUTILIZACION.md) §1, §2 y §4.

## 3. Qué hacer

### 3.0 Primer paso y primer hito

1. Revisar el contrato (v1 §6.3) y pedir por `CONTRATO.md` §4, en una PR separada, lo que impida implementarlo.
2. **Primer hito, antes de cualquier otra tarea:** entregar a A los `SourceChunk` del material de calibración (texto y PDF con texto como mínimo), fuera del repositorio y con sus hashes. A depende de ello para medir en B02. Si una modalidad no está lista, se entrega lo disponible y se declara lo que falta.

### 3.1 Corpus y gold

1. Fijar el **formato del gold** como JSON Schema en `evaluation/esquemas/gold-v1.schema.json`, con lo que exige `PLAN_DE_PRUEBAS.md` §4.1: exhaustividad declarada, polaridad, página, negativos estructurados, pesos y procedencia.
2. Convertir los `esperado.json` de diciembre a ese formato **sin cambiar su contenido**. Lo que falta queda marcado como pendiente de anotar.
3. Organizar la **revisión humana** del gold según DP-13 y añadir el material nuevo según DP-14.
4. **Calibración:** congelar manifiesto, gold y comparador con versión y hash antes de que A entregue resultados de B02. En el repositorio solo van el formato del gold, los manifiestos y los hashes; **el gold se guarda fuera** (DT-08). Entregar a A sus `SourceChunk`, nunca el gold.
5. **Reservado:** solo material nuevo (`PLAN_DE_PRUEBAS.md` §3.2). Custodiarlo fuera del repositorio y depositar en él solo su compromiso (SHA-256 del manifiesto y del gold) antes de H1, sin nombres de documento. Ni el material ni los emparejamientos de diciembre llegan a A.

### 3.2 Comparador (`evaluation/`)

1. Implementar el cómputo de `PLAN_DE_PRUEBAS.md` §5 por etapas E1 a E5, ámbito, bóveda, modalidad y categoría, con TP, FP y FN.
2. Implementar la equivalencia semántica de §5.1 y el registro del juez. El juez no es el modelo del motor; cuál es lo fija DP-16.
3. **Calibrarlo** con casos sembrados que demuestren que detecta los ocho errores de v1 §7 P1: hecho falso, hecho faltante, fusión incorrecta, inversión, falta de evidencia, etiqueta en inglés, fuga entre bóvedas y duplicado. Cada caso debe poder ponerse rojo.

### 3.3 Línea base (solo lectura)

Completar en `evaluation/BASELINE.md` lo que falta:

- en VM105: versión de Python y de Neo4j (edición incluida), CPU, RAM, swap y disco, y commit instalado;
- en el servidor de IA: contexto efectivo y hash del modelo.

Solo con órdenes de lectura, sin reiniciar ni cambiar nada, sin anotar credenciales, IPs ni nombres de red, y respetando la franja 01:30-03:45.

### 3.4 Componentes reutilizables de integración (`integration/`)

1. **Productor de `SourceChunk`:** texto, PDF con texto, escaneado (OCR) e imagen o dibujo. Se copian y adaptan los adaptadores multimodales de la V3 (`legacy/v3/data-engine/app/knowledge_v3/multimodal/`, OCR y rasterizado) citando `legacy/v3/<ruta>@v3-archivada`. Fragmentación por estructura natural, `offset_map` verificable y sin glosario.
2. **`ProviderSet` real:** Ollama local para generación (y embeddings, si DP-11 lo autoriza), con un único límite de concurrencia, `puede_enviar` aplicado en todas las salidas y fallo cerrado sin proveedor. Se reutilizan `http_safe` y `security` de la V3.
3. **`CandidateLookup`:** su interfaz y una implementación en memoria para pruebas. La real sobre Neo4j es de B06.
4. Correspondencia entre los estados de la cola de la V3 y `JobProgress`, sin registrar todavía el handler en ningún servicio.

### 3.5 Adaptaciones del contrato

Si al implementar el productor o el comparador encuentras un hueco o un error del contrato, lo pides por `CONTRATO.md` §4 con una PR separada a `main`. No lo resuelves en tu rama.

## 4. Qué reutilizar y qué descartar

- **Reutilizar:** lo que el inventario marca como Conservar o Adaptar para B: multimodal, proveedores, `http_safe`, `security`, cola y worker. Todo se copia, nunca se importa de `legacy/`.
- **Descartar:** el gold y los benchmarks de la V3, la revisión V1 y el motor semántico V3. No hay que montar ningún escritor, web ni instalador en esta fase.

## 5. Archivos

| Puedes crear o modificar | No puedes modificar |
|---|---|
| `evaluation/**` e `integration/**` (con `integration/requirements.txt` fijado y `integration/tests/`) | `engine/`, `contracts/` (solo por petición), `web/` y `deploy/` (B07 y B08), `docs/`, `.github/`, `legacy/` (solo lectura) |

## 6. Tecnología permitida

- Python ≥ 3.11 y `s9k-contrato` 1.x.
- Las dependencias que ya usaba la V3 para lo que reutilizas (pypdf, Pillow, cryptography; tesseract y pdftoppm como binarios). Decláralas fijadas y lístalas en la PR para su aprobación.
- Ninguna dependencia nueva, ningún modelo ni ningún servicio sin pedirlo.

## 7. Pruebas

- **`integration/tests/`:**
  - T01 del lado de B: tus `SourceChunk` validan con el contrato;
  - offsets verificables en las cuatro modalidades con documentos sintéticos;
  - política de privacidad en el `ProviderSet`.
- **`evaluation/`:** las pruebas de calibración del comparador (los ocho errores).
- **CI:** el grupo 3 (que prueba `integration/` y `evaluation/`) debe quedar verde. Ninguna prueba del CI llama al modelo real ni usa documentos del corpus.

## 8. Entregables

PR de `equipo-b/integracion` a `main` con:

1. Formato del gold y manifiestos con los hashes del gold de calibración convertido y revisado. El gold, fuera del repositorio.
2. Compromiso del reservado.
3. Comparador calibrado.
4. `BASELINE.md` completo.
5. Productor de `SourceChunk`, `ProviderSet` y `CandidateLookup` de prueba.
6. Informe breve con lo que falta para H1.
7. La entrega de AGENTS.md §5.

## 9. Cuándo detenerte y pedir autorización

- Cualquier acción que no sea de lectura sobre VM105, Neo4j, Nextcloud o el servidor de IA.
- Una dependencia, un modelo o un servicio nuevos, o enviar documentos a un proveedor externo (también como juez).
- Un cambio del contrato, de los criterios o del gold ya congelado.
- No poder cubrir un ámbito o una modalidad (DP-14): lo declaras y no lo rellenas con material de peor calidad.

**Final:** entregas la PR y te detienes. H1 (B03) empieza solo cuando el propietario apruebe B02.
