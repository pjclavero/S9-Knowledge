# Encargo del Equipo B — preparación durante B02 (corpus y línea base)

**Estado:**
- La preparación del corpus está autorizada (19-12-2026).
- El comparador, el productor de `SourceChunk` y las adaptaciones de integración empiezan **cuando se apruebe B02.3**.

**Rama:** `equipo-b/integracion`, con su propio worktree.

**Normas:** `AGENTS.md`, [`CONTRATO.md`](CONTRATO.md), [`GUIA_EQUIPO_B.md`](GUIA_EQUIPO_B.md) y [`PLAN_DE_PRUEBAS.md`](PLAN_DE_PRUEBAS.md).

## 1. Objetivo

Que, cuando se apruebe la arquitectura (B02.3), el corpus esté listo:
- material de calibración preparado;
- gold revisado;
- reservado nuevo comprometido;
- línea base completa.

Durante la selección no se modifican componentes funcionales del producto ni se implementan adaptaciones.

## 2. Qué leer antes de empezar

1. `contracts/README.md` y `contracts/s9k_contrato/fuente.py` (el `SourceChunk`).
2. [`PLAN_DE_PRUEBAS.md`](PLAN_DE_PRUEBAS.md) §3 a §5 y [`CRITERIOS_DE_ACEPTACION.md`](CRITERIOS_DE_ACEPTACION.md).
3. `evaluation/BASELINE.md`.
4. [`DECISIONES_TECNICAS.md`](DECISIONES_TECNICAS.md): DP-13, DP-14 y DP-16.

## 3. Qué hacer durante B02.1 a B02.3

### 3.1 Primer hito: fragmentos de calibración para A

Entregar a A, **fuera del repositorio** y con sus hashes, el material de calibración convertido en `SourceChunk` válidos (texto y PDF con texto como mínimo). Durante la selección se pueden producir con un script desechable que use el contrato; el productor definitivo es de B02.4. Nunca se entrega el gold.

### 3.2 Recuperación y revisión del gold (DP-13)

1. Fijar el formato del gold como JSON Schema en `evaluation/esquemas/gold-v1.schema.json` (`PLAN_DE_PRUEBAS.md` §4.1).
2. Convertir los `esperado.json` de diciembre a ese formato **sin cambiar su contenido**. Lo que falte queda marcado como pendiente.
3. **Segunda anotación independiente**, con otro modelo o agente que no sea el motor evaluado, y adjudicación humana de las discrepancias relevantes y de una muestra representativa.
   - Solo se corrigen errores demostrados.
   - No se rehace todo desde cero.
   - Una discrepancia relevante sin persona independiente que la resuelva queda **pendiente**.
   - Una segunda anotación automática **nunca** se presenta como revisión humana.
   - No se traslada al propietario la revisión manual de cientos de elementos.
4. El gold se guarda **fuera del repositorio**; en el repositorio, su formato, sus manifiestos y sus hashes.

### 3.3 Material nuevo y reservado (DP-14)

- Localizar material de **fuentes libres o debidamente autorizadas** para los cuatro ámbitos (rol real, novelas de géneros distintos, historia, y documentación de mundos reales o ficticios) y para todas las modalidades (texto, PDF con texto, PDF escaneado, e imágenes, mapas, dibujos y diagramas).
  - Prioridad: manuales, módulos y documentación oficial de rol disponibles legalmente (por ejemplo, documentos de referencia publicados con licencia abierta).
  - No limitarse a artículos de Wikipedia sobre ambientaciones.
  - La documentación comercial se pide al propietario solo si es imprescindible.
- Registrar fuente, licencia, fecha y hash de cada documento.
- El **reservado** es solo material nuevo y desconocido para A. Se custodia fuera del repositorio y en él solo figura su compromiso (SHA-256 del manifiesto y del gold), sin nombres de documento.
- Se anota con el mismo método (segunda anotación y adjudicación).

### 3.4 Línea base en solo lectura

Completar `evaluation/BASELINE.md`:
- VM105: versión de Python y de Neo4j (edición incluida), CPU, RAM, swap y disco, y commit instalado;
- servidor de IA: contexto efectivo y hash del modelo.

Condiciones:
- solo órdenes de lectura;
- sin anotar credenciales, IPs ni nombres de red;
- respetando la franja 01:30-03:45.

### 3.5 Componentes reutilizables (solo identificarlos)

Confirmar en el inventario qué copiar de `legacy/v3/` para el productor de `SourceChunk`, OCR y visión, proveedores, cola y escritor, sin copiarlo todavía.

## 4. Qué hacer tras aprobarse B02.3

Implementar:
- el productor de `SourceChunk` y el procesamiento documental;
- OCR e interfaces de visión;
- `ProviderSet` (Ollama local, `puede_enviar`, concurrencia 1);
- el **comparador** independiente, calibrado con los ocho errores de v1 §7 P1 y con juez según DP-16;
- la recepción de `KnowledgeBatch`.

Nada de integración costosa, despliegue ni publicación canónica antes de superar H1. El detalle se concretará con la arquitectura aprobada.

## 5. Archivos

| Puedes crear o modificar | No puedes modificar |
|---|---|
| `evaluation/**` (formato del gold, manifiestos, hashes y `BASELINE.md`). Desde B02.4, también `integration/**` | `engine/`, `contracts/` (solo por petición), `web/` y `deploy/` (B07 y B08), `docs/`, `.github/`, `legacy/` (solo lectura) |

El corpus, el gold, el reservado y los documentos de terceros se guardan **fuera** del repositorio, en el almacenamiento de trabajo de B. No se crean copias de seguridad.

## 6. Juez y proveedores (DP-16)

- Para comparar material público puede usarse otro modelo o agente ya disponible, justificando cada juicio con el documento.
- Nada privado, reservado, secreto, credenciales ni datos de infraestructura a proveedores externos.
- No se contratan servicios ni se descargan modelos.

## 7. Entregable durante la selección

Informe breve en la PR de `equipo-b/integracion` con el estado del corpus:
- fragmentos entregados a A;
- gold convertido y revisado (cifras de acuerdo y discrepancias pendientes);
- material nuevo (fuentes, licencias y cobertura de ámbitos y modalidades);
- compromiso del reservado;
- línea base.

Debe incluir la entrega de AGENTS.md §5.

## 8. Cuándo detenerse

- Cualquier acción que no sea de lectura sobre VM105, Neo4j, Nextcloud o el servidor de IA.
- Una dependencia, un modelo o un servicio nuevos, o enviar material no público a un proveedor externo.
- No poder cubrir un ámbito o una modalidad: se declara y no se rellena con material de peor calidad.
