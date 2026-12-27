"""B02.4: garantías que ninguna prueba vigilaba (mutaciones supervivientes del calibrado de 50476d21). Una prueba
por garantía, con datos inventados:

- T2_rota_sin_reintento: una respuesta de verificación que no es JSON se pide UNA vez más (no queda pendiente).
- TOK_sin_reserva_en_tokens: con presupuesto de tokens, no se extrae un fragmento cuya verificación no cabría.
- TOK_extraccion_agotada_es_fallo: agotar el presupuesto durante la extracción deja el fragmento PENDIENTE.
- FEC_intervalo_en_cualquier_orden: «1175-1120» con inicio 1175 y fin 1120 no es un intervalo.
- V4_adjetivo_cuantitativo_se_salta: «12 grandes dobles raciones» no son 12 raciones.
"""
from __future__ import annotations

from types import SimpleNamespace

from s9k_contrato.comun import TemporalPrecision as T
from s9k_contrato.proveedores import FinishReason

from fabricas import (AnalizadorFalso, GeneradorFalso, VerificadorFalso, contexto, ejecutar, fragmento, respuesta_le,
                      resultado)
from s9k_engine import MotorIntegrado
from s9k_engine import claims as cl
from test_ronda5 import sin_violaciones

NAR = {"pol": "+", "mod": "hecho", "atr": "narrador"}
TEXTO = "Aldo Ferro llegó a Villa Roca."
E = [("entidad", "Aldo Ferro", {"tipo": "persona"}), ("entidad", "Villa Roca", {"tipo": "ciudad"})]
R = [("afirmacion", "Aldo Ferro llegó a Villa Roca", {"s": "Aldo Ferro", "p": "llegó a", "o": "Villa Roca", **NAR})]


def _tres():
    """Tres fragmentos con textos DISTINTOS: con el mismo texto, la petición de extracción es la misma y la caché de
    respuestas del motor la reutiliza sin llamar al proveedor (no habría segunda llamada que agotar)."""
    return [fragmento(f"{TEXTO[:-1]} el día {i + 1}.", seq=i, inicio=100 * i) for i in range(3)]


def test_respuesta_de_verificacion_no_json_se_pide_una_vez_mas():
    class UnaRota(VerificadorFalso):
        def generate(self, req):
            if not self.peticiones:
                self.peticiones.append(req)
                return resultado("esto no es JSON", FinishReason.stop)
            return super().generate(req)

    ch = fragmento(TEXTO)
    ver = UnaRota()
    lote = ejecutar([ch], GeneradorFalso(E, R), ver)
    sin_violaciones(lote, ch)
    assert lote.chunk_ids_processed == [ch.chunk_id] and lote.chunk_ids_pending == []
    assert len(ver.peticiones) >= 2 and any(i.code == "verificacion_json_invalido" for i in lote.issues)


def test_con_tope_de_tokens_no_se_extrae_lo_que_no_se_podria_verificar():
    """5500 tokens; cada extracción 1000 y cada verificación 100; reserva por fragmento sin verificar, 2000 (suelo).
    Tras el primero (verificado por la sonda) cabe el segundo (1000 + 2000); el tercero ya no (1000 + 2 × 2000)."""
    saldo = [5500]

    class Gen(GeneradorFalso):
        def generate(self, req):
            saldo[0] -= 1000
            return super().generate(req)

    class Ver(VerificadorFalso):
        def generate(self, req):
            saldo[0] -= 100
            return super().generate(req)

    chs = _tres()
    lote = MotorIntegrado(analizador=AnalizadorFalso({})).process(chs, contexto(Gen(E, R), Ver()),
                                                                  tokens_restantes=lambda: saldo[0])
    sin_violaciones(lote, *chs)
    assert chs[0].chunk_id in lote.chunk_ids_processed and chs[2].chunk_id in lote.chunk_ids_pending
    assert any(i.code == "presupuesto_agotado" and i.retryable for i in lote.issues)
    assert saldo[0] >= 0


def test_presupuesto_agotado_en_la_extraccion_deja_el_fragmento_pendiente():
    class Agotado(RuntimeError):
        codigo, retryable = "presupuesto_agotado", True

    class Gen(GeneradorFalso):
        def generate(self, req):
            self.peticiones.append(req)
            if len(self.peticiones) == 2:
                raise Agotado("presupuesto de inferencia agotado")
            return resultado(respuesta_le(E + R))

    chs = _tres()
    lote = ejecutar(chs, Gen(), VerificadorFalso())
    sin_violaciones(lote, *chs)
    assert chs[1].chunk_id in lote.chunk_ids_pending and chs[1].chunk_id not in lote.chunk_ids_failed
    assert lote.chunk_ids_failed == [] and len(lote.chunk_ids_pending) == 2      # el 1 y el que ya no se extrae
    assert lote.chunk_ids_processed == [chs[0].chunk_id]
    assert any(i.code == "presupuesto_agotado" and i.retryable for i in lote.issues)


def test_intervalo_con_guion_al_reves_no_es_intervalo():
    ex = SimpleNamespace(attributes={"tiempo_texto": "1175-1120", "tiempo_inicio": "1175", "tiempo_fin": "1120",
                                     "tiempo_precision": "intervalo", "tiempo_calendario": "gregoriano"})
    t, _ = cl.tiempo(ex, "Aldo Ferro gobernó 1175-1120.")
    assert (t.precision, t.start, t.end) == (T.desconocida, None, None)


def test_adjetivo_cuantitativo_detras_de_otro_adjetivo_no_se_salta():
    def v(cita, val, u, adj):
        r, _ = cl.valor(SimpleNamespace(attributes={"valor": val, "unidad": u, "tipo_valor": "cantidad"}), cita, None,
                        lambda w: "ADJ" if w in adj else "NOUN")
        return r.number
    assert v("repartió 12 grandes dobles raciones.", "12 grandes dobles raciones", "raciones",
             ("grandes", "dobles")) is None
    # Caso contrario: dos adjetivos que no cambian la cantidad se saltan.
    assert v("repartió 12 grandes viejas raciones.", "12 grandes viejas raciones", "raciones",
             ("grandes", "viejas")) == 12.0
