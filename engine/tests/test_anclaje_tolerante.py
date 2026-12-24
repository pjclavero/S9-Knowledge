"""B02.4: anclaje tolerante SOLO a diferencias de forma (espacios, tildes, comillas, guiones; en los
hechos, mayúsculas). El tramo es el del texto original y la cita del modelo se conserva en el
diagnóstico. Paráfrasis, elipsis, unión de frases e inexistentes siguen sin anclarse (los otros signos y la flexión: test_tramo_literal.py);
si la forma normalizada aparece en más de un sitio, no se adivina. Nombres inventados.
"""
from __future__ import annotations

from fabricas import AnalizadorFalso, GeneradorFalso, VerificadorFalso, contexto, documento_stanza, fragmento
from s9k_engine import MotorIntegrado
from s9k_engine.anchoring import AsignadorApariciones, EstadoAnclaje
from test_ronda5 import entidades, sin_violaciones

F = {"f": "+ hecho narrador"}


def test_entidad_con_otra_forma_se_ancla_al_texto_original():
    texto = "Llegó Íñigo   Sálaz-Brun desde «Puerto Gris»."
    a = AsignadorApariciones(texto)
    b = a.anclar("Inigo Salaz Brun")                              # tildes, espacios y guion
    assert b.estado == EstadoAnclaje.tolerante and texto[b.inicio:b.fin] == "Íñigo   Sálaz-Brun"
    c = a.anclar("\"Puerto Gris\"")                               # comillas distintas
    assert c.estado == EstadoAnclaje.tolerante and texto[c.inicio:c.fin] == "Puerto Gris"
    t2 = "Dijo: espera… y calló."
    d = AsignadorApariciones(t2).anclar("espera... y calló")      # «...» y «…» son el mismo signo
    assert d.estado == EstadoAnclaje.tolerante and t2[d.inicio:d.fin] == "espera… y calló"


def test_entidad_no_tolera_mayusculas_ni_otros_signos_y_no_adivina():
    assert AsignadorApariciones("La flor de Íñigo.").anclar("Flor").estado == EstadoAnclaje.ausente
    assert AsignadorApariciones("Sala, Brun y Puerto.").anclar("Sala Brun").estado == EstadoAnclaje.ausente
    doble = AsignadorApariciones("Íñigo vio a Íñigo.")
    assert doble.anclar("Inigo").estado == EstadoAnclaje.ambiguo        # dos sitios y sin contexto
    b = AsignadorApariciones("Íñigo vio a Íñigo.").anclar("Inigo", pista_inicio=12)
    assert b.estado == EstadoAnclaje.tolerante and b.inicio == 12         # la pista decide


def _lote(texto, cita):
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Tomás Ruiz", "PER"), ("Irene Valdés", "PER")],
                           verbos={"engañó", "huyó"})
    e = entidades(("Tomás Ruiz", "persona"), ("Irene Valdés", "persona"))
    r = [("afirmacion", cita, {"s": "Tomás Ruiz", "p": "engañó", "o": "Irene Valdés", **F})]
    motor = MotorIntegrado(analizador=AnalizadorFalso({ch.chunk_id: doc}))
    lote = motor.process([ch], contexto(GeneradorFalso(e, r), VerificadorFalso()))
    return ch, lote, motor.diagnostico.get("anclajes_tolerantes", [])


def test_hecho_con_tildes_y_mayusculas_distintas_se_ancla_y_conserva_la_cita_del_modelo():
    texto = "Tomás Ruiz engañó siempre a Irene Valdés."
    ch, lote, tol = _lote(texto, "ENGANO siempre a Irene Valdes")
    sin_violaciones(lote, ch)
    [c] = lote.claims
    evs = {x.evidence_id: x.quote for x in lote.evidences}
    assert evs[c.evidence_ids[0]] == texto                       # evidencia = texto original
    assert tol == [{"chunk_id": ch.chunk_id, "clase": "afirmacion", "cita_modelo": "ENGANO siempre a Irene Valdes",
                    "texto_original": "engañó siempre a Irene Valdés", "inicio": 11, "fin": 40}]


def test_hecho_parafraseado_con_elipsis_o_de_dos_frases_sigue_descartado():
    texto = "Tomás Ruiz engañó siempre a Irene Valdés. Ella huyó."
    for cita in ("engañó a Irene Valdés",                      # paráfrasis (falta «siempre»)
                 "engañó siempre … Irene Valdés",              # elipsis
                 "engañó siempre a Irene Valdés Ella huyó",    # dos frases unidas sin el punto
                 "traicionó a Irene Valdés"):                  # inexistente
        _, lote, tol = _lote(texto, cita)
        assert not lote.claims and not tol, cita
    # Otro signo que no cierra frase: no es tolerante, pero desde la orden del propietario del 23-12
    # se ancla al tramo LITERAL (`por_tramo_literal`, test_tramo_literal.py) y nunca se autoacepta.
    _, lote, tol = _lote(texto, "engañó, siempre a Irene Valdés")
    assert not tol and [c.decision.auto_accepted for c in lote.claims] == [False]
