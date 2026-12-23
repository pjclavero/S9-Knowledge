"""Errores que ve el cliente (PROPUESTA §5.8.5). Ninguno lleva ids, nombres ni motivos: lo que un lector
no ve y lo que no existe dan exactamente la misma respuesta."""
from __future__ import annotations


class ErrorLectura(Exception):
    estado = 500
    mensaje_es = "No se ha podido completar la consulta."

    def __init__(self) -> None:                       # sin argumentos: no hay dónde escribir el motivo
        super().__init__(self.mensaje_es)


class NoEncontrado(ErrorLectura):
    estado = 404
    mensaje_es = "No se ha encontrado lo que buscas."


class SinPermiso(ErrorLectura):
    """Solo por falta de rol, y se decide ANTES de mirar si el objeto pedido existe."""

    estado = 403
    mensaje_es = "Tu cuenta no tiene permiso para usar esta función."


class PeticionInvalida(ErrorLectura):
    """La petición está mal formada, con independencia de lo que haya publicado."""

    estado = 400
    mensaje_es = "La petición no es válida."


class NoDisponible(ErrorLectura):
    estado = 503
    mensaje_es = "La bóveda se está actualizando. Vuelve a intentarlo en unos segundos."
