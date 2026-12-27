"""B02.4, punto 2 (24-12-2026): defectos ya anotados que se demuestran sin modelo. Cada arreglo con su caso
contrario inventado, que demuestra que no abre falsos positivos. Nombres inventados.

- R3.7.4: gentilicio con mayúscula en aposición a un nombre propio («Ulrico Brand, Alemán,») no ancla entidad.
- R3.7.5: un nombre parcial («Aldo», núcleo de «Aldo Ferro») resuelve como extremo a la mención completa.
- Cronología: «desde X» / «hasta X» con un solo extremo; un intervalo de un extremo sin marca no se inventa.
"""
from __future__ import annotations

import pytest

from s9k_contrato.comun import TemporalPrecision as T
from s9k_engine import claims as cl
from s9k_engine.engine import clasificar_tramos, colocar_tiempo
from s9k_engine.stanza_adapter import MentionCandidate, Palabra

CH = "chk-prueba"


def _pal(texto, *filas):
    """filas: (palabra, upos, deprel, núcleo o None); cada palabra, por su primera aparición en el texto."""
    pos = {w: (texto.index(w), texto.index(w) + len(w)) for w, _, _, _ in filas}
    return [Palabra(inicio=pos[w][0], fin=pos[w][1], upos=upos, deprel=rel, nucleo=pos[nuc] if nuc else None)
            for w, upos, rel, nuc in filas]


def _men(texto, literal, origen, tipo_ner=None):
    i = texto.index(literal)
    return MentionCandidate(chunk_id=CH, inicio=i, fin=i + len(literal), texto=literal, origen=set(origen),
                            tipo_ner=tipo_ner)


# ------------------------------------------------------------------ R3.7.4
def test_gentilicio_en_aposicion_a_un_nombre_propio_no_es_entidad():
    t = "Ulrico Brand, Alemán, llegó."
    pal = _pal(t, ("Ulrico", "PROPN", "nsubj", "llegó"), ("Brand", "PROPN", "flat", "Ulrico"), (",", "PUNCT", "punct", "Alemán"),
               ("Alemán", "PROPN", "appos", "Ulrico"), ("llegó", "VERB", "root", None))
    ms = [_men(t, "Ulrico Brand", {"ner"}, "PER"), _men(t, "Alemán", {"le_entidad"})]
    clasificar_tramos(ms, pal)
    assert ms[0].no_entidad is None and ms[1].no_entidad == "aposicion_a_nombre_propio"


@pytest.mark.parametrize("t,filas,literal,origen,ner", [
    # Núcleo común: «Brindiz» nombra la ciudad.
    ("La ciudad, Brindiz, cayó.", [("ciudad", "NOUN", "nsubj", "cayó"), (",", "PUNCT", "punct", "Brindiz"),
                                   ("Brindiz", "PROPN", "appos", "ciudad"), ("cayó", "VERB", "root", None)],
     "Brindiz", {"le_entidad"}, None),
    # Sin puntuación («Conde Aimar»): el nombre en aposición a un título es el nombre.
    ("El Conde Aimar llegó.", [("Conde", "PROPN", "nsubj", "llegó"), ("Aimar", "PROPN", "appos", "Conde"),
                               ("llegó", "VERB", "root", None)], "Aimar", {"le_entidad"}, None),
    # Con NER de lugar: otra entidad («Villa Roca, Puerto Gris,»).
    ("Villa Roca, Gris, ardió.", [("Villa", "PROPN", "nsubj", "ardió"), ("Roca", "PROPN", "flat", "Villa"),
                                  (",", "PUNCT", "punct", "Gris"), ("Gris", "PROPN", "appos", "Villa"),
                                  ("ardió", "VERB", "root", None)], "Gris", {"ner", "le_entidad"}, "LOC"),
])
def test_aposicion_que_si_nombra_sigue_siendo_entidad(t, filas, literal, origen, ner):
    m = _men(t, literal, origen, ner)
    clasificar_tramos([m], _pal(t, *filas))
    assert m.no_entidad is None


# ------------------------------------------------------------------ R3.7.5
def test_nombre_de_pila_resuelve_a_la_mencion_completa():
    t = "Aldo Ferro llegó."
    pal = _pal(t, ("Aldo", "PROPN", "nsubj", "llegó"), ("Ferro", "PROPN", "flat", "Aldo"), ("llegó", "VERB", "root", None))
    completo, pila = _men(t, "Aldo Ferro", {"ner"}, "PER"), _men(t, "Aldo", {"le_extremo"})
    cont = clasificar_tramos([completo, pila], pal)
    assert pila.no_entidad == "nombre_parcial" and cont == {pila.clave: completo.clave}


def test_titulo_sin_mencion_que_lo_contenga_sigue_sin_entidad():
    """Caso contrario: «Príncipe» de «Príncipe Odo» sin mención que lo contenga no resuelve a otra («Odo»)."""
    t = "El Príncipe Odo llegó."
    pal = _pal(t, ("Príncipe", "PROPN", "nsubj", "llegó"), ("Odo", "PROPN", "flat", "Príncipe"),
               ("llegó", "VERB", "root", None))
    titulo, nombre = _men(t, "Príncipe", {"le_extremo"}), _men(t, "Odo", {"ner"}, "PER")
    cont = clasificar_tramos([titulo, nombre], pal)
    assert titulo.no_entidad == "nombre_parcial" and cont == {} and nombre.no_entidad is None


# ------------------------------------------------------------------ cronología
class _X:
    def __init__(self, o, ini, fin, prec):
        self.attributes = {"tiempo_texto": o, "tiempo_inicio": ini, "tiempo_fin": fin, "tiempo_precision": prec,
                           "tiempo_calendario": "gregoriano"}


@pytest.mark.parametrize("o,ini,fin,prec,esperado,lugar", [
    ("desde 1302", "1302", None, "exacta", (T.intervalo, "1302", None), "vigencia"),      # abre un periodo
    ("hasta 1305", None, "1305", "anio", (T.intervalo, None, "1305"), "vigencia"),        # lo cierra
    ("desde 1302", "1302", None, "intervalo", (T.intervalo, "1302", None), "vigencia"),
    ("en 1302", "1302", None, "intervalo", (T.desconocida, None, None), "valid_time"),     # sin marca: no es periodo
    ("hasta 1305", "1305", None, "exacta", (T.desconocida, None, None), "valid_time"),     # extremo contrario
    ("hasta 1305", "1305", None, "intervalo", (T.desconocida, None, None), "valid_time"),
    # Casos contrarios: lo que ya estaba bien no cambia.
    ("en 1302", "1302", None, "exacta", (T.exacta, "1302", None), "valid_time"),
    ("de 1302 a 1305", "1302", "1305", "intervalo", (T.intervalo, "1302", "1305"), "vigencia"),
    ("desde 1302 hasta 1305", "1302", "1305", "intervalo", (T.intervalo, "1302", "1305"), "vigencia"),
    ("hacia 1302", "1302", None, "exacta", (T.aproximada, "1302", None), "valid_time"),
])
def test_un_solo_extremo_sigue_la_marca_del_texto(o, ini, fin, prec, esperado, lugar):
    t, motivo = cl.tiempo(_X(o, ini, fin, prec), f"Aldo Ferro gobernó Villa Roca {o}.")
    assert motivo is None and (t.precision, t.start, t.end) == esperado and t.original_text == o
    assert not t.open_end                                   # nunca se infiere que sigue abierto
    sitio = colocar_tiempo("afirmacion", t)
    assert sitio.get(lugar) == t and (lugar == "valid_time" or sitio["valid_time"] is None)
