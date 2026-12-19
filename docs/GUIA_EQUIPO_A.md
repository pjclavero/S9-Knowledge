# Guía del Equipo A — motor de conocimiento

Encargo operativo. Normas: [`CONTRATO.md`](CONTRATO.md), [`RESPONSABILIDADES.md`](RESPONSABILIDADES.md) y [`PLAN_DE_BLOQUES.md`](PLAN_DE_BLOQUES.md). La consigna original está en v1 §9 («Consigna para el Equipo A») y la misión detallada (A01 a A06) en v1 §6.1.

## 1. Misión

Construir un núcleo **genérico y pequeño** que convierta `SourceChunk` en `KnowledgeBatch` con hechos sustentados por evidencia, en castellano, con calidad y coste medidos. Graphiti es el candidato principal; **no está aprobado** hasta que H1 lo demuestre.

## 2. Qué te corresponde, por bloque

| Bloque | Tu entrega |
|---|---|
| B01 | Lista exacta de módulos de la V3 reutilizados y retirados (punto de partida: [`INVENTARIO_REUTILIZACION.md`](INVENTARIO_REUTILIZACION.md) §3). Ficha de Graphiti: versión fijada y hash, licencia, Python, Neo4j efectivo, clientes Ollama de generación y embeddings, reranking, rutas de todas las solicitudes (ninguna externa). Estructuras semánticas del contrato y sus validadores. |
| B02 | Corte vertical real con Qwen 2.5 7B local: entidades, identidades, relaciones dirigidas, atributos, eventos, tiempo, evidencia y etiquetas en castellano desde fragmentos auténticos. Telemetría y lote completo, incluidos errores. Informe de compatibilidad. |
| B03 | Diagnóstico si B lo pide. No calificas tu motor. |
| B04, B05 | Solo las correcciones y capacidades autorizadas tras H1; congelar el motor y sus dependencias con lock; documentación del núcleo. |
| B10 | Lista de piezas antiguas a desactivar y documentación final del núcleo. |

## 3. Reglas específicas

- **Trabajas solo en** `engine/` y en la parte semántica de `contracts/`.
- Usa la **API pública** de la biblioteca. No copies repositorios, no mantengas un fork, no dependas de métodos privados como única vía, no modifiques el código upstream.
- **Los candidatos de Graphiti no son hechos.** Su almacenamiento queda aislado por bóveda y versión; publicar es cosa del escritor de B.
- **Nada específico de una obra:** ni perfiles, ni glosarios, ni tipos o predicados cerrados como condición de admisión, ni ejemplos de libros en los prompts.
- **Salida generativa compacta.** Los ids, hashes y metadatos los calcula el código. Una puntuación del modelo no es una probabilidad.
- **Presupuesto** (texto normativo en v1 §5.6): contexto de 8192 por defecto, ampliado solo con medida que lo justifique; un único límite de concurrencia hacia Ollama; respuesta truncada → subdividir o reanudar de forma acotada; 2 h por trabajo.
- **No toques** `integration/`, `web/`, `deploy/` ni `evaluation/`, ni el escritor canónico, ni la infraestructura.
- **No descargues modelos.** Si hace falta un modelo de embeddings que no está instalado, pídelo con su coste (v1 §7 P0).
- **No ajustes contra el material de evaluación** ni pidas el reservado. Trabajas con el de calibración y con ejemplos sintéticos.
- **Si no hay una adaptación pequeña, compatible y segura**, lo declaras en B02. No construyes un segundo extractor para tapar huecos de Graphiti.

## 4. Cómo entregar

PR desde `equipo-a/motor` con: bloque, REQ cubiertos, commit, lock de dependencias, pruebas ejecutadas con su resultado real, telemetría, salidas completas y desviaciones. Los defectos que te devuelva B se responden con archivo, commit y evidencia de la resolución, **sin modificar pruebas para que pasen**.
