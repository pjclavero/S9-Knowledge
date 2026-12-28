"""B02.4, ronda 4: rendimiento sin perder garantías (sin modelos).

- prefijo estable (instrucciones + ejemplos) y pasadas agrupadas E… R… para la
  caché de prompt de Ollama, sin perder el contexto de Stanza;
- salida mínima: el modelo devuelve el predicado literal y el código ancla la
  frase completa; extremos, polaridad, modalidad y atribución siguen
  obligatorios y comprobados; en otra lengua el predicado castellano es obligatorio;
- verificación compacta: citas compartidas por número, veredicto por id, sin nota;
- verificación por regla sintáctica solo cuando la sintaxis prueba la proposición;
- caché de respuestas por bóveda y configuración, sin guardar respuestas rotas.
"""
from __future__ import annotations

import dataclasses
import json

import pytest

from s9k_contrato.conocimiento import BatchOutcome, ClaimStatus, SupportMethod, es_publicable
from s9k_contrato.ids import derive_id
from s9k_contrato.proveedores import FinishReason
from s9k_contrato.validacion import validar_lote

from fabricas import (AnalizadorFalso, GeneradorFalso, VerificadorFalso, contexto, documento_stanza, ejecutar, fragmento,
                      respuesta_le, resultado)
from s9k_engine import MotorIntegrado
from s9k_engine.coste import ContadorProveedor
from s9k_engine.langextract_adapter import prefijo_fijo

F = {"f": "+ hecho narrador"}
FIN = "Mood=Ind|Number=Sing|Person=3|Tense=Past|VerbForm=Fin"


def sin_violaciones(lote, *chunks):
    v = validar_lote(lote, {c.chunk_id: c for c in chunks})
    assert v == [], [f"{x.code}@{x.path}: {x.message_es}" for x in v]


def ent(*nombres):
    return [("entidad", n, {"tipo": "persona"}) for n in nombres]


# ------------------------------------------------------------------ prefijo y orden de pasadas
def test_prefijo_estable_pasadas_agrupadas_y_contexto_tras_los_ejemplos():
    a = fragmento("Irene Valdés llegó a Montefrío.", seq=0)
    b = fragmento("Tomás Ruiz vive en Lugarna.", seq=1, inicio=31)
    docs = {a.chunk_id: documento_stanza(a.text, entidades=[("Irene Valdés", "PER")]),
            b.chunk_id: documento_stanza(b.text, entidades=[("Tomás Ruiz", "PER")])}
    gen = GeneradorFalso(ent("Irene Valdés", "Tomás Ruiz"), [])
    cont = ContadorProveedor(gen, textos=(a.text, b.text))
    lote = ejecutar([a, b], cont, VerificadorFalso(), documentos=docs)
    sin_violaciones(lote, a, b)
    assert [x.etapa for x in cont.registro] == ["ER", "ER"]                  # una llamada por fragmento
    pe = prefijo_fijo("ER")
    prompts = [p.prompt for p in gen.peticiones]
    assert all(p.startswith(pe) for p in prompts)
    # La 2.ª llamada reutiliza todo el prefijo fijo (instrucciones + ejemplos).
    assert cont.registro[1].prefijo_comun >= len(pe)
    # El contexto de Stanza no se pierde: va tras los ejemplos y antes del texto.
    p0 = prompts[0]
    i_ctx, i_txt = p0.index("Entidades ya detectadas"), p0.rindex(a.text)
    assert len(pe) <= i_ctx < i_txt and "Irene Valdés (persona)" in p0[i_ctx:i_txt]


def test_entidad_ner_no_repetida_por_e_se_conserva_con_su_tipo():
    ch = fragmento("Irene Valdés llegó a Montefrío.")
    doc = documento_stanza(ch.text, entidades=[("Irene Valdés", "PER"), ("Montefrío", "LOC")])
    gen = GeneradorFalso([("entidad", "Montefrío", {"tipo": "ciudad"})], [])   # E solo precisa un tipo
    lote = ejecutar([ch], gen, VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    tipos = {e.preferred_label: e.entity_type.label_es for e in lote.entities if es_publicable(e.decision)}
    assert tipos == {"Irene Valdés": "persona", "Montefrío": "ciudad"}


# ------------------------------------------------------------------ salida mínima
def test_salida_minima_predicado_literal_y_frase_como_cita():
    texto = "Ana Mora visitó Roma. Luis Pardo visitó París. Ana Mora no conoció a Luis Pardo."
    ch = fragmento(texto)
    r = [("afirmacion", "visitó", {"s": "Luis Pardo", "o": "París", **F}),           # frase elegida por sus extremos
         ("afirmacion", "visitó", {"s": "Eva", "o": "Lima", **F}),                   # ninguna frase: ambiguo
         ("afirmacion", "no conoció a", {"s": "Ana Mora", "p": "conoció a", "o": "Luis Pardo",
                                         "f": "- hecho narrador"}),
         ("afirmacion", "visitó", {"s": "Ana Mora", "o": "Roma", "f": "+ hecho"})]    # factualidad incompleta
    ver = VerificadorFalso(identidad=lambda e: "misma")
    lote = ejecutar([ch], GeneradorFalso(ent("Ana Mora", "Luis Pardo", "Roma", "París"), r), ver)
    sin_violaciones(lote, ch)
    evs = {e.evidence_id: e for e in lote.evidences}
    visito = next(c for c in lote.claims if c.predicate.code == "visito")
    assert evs[visito.evidence_ids[0]].quote == "Luis Pardo visitó París."
    assert evs[visito.evidence_ids[0]].anchor_verified and visito.predicate_original == "visitó"
    assert es_publicable(visito.decision)
    conocio = next(c for c in lote.claims if c.predicate.code == "conocio_a")
    assert conocio.polarity.value == "negativa" and evs[conocio.evidence_ids[0]].quote.startswith("Ana Mora no conoció")
    d = lote.metrics.discarded_by_reason
    # «visitó» de Eva y Lima: ninguna frase tiene sus extremos; no se inventa ninguna.
    assert d.get("anclaje_ambiguo", 0) + d.get("extremo_no_localizado", 0) == 1
    assert d.get("polaridad_omitida_o_invalida") == 1
    assert len(lote.claims) == 2
    # El verificador ve la oración completa (con la negación), no solo el predicado.
    citas = [c for p in ver.peticiones for c in json.loads(p.prompt).get("citas", {}).values()]
    assert "Ana Mora no conoció a Luis Pardo." in citas


def test_extremo_repetido_en_la_frase_se_ata_a_la_aparicion_mas_cercana():
    texto = "Ana Mora vio a Luis Pardo cuando Luis Pardo saludó a Eva Gil."
    ch = fragmento(texto)
    r = [("afirmacion", "saludó a", {"s": "Luis Pardo", "o": "Eva Gil", **F})]
    lote = ejecutar([ch], GeneradorFalso(ent("Ana Mora", "Luis Pardo", "Eva Gil"), r),
                    VerificadorFalso(identidad=lambda e: "insuficiente"))
    sin_violaciones(lote, ch)
    [c] = lote.claims
    suj = next(m for m in lote.mentions if m.entity_id == c.subject_id)
    assert suj.char_start == texto.rindex("Luis Pardo")              # la de la oración del predicado
    assert lote.metrics.discarded_by_reason.get("extremo_no_localizado") is None


def test_salida_minima_en_otra_lengua_exige_predicado_castellano():
    texto = "Irène Valdès habite à Montfroid."
    ch = fragmento(texto, idioma="fr")
    r = [("afirmacion", "habite à", {"s": "Irène Valdès", "o": "Montfroid", **F}),
         ("afirmacion", "habite à", {"s": "Irène Valdès", "p": "vive en", "o": "Montfroid", **F})]
    lote = ejecutar([ch], GeneradorFalso(ent("Irène Valdès", "Montfroid"), r), VerificadorFalso())
    sin_violaciones(lote, ch)
    assert [c.predicate.label_es for c in lote.claims] == ["vive en"]
    assert lote.metrics.discarded_by_reason.get("predicado_no_castellano_o_invalido") == 1


def test_cita_de_solo_nombres_sigue_bloqueada_aunque_la_frase_tenga_mas():
    texto = "Irene Valdés y Tomás Ruiz llegaron al puerto."
    ch = fragmento(texto)
    r = [("afirmacion", "Irene Valdés y Tomás Ruiz", {"s": "Irene Valdés", "p": "es aliada de", "o": "Tomás Ruiz", **F})]
    lote = ejecutar([ch], GeneradorFalso(ent("Irene Valdés", "Tomás Ruiz"), r), VerificadorFalso())
    sin_violaciones(lote, ch)
    [c] = lote.claims
    assert c.decision.reason_code == "evidencia_solo_nombres" and not es_publicable(c.decision)


# ------------------------------------------------------------------ verificación compacta
def test_verificacion_compacta_citas_compartidas_y_respuesta_por_id():
    texto = "Irene Valdés fundó Montefrío y gobernó Lugarna."
    ch = fragmento(texto)
    r = [("afirmacion", "fundó", {"s": "Irene Valdés", "o": "Montefrío", **F}),
         ("afirmacion", "gobernó", {"s": "Irene Valdés", "o": "Lugarna", **F})]

    class Duplica(VerificadorFalso):
        """Responde dos veces al id de «gobernó» (clave JSON duplicada) y omite «fundó»."""

        def generate(self, req):
            self.peticiones.append(req)
            carga = json.loads(req.prompt)
            ids = {e["id"]: e["proposicion"] for e in carga["elementos"]}
            partes = []
            for i, p in ids.items():
                if "gobernó" in p:
                    partes += [f'"{i}":"sustenta"', f'"{i}":"no_sustenta"']
                elif "fundó" not in p or len(ids) == 1:      # «fundó» solo en el reintento
                    partes.append(f'"{i}":"sustenta"')
            res = resultado("{" + ",".join(partes) + "}")
            return res

    ver = Duplica()
    lote = ejecutar([ch], GeneradorFalso(ent("Irene Valdés", "Montefrío", "Lugarna"), r), ver)
    sin_violaciones(lote, ch)
    p, *reintento = [p for p in ver.peticiones if "identidad" not in (p.system or "")]
    carga = json.loads(p.prompt)
    assert list(carga["citas"].values()) == [texto]                  # una sola vez para todos los elementos
    assert all(e["citas"] == ["1"] for e in carga["elementos"])
    assert "nota" not in p.system and '{"c1":"sustenta"' in p.system
    # Ronda 5: cada id pedido es obligatorio y no se admite otro.
    ids = [e["id"] for e in carga["elementos"]]
    assert p.json_schema["required"] == ids and p.json_schema["additionalProperties"] is False
    assert all(p.json_schema["properties"][i]["enum"] == ["no_sustenta", "parcial", "sustenta"] for i in ids)
    # El omitido («fundó») se vuelve a pedir solo y entonces responde; el duplicado
    # («gobernó», dos veredictos) queda no comprobado (no gana el último).
    assert [len(json.loads(x.prompt)["elementos"]) for x in reintento] == [1]
    assert lote.chunk_ids_processed == [ch.chunk_id]
    fundo = next(c for c in lote.claims if c.predicate.code == "fundo")
    gobierno = next(c for c in lote.claims if c.predicate.code == "goberno")
    assert fundo.decision.support.verdict.value == "sustenta"
    assert gobierno.decision.support.verdict.value == "no_comprobado" and not es_publicable(gobierno.decision)
    assert any(i.code == "verificacion_respuesta_incompleta" for i in lote.issues)


# ------------------------------------------------------------------ identidad por nombre común
@pytest.mark.parametrize("veredicto_grupo,elementos_esperados", [("misma", 1), ("insuficiente", 7)])
def test_identidad_mismo_nombre_un_elemento_por_grupo_y_pares_si_no_es_misma(veredicto_grupo, elementos_esperados):
    texto = "Lía llegó. Lía comió. Lía durmió. Lía salió."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Lía", "PER", n) for n in range(4)])
    vistos = []

    def ident(el):
        vistos.append(el)
        return veredicto_grupo if "citas_candidata" not in el else "misma"
    lote = ejecutar([ch], GeneradorFalso([], []), VerificadorFalso(identidad=ident), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    assert len(vistos) == elementos_esperados                         # 1 grupo (+ 6 pares si no es «misma»)
    assert len(vistos[0]["citas"]) == 4 and "citas_candidata" not in vistos[0]
    lias = [m for m in lote.mentions if m.text == "Lía"]
    assert len(lias) == 4 and len({m.entity_id for m in lias}) == 1 and lias[0].entity_id


def test_identidad_grupo_grande_se_parte_con_ancla_comun():
    texto = " ".join(f"Lía vio {i}." for i in range(8))
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Lía", "PER", n) for n in range(8)])
    vistos = []
    lote = ejecutar([ch], GeneradorFalso([], []),
                    VerificadorFalso(identidad=lambda el: vistos.append(el) or "misma"), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    assert [len(v["citas"]) for v in vistos] == [6, 3]                # 8 grupos: ancla + 5, ancla + 2
    assert vistos[0]["citas"][0] == vistos[1]["citas"][0]
    assert len({m.entity_id for m in lote.mentions if m.text == "Lía"}) == 1


# ------------------------------------------------------------------ verificación por regla
_BASE = "Irene Valdés fundó Montefrío."


def _regla(texto, arbol, feats=None, upos=None, r=None, verbos=("fundó",)):
    ch = fragmento(texto)
    feats = {"fundó": FIN, **(feats or {})}
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Montefrío", "LOC")], arbol=arbol,
                           feats=feats, upos=upos, verbos=set(verbos))
    r = r or [("afirmacion", "fundó", {"s": "Irene Valdés", "o": "Montefrío", **F})]
    # Las entidades se sostienen; toda afirmación que llegue al modelo, no: así se ve qué decidió la regla.
    ver = VerificadorFalso(lambda e: "sustenta" if e["id"].startswith("e") else "no_sustenta")
    lote = ejecutar([ch], GeneradorFalso(ent("Irene Valdés", "Montefrío"), r), ver, documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    [c] = lote.claims
    enviadas = [e for p in ver.peticiones for e in json.loads(p.prompt)["elementos"] if e["id"].startswith("c")]
    return c, enviadas


ARBOL = {"Irene": ("fundó", "nsubj"), "Valdés": ("Irene", "flat"), "Montefrío": ("fundó", "obj"), ".": ("fundó", "punct")}


def test_regla_sintactica_sostiene_la_afirmacion_simple():
    c, enviadas = _regla(_BASE, ARBOL)
    assert enviadas == []                                             # sin llamada al verificador generativo
    assert c.decision.status == ClaimStatus.sustentado and es_publicable(c.decision)
    assert c.decision.support.method == SupportMethod.regla and c.decision.support.verdict.value == "sustenta"


@pytest.mark.parametrize("caso", ["negacion", "negacion_en_frase", "atribucion", "comillas", "condicional",
                                  "direccion", "sujeto_equivocado", "preposicion", "preposicion_omitida",
                                  "sin_sintaxis", "subordinada", "subordinada_sin_marca", "coordinada_no_raiz"])
def test_regla_sintactica_no_decide_fuera_de_su_alcance(caso):
    texto, arbol, feats, upos, r, verbos = _BASE, dict(ARBOL), {}, {}, None, ("fundó",)
    if caso == "negacion":          # el modelo se equivoca de polaridad: la frase está negada
        texto = "Irene Valdés no fundó Montefrío."
        arbol["no"] = ("fundó", "advmod")
        feats, upos = {"no": "Polarity=Neg"}, {"no": "ADV"}
    elif caso == "negacion_en_frase":   # negación fuera del verbo: la regla no decide (conservador)
        texto = "Irene Valdés, que no dudó, fundó Montefrío."
        arbol.update({"dudó": ("Irene", "acl"), "que": ("dudó", "nsubj"), "no": ("dudó", "advmod"),
                      ",": ("fundó", "punct"), (",", 1): ("fundó", "punct")})
        feats, upos, verbos = {"no": "Polarity=Neg", "dudó": FIN}, {"no": "ADV", "que": "PRON"}, ("fundó", "dudó")
    elif caso == "atribucion":      # «Según Tomás…»: es de una fuente, no del narrador
        texto = "Según Tomás, Irene Valdés fundó Montefrío."
        arbol.update({"Tomás": ("fundó", "obl"), "Según": ("Tomás", "case"), ",": ("fundó", "punct")})
        upos = {"Según": "ADP"}
    elif caso == "comillas":
        texto = "«Irene Valdés fundó Montefrío»."
    elif caso == "condicional":
        feats = {"fundó": "Mood=Cnd|VerbForm=Fin"}
    elif caso == "direccion":       # la sintaxis dice lo contrario que el modelo
        arbol.update({"Irene": ("fundó", "obj"), "Montefrío": ("fundó", "nsubj")})
    elif caso == "sujeto_equivocado":   # el sujeto sintáctico es «hermano», no Irene Valdés
        texto = "El hermano de Irene Valdés fundó Montefrío."
        arbol.update({"hermano": ("fundó", "nsubj"), "El": ("hermano", "det"), "Irene": ("hermano", "nmod"),
                      "de": ("Irene", "case")})
        upos = {"El": "DET", "de": "ADP", "hermano": "NOUN"}
    elif caso == "preposicion":     # «luchó con» no prueba «luchó contra»
        texto = "Irene Valdés luchó con Montefrío."
        arbol = {"Irene": ("luchó", "nsubj"), "Valdés": ("Irene", "flat"), "Montefrío": ("luchó", "obl"),
                 "con": ("Montefrío", "case"), ".": ("luchó", "punct")}
        feats, upos, verbos = {"luchó": FIN}, {"con": "ADP"}, ("luchó",)
        r = [("afirmacion", "luchó", {"s": "Irene Valdés", "p": "luchó contra", "o": "Montefrío", **F})]
    elif caso == "preposicion_omitida":
        texto = "Irene Valdés luchó con Montefrío."
        arbol = {"Irene": ("luchó", "nsubj"), "Valdés": ("Irene", "flat"), "Montefrío": ("luchó", "obl"),
                 "con": ("Montefrío", "case"), ".": ("luchó", "punct")}
        feats, upos, verbos = {"luchó": FIN}, {"con": "ADP"}, ("luchó",)
        r = [("afirmacion", "luchó", {"s": "Irene Valdés", "o": "Montefrío", **F})]
    elif caso == "sin_sintaxis":
        arbol = None
    elif caso == "subordinada":     # el verbo no es la raíz de la oración
        texto = "Dicen que Irene Valdés fundó Montefrío."
        arbol.update({"fundó": ("Dicen", "ccomp"), "que": ("fundó", "mark")})
        upos, verbos = {"que": "SCONJ", "Dicen": "VERB"}, ("fundó", "Dicen")
    elif caso == "subordinada_sin_marca":   # verbo dependiente (ccomp) sin conjunción
        texto = "Creo Irene Valdés fundó Montefrío."
        arbol.update({"fundó": ("Creo", "ccomp")})
        verbos = ("fundó", "Creo")
    elif caso == "coordinada_no_raiz":    # el verbo no es la raíz ni es completiva (ronda 5)
        texto = "Llovió; Irene Valdés fundó Montefrío."
        arbol.update({"fundó": ("Llovió", "conj"), ";": ("fundó", "punct")})
        verbos = ("fundó", "Llovió")
    c, enviadas = _regla(texto, arbol, feats, upos, r, verbos)
    if caso.startswith("subordinada"):
        # Ronda 5: completiva de un verbo = discurso referido; con atribución «narrador» no
        # se publica ni se verifica (candidato bloqueado).
        assert enviadas == [] and c.decision.reason_code == "atribucion_referida_no_narrador"
    elif caso == "direccion":
        # Ronda 6: el sujeto sintáctico (nsubj) del verbo está en el objeto: dirección invertida,
        # bloqueada antes del verificador (en la comprobación real el verificador la dio por buena).
        assert enviadas == [] and c.decision.reason_code == "direccion_contraria_a_sintaxis"
    else:
        assert len(enviadas) == 1                                     # va al verificador generativo
        assert c.decision.support.method == SupportMethod.modelo
    assert not es_publicable(c.decision)


# ------------------------------------------------------------------ caché de respuestas
def test_cache_reintento_sin_repetir_llamadas_y_aislada_por_boveda():
    ch = fragmento("Irene Valdés llegó a Montefrío.")
    r = [("afirmacion", "llegó a", {"s": "Irene Valdés", "o": "Montefrío", **F})]
    gen = GeneradorFalso(ent("Irene Valdés", "Montefrío"), r)

    class FallaUnaVez(VerificadorFalso):
        fallar = True

        def generate(self, req):
            if self.fallar:
                self.fallar = False
                raise TimeoutError("sin respuesta")
            return super().generate(req)

    motor = MotorIntegrado(analizador=AnalizadorFalso({}))
    ver = FallaUnaVez()
    l1 = motor.process([ch], contexto(gen, ver))
    assert l1.outcome == BatchOutcome.parcial and l1.chunk_ids_pending == [ch.chunk_id]
    n_gen = len(gen.peticiones)
    l2 = motor.process([ch], contexto(gen, ver))                      # reintento del fragmento
    sin_violaciones(l2, ch)
    assert l2.outcome == BatchOutcome.completo and len(gen.peticiones) == n_gen   # respuesta reutilizada
    assert motor.diagnostico["respuestas_reutilizadas"]["ER"] == 1
    # Otra bóveda con el mismo texto: nunca reutiliza respuestas de la primera.
    otra = fragmento("Irene Valdés llegó a Montefrío.", vault="otra-boveda")
    ctx = dataclasses.replace(contexto(gen, VerificadorFalso()), vault_id="otra-boveda",
                              run_id=derive_id("run", "otra-boveda", "r"), job_id=derive_id("job", "otra-boveda", "j"))
    motor.process([otra], ctx)
    assert len(gen.peticiones) == n_gen + 1


def test_cache_no_guarda_respuestas_rotas():
    ch = fragmento("Irene Valdés llegó a Montefrío.")
    llamadas = []

    def e(req):
        llamadas.append(req)
        if len(llamadas) <= 2:          # el intento y su único reintento (M6, tercera revisión)
            return resultado('```json\n{"extractions": [ {"entidad": }\n```')
        return resultado(respuesta_le(ent("Irene Valdés")))
    gen = GeneradorFalso(e, [])
    motor = MotorIntegrado(analizador=AnalizadorFalso({}))
    l1 = motor.process([ch], contexto(gen, VerificadorFalso()))
    assert l1.chunk_ids_failed == [ch.chunk_id] and len(llamadas) == 2
    # La rota no quedó en la caché: se vuelve a preguntar; la buena sí queda y no se vuelve a pedir.
    l2 = motor.process([ch], contexto(gen, VerificadorFalso()))
    assert l2.chunk_ids_processed == [ch.chunk_id] and len(llamadas) == 3
    l3 = motor.process([ch], contexto(gen, VerificadorFalso()))
    assert l3.chunk_ids_processed == [ch.chunk_id] and len(llamadas) == 3
    assert resultado("x", FinishReason.length).finish_reason == FinishReason.length
