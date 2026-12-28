"""Reanclaje del gold OCR sobre el texto OCR del producto (OCR_GOLD.md).

Calibran la regla con errores de OCR sembrados en textos sintéticos neutros:
cada prueba fija una propiedad cuya rotura haría que la evaluación de un
escaneado o una imagen fuese falsa (anclar donde no es, no anclar lo que sí
está o contar fuera de alcance lo que está dentro). La prueba con Tesseract
real se omite si Tesseract o poppler no están instalados.
"""
from __future__ import annotations

import copy
import os
import random
import subprocess
import zlib

import pytest

from s9k_evaluacion import comparar, indexar, validar_esquema
from s9k_evaluacion import reanclaje as R
from s9k_evaluacion.gold import Fragmento
from sintetico import TEXTO_A, gold_a, lote_correcto, sha
from sintetico import Lote


# --------------------------------------------------------------------------- distancia
def test_myers_coincide_con_la_programacion_dinamica():
    rnd = random.Random(20261220)
    for _ in range(400):
        p = "".join(rnd.choice("abc") for _ in range(rnd.randint(1, 9)))
        t = "".join(rnd.choice("abc") for _ in range(rnd.randint(1, 40)))
        for anclado in (False, True):
            assert R._myers(p, t, anclado) == R.distancia_semiglobal(p, t, anclado), (p, t, anclado)


def test_normalizar_une_cortes_quita_acentos_y_recuerda_posiciones():
    t = "la señora D.ª Marga-\nrita, gestión"
    n, pos = R.normalizar(t)
    assert n == "lasenoradamargaritagestion"
    assert t[pos[n.index("margarita")]] == "M" and t[pos[-1]] == "n"


# --------------------------------------------------------------------------- localizar
REF = ("En el año 1490 firmó el contrato la señora D.ª Marga-\nrita, por el cual cedía á su hermano la gestion del\n"
       "taller durante su vida, y nombraba heredero al sobrino\nD. Tomas si no quedaba hijo alguno.")
OCR = ("16 HISTORIA DEL TALLER\nEn el ano 14ó0 firmó el contrato la señora D.* Marga—\nrita, por el cual cedia 4 su "
       "hermano la gestión del taller durante su vida, y nombraba heredero al sobrino D. Tomas si no quedaba hijo alguno.")


@pytest.mark.parametrize("cita,esperado", [
    ("firmó el contrato la señora D.ª Marga-\nrita", "firmó el contrato la señora D.* Marga—\nrita"),
    ("cedía á su hermano la gestion", "cedia 4 su hermano la gestión"),
    ("D. Tomas", "D. Tomas"),
])
def test_ancla_citas_con_errores_de_ocr(cita, esperado):
    a = REF.index(cita)
    anc = R.localizar(REF, a, a + len(cita), OCR)
    assert anc.estado == "anclado"
    assert OCR[anc.inicio:anc.fin] == esperado


def test_basura_intercalada_por_el_ocr_no_estira_el_anclaje():
    # Mención al principio de su bloque: la mejor aparición del contexto empieza
    # después del tramo verdadero, porque sustituir la basura sale más barato.
    for ref, prod in [("el uso diario.\nConsulte la tabla siete", "el uso diario¿2.\nLo y V 0 a — o\nPO Consulte la tabla siete"),
                      ("Va al uso diario.\nConsulte la tabla siete", "Va al uso diario¿2.\nLo y V 0 a — o\nPO Consulte la tabla siete")]:
        a = ref.index("uso diario")
        anc = R.localizar(ref, a, a + len("uso diario"), prod)
        assert anc.estado == "anclado" and prod[anc.inicio:anc.fin] == "uso diario", prod[anc.inicio:anc.fin]


def test_no_ancla_lo_que_el_ocr_ha_perdido():
    sin_frase = OCR.replace("y nombraba heredero al sobrino D. Tomas si no quedaba hijo alguno.", "")
    cita = "nombraba heredero al sobrino\nD. Tomas"
    a = REF.index(cita)
    anc = R.localizar(REF, a, a + len(cita), sin_frase)
    assert anc.estado == "no_localizado" and anc.inicio is None


def test_cita_repetida_se_resuelve_por_contexto_o_no_se_ancla():
    ref = "Ana vio el río. Luego Pedro vio el río y se fue."
    prod = "Ana vio el rio. Luego Pedro vio el rio y se fue."
    a = ref.index("vio el río", 10)               # la segunda aparición
    anc = R.localizar(ref, a, a + len("vio el río"), prod)
    assert anc.estado == "anclado" and anc.inicio == prod.index("vio el rio", 10)
    # Con contexto, la segunda aparición se distingue de la primera...
    ref2, prod2 = "vio el río. vio el río.", "vio el rio. vio el rio."
    anc2 = R.localizar(ref2, 12, 22, prod2)
    assert anc2.estado == "anclado" and anc2.inicio == 12
    # ...sin él (rótulos sueltos), falla cerrada: ambiguo, nunca la primera por defecto.
    anc3 = R.localizar(ref2, 12, 22, prod2, usar_contexto=False)
    assert anc3.estado == "ambiguo" and anc3.inicio is None


def test_restringe_la_busqueda_a_la_pagina_declarada():
    prod = "Pedro Ruiz llegó.\n\nPedro Ruiz llegó."
    tramos = [(0, 17, 4), (19, 36, 5)]
    ref = "x Pedro Ruiz llegó."
    anc = R.localizar(ref, 2, 19, prod, tramos, pagina=5)
    assert anc.estado == "anclado" and anc.inicio == 19


def test_rotulos_sueltos_prefieren_el_rotulo_aislado():
    prod = "Molinar\nLaguna de Robledo\n.Robledo\nVillaverde"
    ref = "Robledo\nMolinar"
    anc = R.localizar(ref, 0, 7, prod, usar_contexto=False)
    assert anc.estado == "anclado" and prod[anc.inicio:anc.fin] == "Robledo" and prod[anc.inicio - 2] == "\n"
    # Rótulo corto destrozado por el OCR: por debajo de su umbral no se ancla a otro parecido.
    anc2 = R.localizar("Robla", 0, 5, "Robledo\nMolinar", usar_contexto=False)
    assert anc2.estado != "anclado"


def test_umbral_depende_de_la_longitud():
    assert R.umbral_para(40) < R.umbral_para(15) < R.umbral_para(5)


# --------------------------------------------------------------------------- gold completo
RUIDO_CABECERA = "12 ENCABEZADO DE PÁGINA\n"


def _ocr_de(texto: str) -> str:
    """«OCR» del producto: cabecera ajena, otra separación de frases y pie de página."""
    return RUIDO_CABECERA + texto.replace(". ", ".\n\n") + "\n13"


def gold_ocr() -> tuple[dict, str]:
    """gold_a() convertido en gold OCR: posiciones sobre la transcripción y texto del producto distinto."""
    g = gold_a()
    prod = _ocr_de(TEXTO_A)
    d = g["documentos"][0]
    d["modalidad"] = "pdf_escaneado"
    d["sha256"] = sha(prod)
    d["ocr"] = {"version": "s9k-gold-ocr/1",
                "transcripcion": {"metodo": "sintético", "texto": TEXTO_A,
                                  "paginas": [{"pagina": 1, "inicio": 0, "fin": len(TEXTO_A)}]},
                "bloques": [{"id": "p1", "pagina": 1, "inicio": 0, "fin": len(TEXTO_A), "en_fragmento": True,
                             "clase": "texto"}],
                "aplazado_visual": []}
    return g, prod


def _lote_sobre(prod: str) -> Lote:
    """El lote correcto, pero con posiciones sobre el texto OCR del producto."""
    base = lote_correcto()
    L = Lote(texto=prod)
    L.d = copy.deepcopy(base.d)
    for m in L.d["mentions"]:
        i, f = _n_esima(prod, m["text"], _orden(TEXTO_A, m["text"], m["char_start"]))
        m["char_start"], m["char_end"] = i, f
    for e in L.d["evidences"]:
        i, f = _n_esima(prod, e["quote"], _orden(TEXTO_A, e["quote"], e["char_start"]))
        e["char_start"], e["char_end"], e["source_hash"] = i, f, "sha256:" + sha(prod)
    return L


def _orden(texto: str, cadena: str, inicio: int) -> int:
    n, i = 0, texto.find(cadena)
    while i != inicio:
        n, i = n + 1, texto.find(cadena, i + 1)
    return n


def _n_esima(texto: str, cadena: str, n: int) -> tuple[int, int]:
    i = -1
    for _ in range(n + 1):
        i = texto.index(cadena, i + 1)
    return i, i + len(cadena)


def test_gold_ocr_valida_y_se_reancla_entero():
    g, prod = gold_ocr()
    assert validar_esquema(g) == []
    g2, (inf,) = R.reanclar_gold(g, {sha(prod): (prod, [(0, len(prod), 1)])})
    assert validar_esquema(g2) == []
    assert inf.ambiguos == 0 and inf.no_localizados == 0 and inf.anclados > 0
    d = g2["documentos"][0]
    for e in d["entidades"]:
        for m in e["menciones"]:
            assert prod[m["inicio"]:m["fin"]] == m["texto"]
    for r in d["relaciones"]:
        assert prod[r["evidencia"]["inicio"]:r["evidencia"]["fin"]] == r["evidencia"]["cita"]
    # El fragmento reanclado excluye la cabecera ajena del producto.
    # (el punto final no es alfanumérico y queda fuera del último carácter anclado)
    assert d["fragmento"]["tramos"] == [[len(RUIDO_CABECERA), len(prod) - len(".\n13")]]


def test_comparador_sobre_gold_reanclado_da_el_lote_correcto_perfecto():
    g, prod = gold_ocr()
    g2, _ = R.reanclar_gold(g, {sha(prod): (prod, [(0, len(prod), 1)])})
    L = _lote_sobre(prod)
    inf = comparar([indexar(g2)], [L.lote()], textos={sha(prod): prod}, minimo=1)
    e4 = inf["por_boveda"]["boveda-prueba"]["etapas"]["E4"]
    for cat in ("entidades", "relaciones", "identidades", "atributos", "eventos", "cronologia"):
        assert e4[cat]["fp"] == 0 and e4[cat]["fn"] == 0, (cat, e4[cat])


def test_sin_reanclar_el_mismo_lote_no_coincide():
    """Control: con las posiciones de la transcripción, el lote correcto pierde identidades."""
    g, prod = gold_ocr()
    L = _lote_sobre(prod)
    inf = comparar([indexar(g)], [L.lote()], textos={sha(prod): prod}, minimo=1)
    ident = inf["por_boveda"]["boveda-prueba"]["etapas"]["E4"]["identidades"]
    assert ident["fn"] > 0


def test_fragmento_no_contiguo_cuenta_solo_sus_tramos():
    f = Fragmento("x", 0, 100, True, ((10, 20), (50, 60)))
    assert f.contiene(15) and f.contiene(55)
    assert not f.contiene(30) and not f.contiene(5)


# --------------------------------------------------------------------------- OCR real (Tesseract)
def _pdf_con_texto(lineas: list[str]) -> bytes:
    """PDF mínimo de una página con Helvetica (sin dependencias)."""
    cuerpo = "BT /F1 18 Tf 60 740 Td 24 TL " + " ".join(
        "(" + ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") '" for ln in lineas) + " ET"
    flujo = zlib.compress(cuerpo.encode("latin-1"))
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(flujo) + flujo + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    out, offs = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x)
    return bytes(out)


@pytest.mark.ocr_real   # solo con S9K_PRUEBAS_OCR_REAL=1; si faltan las herramientas, falla (conftest)
def test_reanclaje_sobre_ocr_real_de_tesseract(tmp_path):
    lineas = ["Marta Ruiz fundo la cooperativa Alameda en", "Villaverde en 1990. Luis Ruiz, hermano de",
              "Marta, trabaja en la cooperativa Alameda."]
    ref = "\n".join(lineas)
    (tmp_path / "d.pdf").write_bytes(_pdf_con_texto(lineas))
    subprocess.run(["pdftoppm", "-r", "150", "-gray", "-singlefile", "-png", str(tmp_path / "d.pdf"), str(tmp_path / "p")],
                   check=True, capture_output=True, timeout=60)
    # Un hilo: la prueba no compite por CPU con otras cargas de OCR de la máquina.
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    subprocess.run(["tesseract", str(tmp_path / "p.png"), str(tmp_path / "o"), "-l", "eng", "--psm", "3"],
                   check=True, capture_output=True, timeout=300, env=env)
    prod = (tmp_path / "o.txt").read_text(encoding="utf-8")
    for cita in ("Marta Ruiz fundo la cooperativa Alameda", "Luis Ruiz, hermano de\nMarta", "1990"):
        a = ref.index(cita)
        anc = R.localizar(ref, a, a + len(cita), prod)
        assert anc.estado == "anclado", (cita, prod)
        assert R.normalizar(prod[anc.inicio:anc.fin])[0] == R.normalizar(cita)[0], (cita, prod[anc.inicio:anc.fin])


def test_sin_marca_el_ocr_real_no_se_ejecuta():
    """Sin `ocr_real`, `tesseract` y `pdftoppm` son sustitutos que fallan al instante, también en un hijo."""
    for orden in (["tesseract", "--version"], ["pdftoppm", "-v"]):
        hijo = subprocess.run(orden, capture_output=True, text=True, timeout=10)
        assert hijo.returncode == 97 and "OCR real desactivado" in hijo.stderr
