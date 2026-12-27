"""B02.4 (orden del propietario, 23-12): instrucciones de extracción seleccionables por configuración.

- «er9» es el valor por defecto y la referencia congelada: su prefijo (instrucciones + ejemplos, tal
  como lo ve el modelo) no puede cambiar ni un byte sin cambiar esta prueba a propósito.
- «er10» añade `tv`/`u` y la acotación literal de los valores con número; el comparador lo pone el
  código a partir del texto literal.
- Con cualquiera de las dos, un valor que es SOLO un número con su acotación escrita («al menos 40»)
  se tipa como número con su comparador; un número suelto (puede ser un año) no.
Nombres inventados.
"""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from s9k_contrato.comun import ComparadorValor as K, ValueKind

from fabricas import AnalizadorFalso, GeneradorFalso, VerificadorFalso, ejecutar, fragmento
from s9k_engine import ConfiguracionMotor, MotorIntegrado
from s9k_engine.claims import valor
from s9k_engine.langextract_adapter import VERSION_INSTRUCCIONES, instruccion, prefijo_fijo
from test_motor import afirm, sin_violaciones

#: SHA-256 del prefijo «er9» (con y sin cercas) en 0fa0a9a1, antes de existir «er10».
ER9 = {True: "b66d7077fb9f5c7ba92a717f3f8db31b1aa5dde88b5863d910373e72c735ee0d",
       False: "7233014f399b5bf009cc68f4584f82d4eac1d33080b5233d5cd57e482fd65511"}


def _sha(t: str) -> str:
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("cercas", [True, False])
def test_er9_es_el_valor_por_defecto_y_esta_congelado_byte_a_byte(cercas):
    assert VERSION_INSTRUCCIONES == "er9" and ConfiguracionMotor().instrucciones == "er9"
    assert _sha(prefijo_fijo("ER", cercas)) == ER9[cercas]
    assert _sha(prefijo_fijo("ER", cercas, "er9")) == ER9[cercas]


def test_er10_pide_tipo_unidad_y_acotacion_y_solo_anade():
    nueve, diez = prefijo_fijo("ER"), prefijo_fijo("ER", True, "er10")
    assert "`tv`" not in instruccion() and "`tv`" in instruccion("ER", "er10") and "`u`" in instruccion("ER", "er10")
    assert '"tv":"cantidad"' in diez and '"v":"al menos 40 naves"' in diez and '"tv"' not in nueve
    assert len(diez) > len(nueve)
    with pytest.raises(ValueError):
        instruccion("ER", "er11")
    with pytest.raises(ValueError):
        MotorIntegrado(ConfiguracionMotor(instrucciones="er11"))


def test_er10_se_selecciona_por_configuracion_y_consta_en_el_lote():
    texto = "Irene Valdés mandó al menos 40 naves."
    r = [afirm(texto[:-1], "Irene Valdés", "mandó", valor="al menos 40 naves", tv="cantidad", u="naves")]
    gen = GeneradorFalso([("entidad", "Irene Valdés", {"tipo_es": "persona"})], r)
    ch = fragmento(texto)
    lote = ejecutar([ch], gen, VerificadorFalso(),
                    motor=MotorIntegrado(ConfiguracionMotor(instrucciones="er10"), analizador=AnalizadorFalso({})))
    sin_violaciones(lote, ch)
    assert lote.engine.instructions_version == "er10"
    assert all("Valor con número" in p.prompt for p in gen.peticiones)
    [c] = lote.claims
    assert (c.object_value.kind, c.object_value.number, c.object_value.unit, c.object_value.comparator) == (ValueKind.cantidad, 40, "naves", K.al_menos)


def _v(v, **kw):
    return SimpleNamespace(extraction_text="x", extraction_class="afirmacion", attributes={"v": v, **kw})


@pytest.mark.parametrize("v,esperado", [("al menos 40", (ValueKind.numero, 40, K.al_menos)),
                                        ("más de 300", (ValueKind.numero, 300, K.mas_de)),
                                        ("12 o más", (ValueKind.numero, 12, K.al_menos)),
                                        ("1305", (ValueKind.texto, None, None)),               # ¿un año? no se toca
                                        ("al menos 40 naves", (ValueKind.texto, None, None)),  # ¿unidad? no se infiere
                                        ("el menos 40", (ValueKind.texto, None, None))])
def test_numero_con_acotacion_literal_sin_tv_se_lee_del_texto(v, esperado):
    tv, motivo = valor(_v(v), f"Dijo que eran {v} en total.")
    assert motivo is None and (tv.kind, tv.number, tv.comparator) == esperado
