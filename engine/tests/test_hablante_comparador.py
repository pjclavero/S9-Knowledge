"""Contrato 1.2.0 en el motor: `Attribution.speaker_text` y `TypedValue.comparator`.

Ambos salen de lo que el modelo ya devuelve (hablante literal, valor) y de la cita; nada se
infiere ni depende de una obra. Nombres inventados.
"""
from __future__ import annotations

import pytest

from s9k_contrato.comun import ComparadorValor as K
from s9k_contrato.conocimiento import AttributionKind
from s9k_contrato.publicacion import clave_logica_afirmacion

from fabricas import GeneradorFalso, VerificadorFalso, documento_stanza, ejecutar, fragmento
from s9k_engine.claims import comparador, texto_del_hablante, Extremo
from test_motor import NAR, sin_violaciones


def test_hablante_sin_resolver_conserva_su_mencion_y_distingue_la_afirmacion():
    texto = ("Un guardia dice que Irene Valdés robó la Corona Blanca. "
             "Un mercader dice que Irene Valdés robó la Corona Blanca.")
    ch = fragmento(texto)
    e = [("entidad", "Irene Valdés", {"tipo_es": "persona"}), ("entidad", "Corona Blanca", {"tipo_es": "objeto"})]
    base = {"sujeto": "Irene Valdés", "predicado_es": "robó", "predicado_original": "robó",
            "objeto": "la Corona Blanca", "polaridad": "afirmativa", "modalidad": "hecho", "atribucion": "personaje",
            "verbo_atribucion": "dice"}
    r = [("afirmacion", "Un guardia dice que Irene Valdés robó la Corona Blanca", {**base, "hablante": "Un guardia"}),
         ("afirmacion", "Un mercader dice que Irene Valdés robó la Corona Blanca", {**base, "hablante": "Un mercader"})]
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Irene Valdés", "PER", 1),
                                             ("Corona Blanca", "MISC"), ("Corona Blanca", "MISC", 1)])
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(identidad=lambda el: "misma"),
                    documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    # Localizado en la cita, el hablante se resuelve a su entidad y su mención literal se conserva.
    assert sorted(c.attribution.speaker_text for c in lote.claims) == ["Un guardia", "Un mercader"]
    assert len({clave_logica_afirmacion(c) for c in lote.claims}) == 2


def test_hablante_ambiguo_queda_sin_entidad_y_con_su_mencion():
    # «guardia» aparece dos veces en la cita: el motor no elige a cuál se refiere (sin entidad).
    cg = "Un guardia dice al otro guardia que Irene Valdés robó la Corona Blanca"
    cm = "Un mercader dice al otro mercader que Irene Valdés robó la Corona Blanca"
    texto = cg + ". " + cm + "."
    ch = fragmento(texto)
    e = [("entidad", "Irene Valdés", {"tipo_es": "persona"}), ("entidad", "Corona Blanca", {"tipo_es": "objeto"})]
    base = {"sujeto": "Irene Valdés", "predicado_es": "robó", "predicado_original": "robó",
            "objeto": "la Corona Blanca", "polaridad": "afirmativa", "modalidad": "hecho", "atribucion": "personaje",
            "verbo_atribucion": "dice"}
    r = [("afirmacion", cg, {**base, "hablante": "guardia"}), ("afirmacion", cm, {**base, "hablante": "mercader"})]
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Irene Valdés", "PER", 1),
                                             ("Corona Blanca", "MISC"), ("Corona Blanca", "MISC", 1)])
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(identidad=lambda el: "misma"),
                    documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    assert sorted(c.attribution.speaker_text for c in lote.claims) == ["guardia", "mercader"]
    assert all(c.attribution.speaker_entity_id is None for c in lote.claims)
    assert len({clave_logica_afirmacion(c) for c in lote.claims}) == 2   # ya no se funden


def test_texto_del_hablante_solo_personaje_o_fuente_y_literal():
    h = Extremo("un guardia")
    cita = "según dijo un guardia, la puerta estaba abierta"
    assert texto_del_hablante(AttributionKind.personaje, h, cita) == "un guardia"
    assert texto_del_hablante(AttributionKind.fuente, h, cita) == "un guardia"
    assert texto_del_hablante(AttributionKind.rumor, h, cita) is None
    assert texto_del_hablante(AttributionKind.narrador, h, cita) is None
    assert texto_del_hablante(AttributionKind.personaje, Extremo("un centinela"), cita) is None   # no está en la cita
    assert texto_del_hablante(AttributionKind.personaje, None, cita) is None


@pytest.mark.parametrize("original,cita,esperado", [
    ("12", "La flota tenía al menos 12 barcos", K.al_menos),
    ("al menos 12", "tenía al menos 12 barcos", K.al_menos),
    ("12", "eran 12 o más", K.al_menos),
    ("300", "con más de 300 jinetes", K.mas_de),
    ("300", "no más de 300 jinetes", K.como_maximo),
    ("5", "menos de 5 torres", K.menos_de),
    ("40", "unos 40 remeros", K.aproximado),
    ("12", "La flota tenía 12 barcos", None),                # sin marca: sin declarar
    ("12", "más de 120 velas y 12 barcos", None),           # «más de» acota a 120, no a 12
    ("5", "menos de 5 y al menos 5", None),                 # marcas distintas: no se elige
    ("12", "más de 120 barcos", None),                      # «12» dentro de «120» no es el valor
])
def test_comparador_literal(original, cita, esperado):
    assert comparador(original, cita) == esperado


def test_comparador_en_el_lote():
    texto = "La flota de Montefrío tenía al menos 12 barcos. La flota de Montefrío tenía 12 barcos."
    ch = fragmento(texto)
    e = [("entidad", "Montefrío", {"tipo_es": "ciudad"})]
    a = {"sujeto": "Montefrío", "predicado_es": "tenía barcos", "predicado_original": "tenía", "valor": "12",
         "tipo_valor": "numero", **NAR}
    r = [("afirmacion", "La flota de Montefrío tenía al menos 12 barcos", a),
         ("afirmacion", "La flota de Montefrío tenía 12 barcos", a)]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(identidad=lambda el: "misma"))
    sin_violaciones(lote, ch)
    comps = sorted((c.object_value.comparator or "-") for c in lote.claims)
    assert comps == ["-", K.al_menos]
    assert len({clave_logica_afirmacion(c) for c in lote.claims}) == 2
