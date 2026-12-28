"""Resolución automática de discrepancias entre anotadores (RESOLUCION_AUTOMATICA.md).

Cada prueba fija una regla: el error objetivo se resuelve solo, la discrepancia interpretativa
queda no adjudicada (fuera del cómputo) y nunca se decide a favor de un anotador sin regla."""
from __future__ import annotations

import copy

from s9k_evaluacion import comparar, indexar, validar_esquema
from s9k_evaluacion.adjudicacion import Caso
from s9k_evaluacion.resolucion import NO_ADJUDICADO, Resolutor, cantidad, valores_equivalentes
from sintetico import TEXTO_A, gold_a, lote_correcto, sha

ALIN = {"entidades": {}, "eventos": {}}


def _r(g=None, **kw):
    return Resolutor(g or gold_a(), ALIN, TEXTO_A, **kw)


def _doc(r):
    return r.g["documentos"][0]


def test_cantidades_en_cifra_y_en_letra():
    assert cantidad("ocho leguas") == (8.0, "leguas")
    assert cantidad("mil quinientos") == (1500.0, "")
    assert cantidad("1.500 socios") == (1500.0, "socios")
    assert cantidad("Villaverde") is None
    assert valores_equivalentes(8, "ocho leguas") and valores_equivalentes("40", "cuarenta socios", None, "socios")
    assert not valores_equivalentes(8, "nueve leguas") and not valores_equivalentes("8 km", "8 leguas")


def _caso_atributo(v1, v2, cita2=None):
    a1 = {"sujeto": "alameda", "atributo": "número de socios", "valor": v1, "evidencia": gold_a()["documentos"][0]["atributos"][0]["evidencia"]}
    a2 = copy.deepcopy(a1); a2["valor"] = v2
    if cita2:
        i = TEXTO_A.index(cita2)
        a2["evidencia"] = {"cita": cita2, "pagina": None, "inicio": i, "fin": i + len(cita2)}
    return Caso("contradiccion", "atributos", "boveda-prueba", "socios", datos={"a1": a1, "a2": a2})


def test_r1_mismo_valor_en_letra_no_es_contradiccion():
    r = _r(); r.resolver(_caso_atributo(40, "cuarenta socios"))
    assert r.registro[-1].regla == "R1"
    assert _doc(r)["atributos"][0]["peso"] == "obligatorio"


def test_r2_prevalece_el_unico_valor_literal_en_el_texto():
    g = gold_a(); g["documentos"][0]["atributos"][0]["valor"] = 41          # la 1.ª anotación se equivoca
    r = _r(g); c = _caso_atributo(41, 40)
    r.resolver(c)
    assert r.registro[-1].regla == "R2"
    assert _doc(r)["atributos"][0]["valor"] == 40 and _doc(r)["atributos"][0]["peso"] == "obligatorio"


def test_r6_valor_sin_regla_queda_no_adjudicado():
    g = gold_a(); g["documentos"][0]["atributos"][0]["valor"] = 41
    r = _r(g); r.resolver(_caso_atributo(41, 42))           # ninguno está en el texto ni equivalen: interpretativo
    assert r.registro[-1].regla == "R6" and r.registro[-1].resultado == "interpretativo"
    a = _doc(r)["atributos"][0]
    assert a["peso"] == "menor" and NO_ADJUDICADO in a["pendientes"] and a["valor"] == 41
    assert validar_esquema(r.g) == []


def test_r4_fusiona_duplicados_y_r6_no_fusiona_entidades_distintas():
    g = gold_a(); d = g["documentos"][0]
    dup = copy.deepcopy(next(e for e in d["entidades"] if e["id"] == "villaverde")); dup["id"] = "villaverde_2"
    dup["menciones"] = [dup["menciones"].pop()]; d["entidades"].append(dup)
    d["relaciones"][3]["objeto"] = "villaverde_2"
    r = _r(g)
    r.resolver(Caso("contradiccion", "entidades", "boveda-prueba", "id", datos={"marca": "fusion_incorrecta", "a1": ["villaverde", "villaverde_2"]}))
    assert r.registro[-1].regla == "R4"
    assert r.entidad("villaverde_2") is None and len(r.entidad("villaverde")["menciones"]) == 2
    assert _doc(r)["relaciones"][3]["objeto"] == "villaverde"
    # Dos homónimos declarados nunca se fusionan por regla: quedan no adjudicados.
    r = _r()
    r.resolver(Caso("contradiccion", "entidades", "boveda-prueba", "id", datos={"marca": "fusion_incorrecta", "a1": ["luis_ruiz", "luis_panadero"]}))
    assert r.registro[-1].regla == "R6"
    assert {r.entidad(x)["peso"] for x in ("luis_ruiz", "luis_panadero")} == {"menor"}


def test_r6_relacion_disputada_sale_del_computo():
    r = Resolutor(gold_a(), {"entidades": {"m": "marta", "a": "alameda"}, "eventos": {}}, TEXTO_A)
    r.resolver(Caso("contradiccion", "relaciones", "boveda-prueba", "pol", datos={"a2": {"sujeto": "m", "objeto": "a"}}))
    rel = _doc(r)["relaciones"][0]
    assert rel["peso"] == "menor" and NO_ADJUDICADO in rel["pendientes"]
    inf = comparar([indexar(r.g)], [lote_correcto(frozenset({"r_funda"})).lote()], textos={sha(TEXTO_A): TEXTO_A}, minimo=1)
    assert inf["por_boveda"]["boveda-prueba"]["etapas"]["E4"]["relaciones"]["fn"] == 0   # ya no cuenta como faltante


def test_r5_tipo_disputado_acepta_las_dos_lecturas_en_el_comparador():
    g = gold_a(); g["documentos"][0]["entidades"][0]["tipo"] = "Cooperativista anónimo"
    tx = {sha(TEXTO_A): TEXTO_A}
    sin = comparar([indexar(g)], [lote_correcto().lote()], textos=tx, minimo=1)
    assert sin["por_boveda"]["boveda-prueba"]["etapas"]["E4"]["entidades"]["fn"] == 1      # el control falla
    r = _r(g)
    r.resolver(Caso("contradiccion", "entidades", "boveda-prueba", "tipo",
                    datos={"marca": "tipo_incompatible", "pares": ["Cooperativista anónimo", "Persona"], "entidades": [["marta"]]}))
    assert r.registro[-1].regla == "R5" and r.entidad("marta")["tipos_aceptados"] == ["Persona"]
    assert validar_esquema(r.g) == []
    con = comparar([indexar(r.g)], [lote_correcto().lote()], textos=tx, minimo=1)
    e = con["por_boveda"]["boveda-prueba"]["etapas"]["E4"]["entidades"]
    assert e["fn"] == 0 and e["fp"] == 0


def test_r8_bajo_acuerdo_excluye_salvo_solape_de_menciones():
    g = gold_a(); d = g["documentos"][0]
    a2 = copy.deepcopy(d["entidades"][3]); a2.update(id="a2-coop", nombre="cooperativa", pendientes=["solo_anotador_2"], peso="menor")
    d["entidades"].append(a2)
    r = _r(g, bajo_acuerdo=True)
    r.resolver(Caso("solo_anotador_1", "entidades", "boveda-prueba", "alameda", datos={"a1": "alameda"}))
    r.resolver(Caso("solo_anotador_1", "entidades", "boveda-prueba", "villaverde", datos={"a1": "villaverde"}))
    r.resolver(Caso("solo_anotador_1", "relaciones", "boveda-prueba", "rel", datos={"a1": d["relaciones"][1]}))
    assert [x.regla for x in r.registro] == ["R8a", "R8", "R8"]
    assert r.entidad("alameda")["peso"] == "obligatorio" and r.entidad("villaverde")["peso"] == "menor"
    assert _doc(r)["relaciones"][1]["peso"] == "menor"
    # Sin bajo acuerdo, «solo anotador 1» no se toca.
    r = _r(); r.resolver(Caso("solo_anotador_1", "entidades", "boveda-prueba", "v", datos={"a1": "villaverde"}))
    assert r.entidad("villaverde")["peso"] == "obligatorio" and not r.registro


def test_r9_lectura_dudosa_alias_o_no_adjudicado():
    r = _r()
    i = TEXTO_A.index("Villaverde")
    r.transcripcion({"id": "t1", "inicio": i + 5, "fin": i + 6, "lectura": "v", "alternativas": ["b"]}, solo_nombre=True)
    assert "Villaberde" in r.entidad("villaverde")["alias"]
    r = _r(); j = TEXTO_A.index("1990")
    r.transcripcion({"id": "t2", "inicio": j, "fin": j + 4, "lectura": "1990", "alternativas": ["1996"]}, solo_nombre=False)
    ev = next(e for e in _doc(r)["eventos"] if e["id"] == "fundacion")
    assert ev["peso"] == "menor" and NO_ADJUDICADO in ev["pendientes"]
    assert _doc(r)["eventos"][1]["peso"] == "obligatorio"
