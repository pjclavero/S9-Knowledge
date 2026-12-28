"""B02.4, ronda 3: defectos de la primera comprobación conjunta real (sin modelos).

1) falso completo con verificaciones no ejecutadas; 3) alias explícitos y tramos
coordinados; 4) cargos, gentilicios y descripciones no son entidades; 5) cópula;
6) variante gráfica propuesta como candidata sin fusionar.
"""
from __future__ import annotations

import json

import pytest

from s9k_contrato.comun import Etiqueta
from s9k_contrato.conocimiento import BatchOutcome, Evidence, MentionKind, es_publicable
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import EntityCandidate
from s9k_contrato.proveedores import FinishReason
from s9k_contrato.validacion import validar_lote

from fabricas import (VAULT, BusquedaFalsa, GeneradorFalso, VerificadorFalso, documento_stanza, ejecutar, fragmento,
                      respuesta_le, resultado)

NAR = {"pol": "+", "mod": "hecho", "atr": "narrador"}


def sin_violaciones(lote, *chunks):
    v = validar_lote(lote, {c.chunk_id: c for c in chunks})
    assert v == [], [f"{x.code}@{x.path}: {x.message_es}" for x in v]


class PresupuestoAgotado(RuntimeError):
    codigo, retryable = "presupuesto_agotado", True


class VerificadorQueFalla(VerificadorFalso):
    """Falla (excepción o respuesta cortada) en las peticiones que citan `marca`."""

    def __init__(self, marca, modo):
        super().__init__()
        self.marca, self.modo = marca, modo

    def generate(self, req):
        if self.marca in req.prompt:
            self.peticiones.append(req)
            if self.modo == "excepcion":
                raise PresupuestoAgotado("presupuesto de inferencia agotado")
            return resultado('{"resultados": [', FinishReason.length)
        return super().generate(req)


@pytest.mark.parametrize("modo", ["excepcion", "cortada"])
def test_1_verificacion_no_ejecutada_no_es_completo(modo):
    malo = fragmento("Irene Valdés llegó a Montefrío.", seq=0)
    bueno = fragmento("Tomás Ruiz vive en Lugarna.", seq=1, inicio=100)
    e = [("entidad", n, {"tipo": t}) for n, t in (("Irene Valdés", "persona"), ("Montefrío", "ciudad"),
                                                  ("Tomás Ruiz", "persona"), ("Lugarna", "ciudad"))]
    r = [("afirmacion", "Irene Valdés llegó a Montefrío", {"s": "Irene Valdés", "p": "llegó a", "o": "Montefrío", **NAR}),
         ("afirmacion", "Tomás Ruiz vive en Lugarna", {"s": "Tomás Ruiz", "p": "vive en", "o": "Lugarna", **NAR})]
    ver = VerificadorQueFalla("Montefrío", modo)
    lote = ejecutar([malo, bueno], GeneradorFalso(e, r), ver)
    sin_violaciones(lote, malo, bueno)
    assert lote.outcome == BatchOutcome.parcial
    assert lote.chunk_ids_pending == [malo.chunk_id] and lote.chunk_ids_processed == [bueno.chunk_id]
    assert any(i.code == "verificacion_no_ejecutada" and i.retryable and i.chunk_id == malo.chunk_id for i in lote.issues)
    if modo == "excepcion":   # se propagan el código y el `retryable` del proveedor
        assert any(i.code == "verificacion_error_proveedor" and i.retryable and "presupuesto_agotado" in i.message_es
                   for i in lote.issues)
    assert not any(m.chunk_id == malo.chunk_id for m in lote.mentions)
    assert not any(ev.chunk_id == malo.chunk_id for ev in lote.evidences)
    # Lo verificado del otro fragmento se conserva y es publicable.
    vive = next(c for c in lote.claims if c.predicate.code == "vive_en")
    assert es_publicable(vive.decision)
    # Una respuesta cortada se reintenta UNA vez (tercera revisión, T2); un error del proveedor no. La segunda
    # consolidación no vuelve a pedir lo del fragmento retirado.
    assert len([p for p in ver.peticiones if "Montefrío" in p.prompt]) == (2 if modo == "cortada" else 1)


TEXTO_ALIAS = ("Nicolás Barra fue capitán de la flota. "
               "También fue conocido como Nikolai Barr y Niccolò Barra.")


def test_3_alias_explicitos_coordinados_y_copula():
    ch = fragmento(TEXTO_ALIAS)
    doc = documento_stanza(TEXTO_ALIAS, entidades=[("Nicolás Barra", "PER"), ("Barr", "MISC", 1)],
                           cadenas=[["Nicolás Barra", ("fue", 1)]], verbos={"fue"})
    e = [("entidad", "Nicolás Barra", {"tipo": "persona"}),
         ("entidad", "Nikolai Barr y Niccolò Barra", {"tipo": "persona"})]
    cita = "También fue conocido como Nikolai Barr y Niccolò Barra"
    r = [("afirmacion", cita, {"s": "Nicolás Barra", "p": "fue conocido como", "v": "Nikolai Barr y Niccolò Barra", **NAR}),
         ("afirmacion", "Nicolás Barra fue capitán de la flota",
          {"s": "Nicolás Barra", "p": "fue", "v": "capitán de la flota", **NAR}),
         ("afirmacion", "Nicolás Barra fue capitán de la flota",
          {"s": "Nicolás Barra", "p": "cargo", "v": "capitán de la flota", **NAR})]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    personas = [x for x in lote.entities if not x.is_event]
    assert [x.preferred_label for x in personas] == ["Nicolás Barra"]
    nb = personas[0]
    assert [a.text for a in nb.aliases] == ["Nikolai Barr", "Niccolò Barra"] and es_publicable(nb.decision)
    evs = {x.evidence_id: x.quote for x in lote.evidences}
    # Ronda 4: la cita es la oración completa de Stanza que contiene el tramo extraído.
    assert all(evs[a.evidence_ids[0]] == cita + "." for a in nb.aliases)
    # El tramo coordinado y el nombre parcial siguen como menciones, sin entidad propia.
    coord = next(m for m in lote.mentions if m.text == "Nikolai Barr y Niccolò Barra")
    barr = next(m for m in lote.mentions if m.text == "Barr")
    assert coord.kind == MentionKind.descripcion and coord.entity_id is None and barr.entity_id is None
    assert {m.entity_id for m in lote.mentions if m.text in ("Nikolai Barr", "Niccolò Barra")} == {nb.entity_id}
    # «conocido como» no es una relación; el atributo con nombre sí. Ronda 6: la cópula «fue» solo
    # es la clasificación «ser» si Stanza ve la cópula (aquí no hay árbol): se descarta.
    assert [c.predicate.code for c in lote.claims] == ["cargo"]
    assert lote.metrics.discarded_by_reason.get("predicado_copulativo") == 1


def test_4_cargos_gentilicios_y_descripciones_no_son_entidades():
    texto = ("El General Ulrico Brand llegó con su madre. Alemán de origen, sirvió al Príncipe Odo. "
             "Era Barón y señor. Le recibió el Conde Aimar.")
    ch = fragmento(texto)
    # Etiquetas como las que da Stanza real (medido): «Barón» y «Conde» salen PROPN;
    # «Barón» lleva cópula y «Conde» es núcleo de «Aimar» (appos).
    doc = documento_stanza(texto, entidades=[("Ulrico Brand", "PER"), ("Odo", "PER"), ("Conde Aimar", "PER")],
                           upos={"General": "NOUN", "Alemán": "ADJ", "Príncipe": "NOUN", "Era": "AUX",
                                 "señor": "NOUN"},
                           posesivos={"su"},
                           arbol={"Era": ("Barón", "cop"), "y": ("señor", "cc"), "señor": ("Barón", "conj"),
                                  "Aimar": ("Conde", "appos")})
    e = [("entidad", t, {"tipo": "persona"}) for t in ("General", "Ulrico Brand", "su madre", "Alemán", "Príncipe",
                                                         "Alemán de origen, sirvió al Príncipe Odo", "Odo",
                                                         "Barón", "Conde", "Aimar")]
    lote = ejecutar([ch], GeneradorFalso(e, []), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    assert sorted(x.preferred_label for x in lote.entities) == ["Aimar", "Conde Aimar", "Odo", "Ulrico Brand"]
    for t in ("General", "su madre", "Alemán", "Príncipe", "Alemán de origen, sirvió al Príncipe Odo", "Barón",
              "Conde"):
        m = next(m for m in lote.mentions if m.text == t)
        assert m.entity_id is None and m.kind == MentionKind.descripcion, t
    d = lote.metrics.discarded_by_reason
    assert d.get("cargo_o_nombre_comun") == 2 and d.get("gentilicio_o_adjetivo") == 1
    assert d.get("descripcion_no_entidad") == 2
    assert d.get("predicado_nominal") == 1 and d.get("nombre_parcial") == 1


def test_6_variante_grafica_propuesta_sin_fusion():
    ch = fragmento("Ulrico Brand desembarcó en Brindiz.")
    frase = "La flota partió de Brindisi."
    pub = EntityCandidate(
        entity_id=derive_id("ent", VAULT, "publicada", "Brindisi"), preferred_label="Brindisi",
        entity_type=Etiqueta(code="lugar", label_es="lugar"), retrieved_by=["semantica"], similarity=0.88, nivel_visibilidad="general",
        evidences=[Evidence(evidence_id=derive_id("evd", VAULT, frase), document_id=derive_id("doc", VAULT, "otro"),
                            source_hash="sha256:" + "3" * 64, chunk_id=derive_id("chk", VAULT, "otro"),
                            quote=frase, char_start=0, char_end=len(frase), anchor_verified=True)])

    class Busqueda(BusquedaFalsa):
        def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
            return [pub]
    e = [("entidad", "Ulrico Brand", {"tipo": "persona"}), ("entidad", "Brindiz", {"tipo": "lugar"})]
    lote = ejecutar([ch], GeneradorFalso(e, []), VerificadorFalso(identidad=lambda el: "insuficiente"), Busqueda())
    sin_violaciones(lote, ch)
    brindiz = next(m for m in lote.mentions if m.text == "Brindiz")
    assert pub.entity_id in brindiz.candidate_entity_ids and brindiz.entity_id != pub.entity_id
    ent = next(x for x in lote.entities if x.preferred_label == "Brindiz")
    assert not es_publicable(ent.decision) and lote.identity_operations == []     # retenida, no fusionada
    # Ronda 5: una candidata solo semántica de tipo incompatible (lugar para una persona) ni
    # se verifica ni se propone; la entidad se publica igual.
    ulrico = next(m for m in lote.mentions if m.text == "Ulrico Brand")
    assert pub.entity_id not in ulrico.candidate_entity_ids
    assert es_publicable(next(x for x in lote.entities if x.preferred_label == "Ulrico Brand").decision)


def test_1_lo_que_falta_tras_retirar_fragmentos_se_pregunta():
    """Al retirar un fragmento cambian elementos (aquí, el homónimo sin pareja ya no está retenido): lo que
    falta se pregunta si queda plazo (tercera revisión, T2), en vez de perder el fragmento sano."""
    bueno = fragmento("Tomás Ruiz vive en Lugarna.", seq=0)
    malo = fragmento("Tomás Ruiz llegó a Montefrío.", seq=1, inicio=100)
    e = [("entidad", n, {"tipo": t}) for n, t in (("Tomás Ruiz", "persona"), ("Lugarna", "ciudad"),
                                                  ("Montefrío", "ciudad"))]

    class FallaSoporte(VerificadorQueFalla):
        def generate(self, req):
            if "verificador de identidad" in (req.system or ""):
                return VerificadorFalso.generate(self, req)
            return super().generate(req)
    ver = FallaSoporte("Montefrío", "excepcion")
    lote = ejecutar([bueno, malo], GeneradorFalso(e, []), ver)
    sin_violaciones(lote, bueno, malo)
    # Tercera revisión (T2): «Tomás Ruiz» de `bueno` ya no está retenido; su soporte, que faltaba, se pregunta
    # (queda plazo) y `bueno` se procesa. Solo `malo` queda pendiente.
    assert lote.chunk_ids_pending == [malo.chunk_id] and lote.outcome == BatchOutcome.parcial
    assert any("«Tomás Ruiz» es" in p.prompt for p in ver.peticiones)
