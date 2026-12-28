"""Pruebas del verificador del gold, del acuerdo entre anotadores, de la resolución
automática, de la muestra y del cálculo de rendimiento (B02.4). Textos sintéticos
(tests/sintetico.py): no proceden del gold ni del reservado.

Cada prueba siembra UN defecto y exige la clase o la cifra que corresponde.
"""
from __future__ import annotations

import copy

import pytest

from s9k_evaluacion.acuerdo import gold_a_lote, medir, recortar
from s9k_evaluacion.adjudicacion import aplicar, clasificar, muestra_humana
from s9k_evaluacion.documentos import desde_texto
from s9k_evaluacion.gold import validar_esquema
from s9k_evaluacion.muestra import seleccionar
from s9k_evaluacion.rendimiento import comparar_con_base, desde_lotes, resumen
from s9k_evaluacion.verificacion import verificar
from sintetico import TEXTO_A, Lote, gold_a, sha

REF = {sha(TEXTO_A): desde_texto(TEXTO_A)}


def clases(hechos, cat=None):
    return {(h.categoria, h.indice): h.clase for h in hechos if cat is None or h.categoria == cat}


def rel(g, i=0):
    return g["documentos"][0]["relaciones"][i]


# ------------------------------------------------------------------ verificador
def test_gold_correcto_todo_verificado_sin_correcciones():
    hechos, nuevo, registro = verificar(gold_a(), REF)
    assert hechos and all(h.clase == "verificado" for h in hechos), [h.informe() for h in hechos if h.clase != "verificado"]
    assert registro == [] and nuevo == gold_a()


def test_offset_desplazado_se_corrige_y_registra():
    g = gold_a()
    ev = rel(g)["evidencia"]
    ev["inicio"] += 3; ev["fin"] += 3
    hechos, nuevo, registro = verificar(g, REF)
    assert clases(hechos)[("relaciones", 0)] == "corregible"
    assert rel(nuevo)["evidencia"] == rel(gold_a())["evidencia"]
    assert registro[0]["motivo"] == "offset_desplazado" and registro[0]["antes"]["inicio"] == ev["inicio"]


def test_cita_con_otros_espacios_se_reancla():
    g = gold_a()
    r = rel(g)
    r["evidencia"]["cita"] = r["evidencia"]["cita"].replace(" ", "\n ", 1)
    hechos, nuevo, _ = verificar(g, REF)
    assert clases(hechos)[("relaciones", 0)] == "corregible"
    assert rel(nuevo)["evidencia"]["cita"] == rel(gold_a())["evidencia"]["cita"]


def test_cita_inventada_requiere_juicio():
    g = gold_a()
    rel(g)["evidencia"]["cita"] = "Marta Ruiz vendió la cooperativa"
    hechos, nuevo, _ = verificar(g, REF)
    h = [x for x in hechos if (x.categoria, x.indice) == ("relaciones", 0)][0]
    assert h.clase == "requiere_juicio" and "cita_no_localizable" in h.motivos
    assert rel(nuevo)["evidencia"]["cita"] == "Marta Ruiz vendió la cooperativa"  # no se toca


def test_cita_ambigua_sin_posicion_requiere_juicio():
    g = gold_a()
    ev = rel(g, 1)["evidencia"]
    ev["cita"], ev["inicio"], ev["fin"] = "cooperativa Alameda", None, None   # aparece tres veces
    hechos, _, _ = verificar(g, REF)
    assert clases(hechos)[("relaciones", 1)] == "requiere_juicio"


def test_mencion_desplazada_y_tipo_en_ingles_se_corrigen():
    g = gold_a()
    e = g["documentos"][0]["entidades"][0]
    e["menciones"][1]["inicio"] += 1; e["menciones"][1]["fin"] += 1
    e["tipo"] = "Person"
    hechos, nuevo, _ = verificar(g, REF)
    assert clases(hechos)[("entidades", 0)] == "corregible"
    e2 = nuevo["documentos"][0]["entidades"][0]
    assert e2["menciones"] == gold_a()["documentos"][0]["entidades"][0]["menciones"] and e2["tipo"] == "Persona"


def test_referencia_inexistente_y_predicado_generico_requieren_juicio():
    g = gold_a()
    rel(g)["objeto"] = "no_existe"
    rel(g, 1)["predicado"] = "relacionado con"
    hechos, _, _ = verificar(g, REF)
    c = clases(hechos)
    assert c[("relaciones", 0)] == "requiere_juicio" and c[("relaciones", 1)] == "requiere_juicio"


def test_polaridad_incoherente_es_aviso_no_correccion():
    g = gold_a()
    rel(g, 4)["polaridad"] = "afirmativa"     # «no conoce a Marta Ruiz»
    hechos, nuevo, _ = verificar(g, REF)
    h = [x for x in hechos if (x.categoria, x.indice) == ("relaciones", 4)][0]
    assert "polaridad_afirmativa_con_negacion_en_la_cita" in h.avisos
    assert rel(nuevo, 4)["polaridad"] == "afirmativa"


def test_otra_extraccion_reancla_fragmento_y_todas_las_citas():
    prefijo = "Cabecera nueva de otra extracción.\n"
    texto = prefijo + TEXTO_A
    g = gold_a()
    g["documentos"][0]["sha256"] = sha(texto)
    hechos, nuevo, registro = verificar(g, {sha(texto): desde_texto(texto)})
    fr = nuevo["documentos"][0]["fragmento"]
    assert (fr["inicio"], fr["fin"]) == (len(prefijo), len(texto))
    assert all(h.clase == "corregible" for h in hechos if h.categoria != "negativos")
    assert any(r["motivo"] == "fragmento_en_coordenadas_de_otra_extraccion" for r in registro)
    assert validar_esquema(nuevo) == []


# ------------------------------------------------------------------ acuerdo y adjudicación
def test_lote_de_una_anotacion_es_valido_y_el_acuerdo_consigo_misma_es_total():
    gold_a_lote(gold_a())   # valida contra el contrato
    m = medir(gold_a(), gold_a())
    for cat, c in m["categorias"].items():
        assert (c["fp"], c["fn"]) == (0, 0), (cat, c)
    casos, _ = clasificar(gold_a(), gold_a(), m)
    assert casos == []


def _casos(g2):
    m = medir(gold_a(), g2)
    return clasificar(gold_a(), g2, m)


def test_polaridad_opuesta_es_contradiccion():
    g2 = gold_a()
    rel(g2, 4)["polaridad"] = "afirmativa"
    casos, _ = _casos(g2)
    assert [(c.clase, c.categoria) for c in casos] == [("contradiccion", "relaciones"), ("solo_anotador_1", "relaciones")]


def test_otra_redaccion_sobre_la_misma_cita_es_equivalente_y_se_anade():
    g2 = gold_a()
    rel(g2, 1)["predicado"], rel(g2, 1)["equivalentes"] = "presta servicio en", []
    casos, alin = _casos(g2)
    assert [c.clase for c in casos] == ["equivalente_por_evidencia", "solo_anotador_1"]
    nuevo, reg = aplicar(gold_a(), casos, alin)
    assert "presta servicio en" in rel(nuevo, 1)["equivalentes"]
    assert medir(nuevo, g2)["categorias"]["relaciones"]["fn"] == 0


def test_hecho_solo_del_anotador_2_entra_como_menor():
    g2 = gold_a()
    g2["documentos"][0]["relaciones"].append(copy.deepcopy(rel(g2, 0)) | {"predicado": "dirige", "equivalentes": []})
    rel(g2, 5)["evidencia"] = {"cita": "Luis Ruiz se incorporó a la cooperativa", "pagina": None,
                               "inicio": TEXTO_A.index("Luis Ruiz se incorporó"),
                               "fin": TEXTO_A.index("Luis Ruiz se incorporó") + len("Luis Ruiz se incorporó a la cooperativa")}
    casos, alin = _casos(g2)
    assert [c.clase for c in casos] == ["solo_anotador_2"]
    nuevo, _ = aplicar(gold_a(), casos, alin)
    añadida = rel(nuevo, 5)
    assert añadida["peso"] == "menor" and añadida["predicado"] == "dirige" and validar_esquema(nuevo) == []


def test_valor_distinto_del_mismo_atributo_es_contradiccion():
    g2 = gold_a()
    a = g2["documentos"][0]["atributos"][1]          # oficio del panadero
    cita = "En Villaverde vive otro Luis"
    a["valor"], a["evidencia"] = "otro Luis", {"cita": cita, "pagina": None, "inicio": TEXTO_A.index(cita),
                                               "fin": TEXTO_A.index(cita) + len(cita)}
    casos, _ = _casos(g2)
    assert ("contradiccion", "atributos") in [(c.clase, c.categoria) for c in casos]


def test_valor_que_no_esta_en_la_cita_se_resuelve_por_el_literal():
    g2 = gold_a()
    g2["documentos"][0]["atributos"][0]["valor"] = 41  # la cita dice 40
    casos, alin = _casos(g2)
    assert ("valor_no_literal_de_a2", "atributos") in [(c.clase, c.categoria) for c in casos]
    nuevo, _ = aplicar(gold_a(), casos, alin)
    assert nuevo["documentos"][0]["atributos"] == gold_a()["documentos"][0]["atributos"]


def test_identidad_fusionada_es_contradiccion():
    g2 = gold_a()
    ents = g2["documentos"][0]["entidades"]
    ents[1]["menciones"] += ents[2]["menciones"]   # Luis Ruiz absorbe al panadero
    del ents[2]
    g2["documentos"][0]["relaciones"] = [r for r in g2["documentos"][0]["relaciones"] if "luis_panadero" not in (r["sujeto"], r["objeto"])]
    g2["documentos"][0]["atributos"] = g2["documentos"][0]["atributos"][:1]
    g2["documentos"][0]["negativos"] = []
    casos, _ = _casos(g2)
    assert any(c.clase == "contradiccion" and c.datos.get("marca") == "fusion_incorrecta" for c in casos)


def test_recortar_deja_solo_la_ventana():
    fin = TEXTO_A.index("En Villaverde vive")
    g = recortar(gold_a(), {0: (0, fin)})
    d = g["documentos"][0]
    assert {e["id"] for e in d["entidades"]} == {"marta", "luis_ruiz", "alameda", "villaverde"}
    assert all(m["inicio"] < fin for e in d["entidades"] for m in e["menciones"])
    assert [r["predicado"] for r in d["relaciones"]] == ["funda", "trabaja en", "es hermano de"]
    assert d["fragmento"] == {"inicio": 0, "fin": fin, "paginas": None, "exhaustivo": True, "muestreo": None}


def test_muestra_humana_incluye_todas_las_contradicciones():
    g2 = gold_a()
    rel(g2, 4)["polaridad"] = "afirmativa"
    casos, _ = _casos(g2)
    elegidos = muestra_humana(casos, por_estrato=0)
    assert [c.clase for c in elegidos] == ["contradiccion"]


# ------------------------------------------------------------------ muestra estratificada
def test_seleccion_corta_en_cuanto_alcanza_el_minimo_y_es_determinista():
    g = gold_a()
    for k in ("relaciones", "atributos", "eventos", "cronologia"):
        g["documentos"][0][k] = []
    texto = TEXTO_A.replace("1990. ", "1990\n\n")      # misma longitud, con un límite de párrafo
    v, res = seleccionar([g], {sha(TEXTO_A): texto}, minimo=1)
    assert [(x.inicio, x.fin, x.fragmento_completo) for x in v] == [(0, texto.index("\n\n"), False)]
    assert res["novela"]["en_muestra"]["entidades"] >= 1
    assert seleccionar([g], {sha(TEXTO_A): texto}, minimo=1)[0] == v
    v2, res2 = seleccionar([gold_a()], {sha(TEXTO_A): TEXTO_A}, minimo=15)
    assert v2[0].fragmento_completo and "entidades" in res2["novela"]["insuficiente"]


# ------------------------------------------------------------------ rendimiento
def _lote(job, wall, frio, inferencia, entrada, salida, chunks=1):
    L = Lote()
    d = L.datos()
    d["job_id"] = job if job.startswith("job:") else d["job_id"]
    d["metrics"].update({"wall_seconds": wall, "chunks_processed": chunks, "chunks_received": chunks,
                         "usage_generation": {"calls": 2, "prompt_tokens": entrada, "completion_tokens": salida,
                                              "inference_seconds": inferencia, "cold_load_seconds": frio}})
    from s9k_contrato.conocimiento import KnowledgeBatch
    return KnowledgeBatch.model_validate(d)


def test_rendimiento_separa_carga_en_frio_y_suma_continuaciones():
    lotes = [_lote("x", 4000, 100, 3000, 20000, 6000, chunks=10), _lote("x", 3300, 0, 3000, 20000, 6000, chunks=10)]
    r = resumen(desde_lotes(lotes))
    (t,) = r["trabajos"].values()
    assert t["lotes"] == 2 and t["segundos_totales"] == 7300 and t["carga_en_frio_s"] == 100
    assert t["ca07"] == "no conforme" and r["CA-07"]["estado"] == "no conforme"   # 7300 s > 7200 s con continuación
    assert t["fragmentos_por_hora"] == pytest.approx(20 / 7200 * 3600)
    assert t["tokens_por_segundo"] == pytest.approx(2.0)
    assert t["segundos_por_1000_tokens_entrada"] == pytest.approx(150.0)


def test_ca09_sin_base_no_evaluable_y_peor_no_conforme():
    nuevo = resumen(desde_lotes([_lote("x", 3600, 60, 3000, 10000, 3000, chunks=10)]))
    base = resumen(desde_lotes([_lote("x", 3600, 60, 3000, 10000, 6000, chunks=20)]))
    assert comparar_con_base(nuevo, None)["estado"] == "no evaluable"
    assert comparar_con_base(nuevo, base)["estado"] == "no conforme"
    assert comparar_con_base(base, base)["estado"] == "conforme"
