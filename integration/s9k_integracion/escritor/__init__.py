"""Escritor canónico único de Neo4j (B06).

- `modelo`, `estado`: etiquetas cerradas, borrador y plan;
- `contexto`, `identidad`, `lectura`, `revelaciones`, `lote`, `catalogo`, `correcciones`: planificación
  pura (entrada + estado publicado -> operaciones), sin Neo4j;
- `escritor`: `EscritorCanonico`, una transacción por orden.

Las reglas de identidad, visibilidad y publicación son las de `s9k_contrato`: aquí se aplican, no se
repiten. De la V3 no se hereda ni la identidad ni la aceptación.
"""
from .conexion import crear_escritor
from .escritor import Almacen, EscritorCanonico, Transaccion

__all__ = ["Almacen", "EscritorCanonico", "Transaccion", "crear_escritor"]
