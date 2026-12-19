# Encargo del Equipo A — B02: viabilidad del nuevo motor

**Estado:** se ejecuta cuando el propietario apruebe B01. **Rama:** `equipo-a/motor`, creada por el organizador desde el commit de `main` que integra B01, con su propio worktree. **Normas:** `AGENTS.md`, [`CONTRATO.md`](CONTRATO.md), [`GUIA_EQUIPO_A.md`](GUIA_EQUIPO_A.md) y la ficha B02 de [`PLAN_DE_BLOQUES.md`](PLAN_DE_BLOQUES.md).

## 1. Objetivo

Demostrar con datos reales si un motor genérico, con Graphiti como candidato, convierte `SourceChunk` en `KnowledgeBatch` válidos con Qwen 2.5 7B local, y a qué coste. Si no se puede con una adaptación pequeña, compatible y segura, **se declara**: es un resultado válido de B02. No es un motor definitivo ni una medida de calidad, que corresponde a H1 y la hace B.

## 2. Qué leer antes de empezar

1. `contracts/README.md` y el paquete `contracts/s9k_contrato/` (sobre todo `conocimiento.py`, `motor.py`, `proveedores.py` y `validacion.py`).
2. [`VIABILIDAD_GRAPHITI.md`](VIABILIDAD_GRAPHITI.md): riesgos G1 a G11.
3. v1 §5 (contrato), §5.5 (Graphiti), §5.6 (presupuesto) y §9 (consigna de A).
4. [`INVENTARIO_REUTILIZACION.md`](INVENTARIO_REUTILIZACION.md) §2 y §3.
5. [`CRITERIOS_DE_ACEPTACION.md`](CRITERIOS_DE_ACEPTACION.md): lo que medirá H1.

## 3. Qué hacer

0. **Revisar el contrato** (v1 §6.3) y pedir por `CONTRATO.md` §4, en una PR separada, lo que impida implementarlo. Mientras B entrega los `SourceChunk` de calibración (su primer hito), trabaja con los ejemplos de `contracts/ejemplos/v1/` y con fragmentos sintéticos propios.
1. **Verificar Graphiti** (`graphiti-core==1.0.1`) en un entorno virtual dentro de tu worktree. Comprueba G1 a G11 con su API pública, la telemetría desactivada y los tres clientes explícitos (generación, embeddings y reranker). El almacén de candidatos es el que fije DP-12. Si DP-11 o DP-12 no están resueltas, detente en este paso y avisa.
2. **Implementar `KnowledgeEngine`** en `engine/` (`process(chunks, context) -> KnowledgeBatch`):
   - un episodio por fragmento y un `group_id` por bóveda y configuración;
   - conversión del resultado de Graphiti en menciones, entidades, operaciones de identidad, afirmaciones, eventos y evidencias del contrato;
   - **anclaje por código**: cada hecho apunta a una cita exacta del fragmento; si no se encuentra, el hecho no es `sustentado` (G1);
   - polaridad, modalidad y atribución (G2); etiquetas en castellano (G4); tiempo tal como lo documenta la fuente (G5);
   - **verificación de soporte** focalizada: la evidencia sostiene sujeto, predicado, objeto, dirección y polaridad; solo entonces `sustentado`. Solo se publica lo que cumple `es_publicable` (sustentado y `auto_accepted`): lo sustentado sin aceptar queda en revisión pendiente y cuenta como no publicado en H1;
   - lo que solo aparece en una imagen o dibujo se ancla a su región visual; si procede de una descripción de visión, lo verifica un método distinto del modelo que la generó;
   - presupuesto: plazo del `EngineContext`, concurrencia 1 hacia Ollama, respuesta truncada → subdividir o reanudar de forma acotada, `parcial` con pendientes cuando no alcanza;
   - métricas `Usage` reales (llamadas, tokens, segundos, carga en frío aparte).
3. **Validar** cada lote con `validar_lote(batch, chunks)`: cero violaciones es requisito para entregar.
4. **Medir** sobre el material de calibración (`docs/PLAN_DE_PRUEBAS.md` §3.2), que te entrega B como `SourceChunk`: llamadas, tokens, segundos por fragmento, respuestas inválidas y truncadas, y proporción de hechos anclables y con soporte. No calcules P/R oficiales: eso es H1.

## 4. Qué reutilizar y qué descartar

- **Reutilizar:** el paquete `s9k_contrato` (importado, nunca copiado), la API pública de Graphiti y, si te sirven, las primitivas de texto de la V3 (`legacy/v3/data-engine/app/knowledge_v3/multimodal/textutil.py`), copiadas a `engine/` citando `legacy/v3/<ruta>@v3-archivada`.
- **Descartar:** el núcleo semántico de la V3 ([`INVENTARIO_REUTILIZACION.md`](INVENTARIO_REUTILIZACION.md) §3), glosarios, perfiles por obra, `rpg_schema`, consenso y calibraciones antiguas. Puedes leerlos para entender errores pasados, pero no se trasladan.

## 5. Archivos

| Puedes crear o modificar | No puedes modificar |
|---|---|
| `engine/**` (código, `engine/requirements.txt` con versiones fijadas, `engine/tests/`, `engine/README.md` e `engine/INFORME_B02.md`) | `contracts/` (cambios solo por petición, `CONTRATO.md` §4), `integration/`, `web/`, `deploy/`, `evaluation/`, `docs/`, `.github/`, `legacy/` (solo lectura) |

## 6. Tecnología permitida

- Python ≥ 3.11 (el CI usa 3.11), `s9k-contrato` 1.x y `graphiti-core==1.0.1` (solicitada con B01) con sus dependencias.
- Ollama local con `qwen2.5:7b`. Embeddings: lo que resuelva DP-11.
- **Nada más sin pedirlo**: ni otra biblioteca, ni modelo, ni servicio, ni proveedor externo.

## 7. Pruebas

- `engine/tests/`: T02 (anclaje literal, solape, respuesta truncada, estados y plazo; evidencia inconexa nunca promovida) y T03 (alias, homónimos, dirección, negación y fecha desconocida como invariantes). Con un `ProviderSet` falso que devuelve respuestas fijas: comprueban la lógica del motor, **no** su calidad. Pocas y útiles: cada una protege una conducta del contrato.
- El grupo 2 del CI debe quedar verde (contrato y motor). Ninguna prueba del CI llama al modelo real.
- Llamadas reales al modelo: solo fuera del CI, en serie, con un **máximo de 60 min de inferencia en todo B02**, fuera de la franja 01:30-03:45 (copias del servidor) y vigilando que no se degraden otros servicios. Dónde se ejecutan lo fija DP-15.

## 8. Entregables

PR de `equipo-a/motor` a `main` con:

1. `engine/` con `KnowledgeEngine` y sus pruebas, y el lock de dependencias.
2. `engine/INFORME_B02.md` con:
   - G1 a G11, cada uno resuelto, mitigado o incompatible, con evidencia;
   - coste por fragmento;
   - lista exacta de módulos de la V3 reutilizados y retirados;
   - riesgos y esfuerzo para B04 y B05;
   - si Graphiti no sirve, la alternativa con su coste.
3. Lotes completos de la calibración, incluidos los errores y los fragmentos fallidos, guardados **fuera del repositorio** (contienen texto de las fuentes). En el informe, sus hashes.
4. La entrega de AGENTS.md §5: requisitos, archivos, pruebas con su resultado real y desviaciones.

## 9. Cuándo detenerte y pedir autorización

- Necesitas otra dependencia, un modelo nuevo (también de embeddings), un servicio o una base de datos.
- Necesitas cambiar el contrato.
- Graphiti exige métodos privados, un fork o un cambio upstream, o G1, G2 o G6 no tienen una solución de coste razonable. Lo declaras y **no** construyes un segundo extractor para tapar el hueco.
- Vas a superar el presupuesto de inferencia.
- Algo te obliga a tocar infraestructura, el Neo4j de VM105 o archivos de B.

**Final del bloque:** entregas la PR y te detienes. No empiezas B04: depende de H1 y de la decisión del propietario.
