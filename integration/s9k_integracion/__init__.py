"""Integración del Equipo B (B02.4).

Prepara para el motor de A, sin escribir en el grafo canónico:

- `documentos` y `fragmentacion`: lectura de texto y PDF y producción de `SourceChunk`;
- `bovedas`: detección de bóvedas en la raíz de documentos;
- `generacion` y `proveedores`: `ProviderSet` con Ollama local y la política `puede_enviar`;
- `externos` y `nativos`: servicios compatibles con OpenAI, Anthropic y Gemini, con límite de coste;
- `administracion_proveedores`: configuración de proveedores que expondrá la web (B07);
- `embeddings` y `busqueda`: Sentence Transformers en proceso y `CandidateLookup` por bóveda;
- `comprobacion`: ruta `SourceChunk -> motor real de A -> KnowledgeBatch` (B5).
"""
__version__ = "0.1.0"
