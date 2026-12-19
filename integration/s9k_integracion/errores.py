"""Errores de la integración. Cada uno lleva un código estable para incidencias."""
from __future__ import annotations


class ErrorIntegracion(Exception):
    codigo = "error_integracion"

    def __init__(self, mensaje: str, *, codigo: str | None = None) -> None:
        super().__init__(mensaje)
        if codigo:
            self.codigo = codigo


class FuenteIlegible(ErrorIntegracion):
    codigo = "fuente_ilegible"


class ProveedorNoDisponible(ErrorIntegracion):
    codigo = "modelo_no_disponible"


class EnvioNoPermitido(ErrorIntegracion):
    """La política de privacidad (`puede_enviar`) prohíbe el envío."""

    codigo = "envio_no_permitido"


class EntradaDemasiadoLarga(ErrorIntegracion):
    """La entrada no cabe en el modelo: no se trunca en silencio."""

    codigo = "entrada_demasiado_larga"


class RespuestaDemasiadoGrande(ErrorIntegracion):
    codigo = "respuesta_demasiado_grande"


class PlazoAgotado(ErrorIntegracion):
    codigo = "plazo_agotado"


class RedireccionRechazada(ErrorIntegracion):
    codigo = "redireccion_rechazada"


class AislamientoBoveda(ErrorIntegracion):
    codigo = "aislamiento_boveda"


class MotorNoDisponible(ErrorIntegracion):
    codigo = "motor_no_disponible"


class ConfiguracionInvalida(ErrorIntegracion):
    """La configuración pide algo que el contrato o la política no permiten."""

    codigo = "configuracion_invalida"


class CredencialNoDisponible(ErrorIntegracion):
    """Sin credencial utilizable. El mensaje nunca contiene la credencial."""

    codigo = "credencial_no_disponible"


class SecretoEnCarga(ErrorIntegracion):
    """La carga hacia un proveedor contiene algo con forma de credencial: no se envía."""

    codigo = "secreto_en_carga"


class PresupuestoAgotado(ErrorIntegracion):
    """El presupuesto de inferencia de la ejecución no admite otra llamada."""

    codigo = "presupuesto_agotado"


class OrigenNoDisponible(ErrorIntegracion):
    """El origen documental (servidor o montaje) no responde: no equivale a documentos borrados."""

    codigo = "origen_no_disponible"
