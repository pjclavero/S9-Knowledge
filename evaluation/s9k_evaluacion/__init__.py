"""Comparador independiente del Equipo B (B02.4). Ver evaluation/COMPARADOR.md."""
from .comparador import VERSION_COMPARADOR, comparar
from .gold import cargar, indexar, validar_esquema
from .juez import ConsultaJuez, JuezEquivalencia, JuezNulo, JuezRegistrado, VeredictoJuez

__all__ = ["VERSION_COMPARADOR", "comparar", "cargar", "indexar", "validar_esquema",
           "ConsultaJuez", "JuezEquivalencia", "JuezNulo", "JuezRegistrado", "VeredictoJuez"]
