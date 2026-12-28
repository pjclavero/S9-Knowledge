"""Errores de la integración. Cada uno lleva un código estable para incidencias."""
from __future__ import annotations


class ErrorIntegracion(Exception):
    codigo = "error_integracion"
    #: Si el trabajo puede continuar más tarde con el mismo resultado esperado (p. ej. con presupuesto nuevo).
    retryable = False
    #: La petición no se envió o el servicio la rechazó (4xx): se libera la reserva de coste.
    sin_coste = False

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


class DestinoNoPermitido(ErrorIntegracion):
    """La dirección del proveedor no corresponde a lo declarado (local o externo): no se conecta."""

    codigo = "destino_no_permitido"
    sin_coste = True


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
    sin_coste = True


class SecretoEnCarga(ErrorIntegracion):
    """La carga hacia un proveedor contiene algo con forma de credencial: no se envía."""

    codigo = "secreto_en_carga"
    sin_coste = True


class PresupuestoAgotado(ErrorIntegracion):
    """El presupuesto de inferencia de la ejecución no admite otra llamada.

    No es un fallo del proveedor ni de la entrada: la llamada no se envió y el
    trabajo afectado es reintentable (`retryable=True`) cuando haya presupuesto.
    `estimacion` lleva los números con los que se rechazó.
    """

    codigo = "presupuesto_agotado"
    retryable = True

    def __init__(self, mensaje: str, *, estimacion: dict | None = None) -> None:
        super().__init__(mensaje)
        self.estimacion = dict(estimacion or {})


class OrigenNoDisponible(ErrorIntegracion):
    """El origen documental (servidor o montaje) no responde: no equivale a documentos borrados."""

    codigo = "origen_no_disponible"


class SubidaRechazada(ErrorIntegracion):
    """No se ha subido nada; el código dice por qué."""

    codigo = "subida_rechazada"


class SubidaSinConfirmar(ErrorIntegracion):
    """Se envió y no se sabe si el servidor lo guardó: antes de repetirlo hay que mirarlo."""

    codigo = "subida_sin_confirmar"


class SubidaPudoSustituir(SubidaSinConfirmar):
    """El servidor contesta como cuando guarda encima de lo que ya había: no hizo caso de `If-None-Match`."""

    codigo = "pudo_sustituir"


class CosteAgotado(ErrorIntegracion):
    """La petición superaría el tope de gasto declarado para el proveedor externo: no se envía."""

    codigo = "coste_agotado"


class RegresoCambiado(ErrorIntegracion):
    """El documento que ha vuelto ya no es el que se enseñó a quien decide: no se hace nada."""

    codigo = "regreso_cambiado"


class DependenciaSistemaAusente(ConfiguracionInvalida):
    """Falta una herramienta de sistema declarada en `integration/requisitos-sistema.txt` (p. ej. pdftotext)."""

    codigo = "dependencia_sistema_ausente"


class RecursosInsuficientes(ConfiguracionInvalida):
    """La guarda de recursos del servidor de IA no admite ahora empezar: no se escribe nada."""

    codigo = "recursos_insuficientes"


class EsquemaIncompleto(RuntimeError):
    """A Neo4j le faltan restricciones o índices del escritor: sin ellos no hay garantía de unicidad y no se escribe nada."""


class ParadaFinal(BaseException):
    """Modo de carga única: parada definitiva sin reintentos (lo completado queda guardado).

    BaseException para atravesar cualquier `except Exception` del motor: nada la convierte en un fallo
    de llamada ni en un reintento."""

    codigo = "parada_emergencia"


#: Nombres de las excepciones de un servidor caído (p. ej. el controlador de Neo4j) que no se importan aquí.
_PASAJERAS_POR_NOMBRE = frozenset({"ServiceUnavailable", "SessionExpired", "TransientError"})


def es_pasajero(exc: BaseException) -> bool:
    """¿Fallo de disponibilidad (se reintenta más tarde sin gastar un intento) o fallo del propio documento?
    Pasajeros: origen o escritor no disponibles, conexión, tiempo agotado o lo que la excepción declare."""
    if isinstance(exc, (OrigenNoDisponible, ConnectionError, TimeoutError)):
        return True
    if getattr(exc, "pasajero", False) or type(exc).__name__ in _PASAJERAS_POR_NOMBRE:
        return True
    reintentable = getattr(exc, "is_retryable", None)
    try:
        return bool(callable(reintentable) and reintentable())
    except Exception:  # noqa: BLE001
        return False
