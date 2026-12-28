"""Interfaz con B (24-12-2026): una excepción del proveedor que se declara pasajera (`pasajero = True`, como
`SinConexion` de la integración) sale del motor sin envolver, en la extracción y en la verificación, para que el
worker espere en vez de dar el trabajo por fallido. Lo ya extraído queda en la caché de respuestas del motor: al
relanzar no se vuelve a pedir. Una excepción no declarada sigue siendo fallo o pendiente del fragmento. Datos inventados."""
from __future__ import annotations

import pytest

from fabricas import AnalizadorFalso, GeneradorFalso, VerificadorFalso, contexto, fragmento
from s9k_engine import MotorIntegrado

NAR = {"pol": "+", "mod": "hecho", "atr": "narrador"}
E = [("entidad", "Aldo Ferro", {"tipo": "persona"}), ("entidad", "Villa Roca", {"tipo": "ciudad"})]
R = [("afirmacion", "Aldo Ferro llegó a Villa Roca", {"s": "Aldo Ferro", "p": "llegó a", "o": "Villa Roca", **NAR})]


class Caida(RuntimeError):
    """Como `SinConexion`: no es un fallo de la llamada, el proveedor no está."""
    pasajero = True


class Rota(RuntimeError):
    """Excepción sin declarar: sigue siendo fallo del fragmento."""


def _chs():
    return [fragmento(f"Aldo Ferro llegó a Villa Roca el día {i + 1}.", seq=i, inicio=100 * i) for i in range(3)]


class Gen(GeneradorFalso):
    def __init__(self, falla_en=None, error=Caida):
        super().__init__(E, R)
        self.falla_en, self.error = falla_en, error

    def generate(self, req):
        if len(self.peticiones) + 1 == self.falla_en:
            self.peticiones.append(req)
            raise self.error("Ollama inalcanzable")
        return super().generate(req)


def test_proveedor_caido_en_la_extraccion_sale_sin_envolver_y_lo_extraido_se_conserva():
    chs, motor = _chs(), MotorIntegrado(analizador=AnalizadorFalso({}))
    with pytest.raises(Caida):
        motor.process(chs, contexto(Gen(falla_en=2), VerificadorFalso()))
    otra = Gen()
    lote = motor.process(chs, contexto(otra, VerificadorFalso()))
    assert len(otra.peticiones) == 2                   # el primer fragmento ya estaba extraído (caché del motor)
    assert sorted(lote.chunk_ids_processed) == sorted(c.chunk_id for c in chs) and not lote.chunk_ids_failed


def test_proveedor_caido_en_la_verificacion_sale_sin_envolver():
    class Ver(VerificadorFalso):
        def generate(self, req):
            raise Caida("Ollama inalcanzable")

    with pytest.raises(Caida):
        MotorIntegrado(analizador=AnalizadorFalso({})).process([fragmento("Aldo Ferro llegó a Villa Roca.")],
                                                               contexto(Gen(), Ver()))


def test_excepcion_no_declarada_sigue_siendo_fallo_del_fragmento():
    """Caso contrario: sin `pasajero`, la extracción rota no sale del motor; el fragmento no se da por leído."""
    chs = _chs()
    lote = MotorIntegrado(analizador=AnalizadorFalso({})).process(chs, contexto(Gen(falla_en=2, error=Rota),
                                                                               VerificadorFalso()))
    assert chs[1].chunk_id in lote.chunk_ids_failed + lote.chunk_ids_pending
    assert chs[1].chunk_id not in lote.chunk_ids_processed


class BusquedaCaida:
    """La búsqueda de candidatas (E5) con la guarda denegando su carga: excepción pasajera."""

    def __init__(self, error=Caida):
        self.error, self.llamadas = error, 0

    def find(self, vault_id, names, limit=10, *, alcance=None):
        self.llamadas += 1
        raise self.error("la guarda deniega cargar los embeddings")

    def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
        self.llamadas += 1
        raise self.error("la guarda deniega cargar los embeddings")

    def get_entity(self, vault_id, entity_id, *, alcance=None):
        raise self.error("la guarda deniega cargar los embeddings")


def test_busqueda_pasajera_sale_del_motor_sin_degradar_el_lote():
    """Revisión de 1788a23f, A2: si la búsqueda cae por algo pasajero (la guarda deniega E5), no se anota
    `busqueda_no_disponible` ni sigue el lote sin candidatas: la excepción sale y el worker espera."""
    b = BusquedaCaida()
    with pytest.raises(Caida):
        MotorIntegrado(analizador=AnalizadorFalso({})).process(_chs(), contexto(Gen(), VerificadorFalso(), b))
    assert b.llamadas >= 1


def test_busqueda_rota_sin_declarar_sigue_siendo_incidencia():
    """Caso contrario: una excepción no declarada pasajera sigue como `busqueda_no_disponible` (no sale)."""
    lote = MotorIntegrado(analizador=AnalizadorFalso({})).process(
        _chs(), contexto(Gen(), VerificadorFalso(), BusquedaCaida(Rota)))
    assert "busqueda_no_disponible" in {i.code for i in lote.issues}
