# Guía del Equipo A — motor de conocimiento

Encargo operativo. Normas: [`CONTRATO.md`](CONTRATO.md), [`RESPONSABILIDADES.md`](RESPONSABILIDADES.md) y [`PLAN_DE_BLOQUES.md`](PLAN_DE_BLOQUES.md). La consigna original está en v1 §9 («Consigna para el Equipo A») y la misión detallada (A01 a A06) en v1 §6.1.

## 1. Misión

Construir un núcleo **genérico y pequeño** que convierta `SourceChunk` en `KnowledgeBatch` con hechos sustentados por evidencia, en castellano, con calidad y coste medidos. La arquitectura (una o dos bibliotecas complementarias) se **selecciona antes de implementar**, en B02.1-B02.3; Graphiti es uno de los candidatos (DO-10, DT-13).

## 2. Qué te corresponde, por bloque

| Bloque | Tu entrega |
|---|---|
| B01 | Lo ejecutó el organizador por orden del propietario: contrato (`contracts/`) y ficha de Graphiti ([`VIABILIDAD_GRAPHITI.md`](VIABILIDAD_GRAPHITI.md)). Desde su aprobación eres dueño de la parte semántica del contrato. |
| B02 | [`ENCARGO_EQUIPO_A_B02.md`](ENCARGO_EQUIPO_A_B02.md): B02.1-B02.3, comparación, comprobaciones mínimas y selección de una arquitectura en [`SELECCION_MOTOR.md`](SELECCION_MOTOR.md); B02.4, tras su aprobación, implementación única. |
| B03 | Diagnóstico si B lo pide. No calificas tu motor. |
| B04, B05 | Solo las correcciones y capacidades autorizadas tras H1; congelar el motor y sus dependencias con lock; documentación del núcleo. |
| B10 | Lista de piezas antiguas a desactivar y documentación final del núcleo. |

## 3. Reglas específicas

- **Trabajas solo en** `engine/`. La parte semántica de `contracts/` es tuya, pero se cambia por petición en una PR aparte (`CONTRATO.md` §4).
- Usa la **API pública** de la biblioteca. No copies repositorios, no mantengas un fork, no dependas de métodos privados como única vía, no modifiques el código upstream.
- **Los candidatos de cualquier biblioteca no son hechos.** Su estado interno queda aislado por bóveda y versión; publicar es cosa del escritor de B.
- **Nada específico de una obra:** ni perfiles, ni glosarios, ni tipos o predicados cerrados como condición de admisión, ni ejemplos de libros en los prompts.
- **Salida generativa compacta.** Los ids, hashes y metadatos los calcula el código. Una puntuación del modelo no es una probabilidad.
- **Presupuesto** (texto normativo en v1 §5.6): contexto de 8192 por defecto, ampliado solo con medida que lo justifique; un único límite de concurrencia hacia Ollama; respuesta truncada → subdividir o reanudar de forma acotada; 2 h por trabajo.
- **No toques** `integration/`, `web/`, `deploy/` ni `evaluation/`, ni el escritor canónico, ni la infraestructura.
- **No descargues modelos.** Si hace falta un modelo de embeddings que no está instalado, pídelo con su coste (v1 §7 P0).
- **No ajustes contra el material de evaluación** ni pidas el reservado. Trabajas con el de calibración y con ejemplos sintéticos.
- **Si ninguna arquitectura cumple razonablemente el contrato**, lo declaras en B02.3 con una propuesta única de núcleo simplificado. No construyes extractores complementarios ni añades bibliotecas para tapar huecos.

## 4. Cómo entregar

PR desde `equipo-a/motor` con: bloque, REQ cubiertos, commit, lock de dependencias, pruebas ejecutadas con su resultado real, telemetría, salidas completas y desviaciones. Los defectos que te devuelva B se responden con archivo, commit y evidencia de la resolución, **sin modificar pruebas para que pasen**.
