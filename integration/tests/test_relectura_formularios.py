"""Formularios escaneados y relectura a mayor resolución, con un motor OCR doble (sin Tesseract) sobre PDF
pequeños generados (una imagen XObject de 8×8 píxeles a página completa: página escaneada)."""
from __future__ import annotations

from s9k_integracion.documentos import leer_pdf
from s9k_integracion.estructura import casillas_y_campos, normalizar_casillas
from s9k_integracion.ocr import ConfigOcr, LineaOcr, PaginaOcr, TopesRelectura
from s9k_integracion.paginas_pdf import Caja

from test_ocr import _pdf

ESCANEADA = {"imagen": (0, 0, 612, 792), "pixeles": (8, 8, bytes(range(0, 256, 4)))}
ARRIBA, ABAJO = Caja(0.1, 0.1, 0.8, 0.05), Caja(0.1, 0.5, 0.8, 0.05)


def _l(texto, conf, caja=ARRIBA, region=0):
    return LineaOcr(texto, conf, caja, len(texto.split()), (region, 1, 1))


class MotorRelectura:
    """Doble: a la resolución normal lee `normal`; con `dpi` pedido (relectura) lee `relectura`. Registra las
    llamadas (página, regiones, dpi)."""

    version = "doble-relectura"

    def __init__(self, normal, relectura, dpi_normal=300, dir_reanudacion=None):
        self.config = ConfigOcr(procesos=1, dir_reanudacion=dir_reanudacion)
        self.normal, self.relectura, self.dpi_normal = normal, relectura, dpi_normal
        self.llamadas = []
        self.descripcion = {"motor": "doble", "version": self.version, "idiomas": ["spa"]}

    def leer_pagina_pdf(self, pdf, pagina, regiones, ancho_pt, alto_pt, *, confianza_minima=0.0, dpi=None,
                        plazo_s=None):
        self.llamadas.append((pagina, tuple(regiones), dpi))
        if dpi is None:
            return PaginaOcr(pagina, list(self.normal), None, 0.01, 2550, 3300, self.dpi_normal)
        return PaginaOcr(pagina, list(self.relectura), None, 0.02, 3400, 4400, dpi)

    def cajas_nativas(self, pdf, pagina):
        return []


def test_relee_a_mas_resolucion_y_se_queda_con_la_mejor_lectura_sin_mezclar():
    motor = MotorRelectura([_l("Rodnigo de Vivar parti0", 0.70), _l("hacia el destierr0", 0.72, ABAJO)],
                           [_l("Rodrigo de Vivar partió", 0.93), _l("hacia el destierro", 0.91, ABAJO)])
    doc = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=motor)
    fila = doc.informe_paginas[1]
    assert [ll[2] for ll in motor.llamadas] == [None, 400]
    assert fila["relectura"]["dpi_relectura"] == 400 and fila["relectura"]["zonas"][0]["elegida"] == "relectura"
    assert "Rodrigo de Vivar partió" in doc.texto and "destierro" in doc.texto
    assert "Rodnigo" not in doc.texto and "destierr0" not in doc.texto       # nada de la lectura descartada
    assert fila["dpi"] == 400 and fila["calidad_ocr"]["decision"] == "aceptar"
    tramos = [t for t in doc.tramos if t.ocr]
    lineas_ocr = [t for t in tramos if t.region]
    assert lineas_ocr and {t.pagina for t in lineas_ocr} == {1} and all(t.caja is not None for t in lineas_ocr)
    # Una relectura que pierde texto no gana, aunque su confianza sea mayor: se conserva la original entera.
    motor = MotorRelectura([_l("Rodnigo de Vivar parti0", 0.70), _l("hacia el destierr0", 0.72, ABAJO)],
                           [_l("Rodrigo", 0.99)])
    doc = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=motor)
    assert doc.informe_paginas[1]["relectura"]["zonas"][0]["elegida"] == "original"
    assert "Rodnigo de Vivar parti0" in doc.texto and "destierr0" in doc.texto
    assert doc.informe_paginas[1]["dpi"] == 300


def test_la_relectura_no_gana_si_pierde_una_linea_con_letras_y_lo_guardado_antes_no_se_recupera(tmp_path):
    """Más confianza y casi todas las palabras no bastan: si la relectura deja una línea con letras de la original
    sin equivalente (ninguna línea suya cubre su caja), la zona se queda con la original. También con formularios
    apagados (el producto de hoy relee). Una relectura guardada con la elección anterior no se recupera."""
    from s9k_integracion import ocr

    original = [_l("Rodnigo de Vivar parti0", 0.70), _l("hacia el destierr0", 0.72, ABAJO)]
    sin_abajo = [_l("Rodrigo de Vivar partió con los suyos hacia", 0.95)]       # 8 palabras: no pierde por número
    motor = MotorRelectura(original, sin_abajo)
    assert motor.config.formularios is False
    doc = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=motor)
    zona = doc.informe_paginas[1]["relectura"]["zonas"][0]
    assert (zona["elegida"], zona["lineas_sin_equivalente"], zona.get("vetada")) == ("original", 1, True)
    assert "hacia el destierr0" in doc.texto
    # El veto cambió la elección: el texto es otro que antes, y la versión del texto lo dice (otro id).
    assert doc.versiones_texto == ["eleccion-v2"]
    # Con las dos líneas cubiertas, gana; nada cambia de versión.
    motor = MotorRelectura(original, [*sin_abajo, _l("hacia el destierro", 0.95, ABAJO)])
    doc = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=motor)
    zona = doc.informe_paginas[1]["relectura"]["zonas"][0]
    assert (zona["elegida"], zona["lineas_sin_equivalente"], zona.get("vetada")) == ("relectura", 0, None)
    assert doc.versiones_texto == []
    # Veta una línea con una palabra aunque su confianza sea baja; una mancha con una letra suelta no veta (se
    # cuenta).
    poco_fiable = [_l("Rodnigo de Vivar parti0 con los suyos hacia", 0.72), _l("destierr0", 0.20, ABAJO)]
    larga = [_l("Rodrigo de Vivar partió con los suyos hacia", 0.95)]
    zona = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf",
                    ocr=MotorRelectura(poco_fiable, larga)).informe_paginas[1]["relectura"]["zonas"][0]
    assert (zona["elegida"], zona["lineas_sin_equivalente"]) == ("original", 1)
    mancha = [_l("Rodnigo de Vivar parti0 con los suyos hacia", 0.72), _l("l", 0.20, ABAJO)]   # misma media que arriba
    zona = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf",
                    ocr=MotorRelectura(mancha, larga)).informe_paginas[1]["relectura"]["zonas"][0]
    assert (zona["elegida"], zona["lineas_sin_equivalente"], zona["lineas_sin_equivalente_sin_veto"]) == (
        "relectura", 0, 1)
    # Un documento con otra página dudosa (su sufijo de calidad ya estaba): solo el veto que cambió la elección
    # cambia su versión del texto.
    from s9k_integracion.documentos import _versiones_texto
    dudosa = {"calidad_ocr": {"decision": "revision_humana"}}
    vetada = {"relectura": {"zonas": [{"elegida": "original", "vetada": True}]}}
    sin_veto = {"relectura": {"zonas": [{"elegida": "original", "lineas_sin_equivalente": 1}]}}
    assert _versiones_texto({1: vetada, 2: dudosa}, "x") == ["eleccion-v2"]
    assert _versiones_texto({1: sin_veto, 2: dudosa}, "x") == []
    # Lo guardado con la clave anterior (solo los topes) no se recupera: se relee.
    t = ocr.TrabajoPagina(1, (Caja(0, 0, 1, 1),), 612.0, 792.0)
    previa = PaginaOcr(1, original, None, 0.1, None, None, 300)
    for clave, llamadas in ((repr(TopesRelectura()), [400]), (ocr._clave_relectura(TopesRelectura()), [])):
        r = ocr.Reanudacion(tmp_path / str(len(llamadas)), "h" * 64, "spa|150")
        r.guardar_relectura(1, clave, PaginaOcr(1, sin_abajo, None, 0.1, None, None, 400),
                            {"zonas": [{"elegida": "relectura"}]})
        motor = MotorRelectura([], sin_abajo)
        ocr.releer_mayor_resolucion(motor, "x.pdf", [t], {1: previa}, TopesRelectura(), reanudacion=r)
        assert [ll[2] for ll in motor.llamadas] == llamadas         # con la clave de ahora, sí se recupera
    # Una zona vetada guardada se recupera con su marca (la versión del texto depende de ella).
    r = ocr.Reanudacion(tmp_path / "vetada", "h" * 64, "spa|150")
    clave = ocr._clave_relectura(TopesRelectura())
    r.guardar_relectura(1, clave, previa, {"zonas": [{"elegida": "original", "vetada": True}]})
    _, informe = r.cargar_relectura(1, clave)
    assert informe["zonas"][0]["vetada"] is True


def test_relee_solo_la_zona_mala_de_una_pagina_mixta():
    from s9k_integracion import ocr

    t = ocr.TrabajoPagina(1, (ARRIBA, ABAJO), 612.0, 792.0)
    previa = PaginaOcr(1, [_l("lamina buena y legible", 0.95, ARRIBA, 0), _l("lamina mala", 0.70, ABAJO, 1)],
                       None, 0.1, None, None, 300)
    motor = MotorRelectura([], [_l("lámina mala releída", 0.94, ABAJO, 0)])
    paginas, informe = ocr.releer_mayor_resolucion(motor, "x.pdf", [t], {1: previa}, TopesRelectura())
    assert motor.llamadas == [(1, (ABAJO,), 400)]                            # solo la zona mala
    assert [(x.texto, x.parrafo[0], x.lectura) for x in paginas[1].lineas] == [
        ("lamina buena y legible", 0, "ocr@300ppp"), ("lámina mala releída", 1, "relectura@400ppp")]
    assert informe[1]["zonas_releidas"] == [1] and paginas[1].dpi == 300     # página con dos lecturas por zona


def test_topes_de_resolucion_paginas_y_tiempo():
    from s9k_integracion import ocr

    topes = TopesRelectura()
    assert topes.dpi_para(612, 792) == 400                                   # carta: 3400×4400 px
    assert topes.dpi_para(612 * 3, 792 * 3) < 300                            # lado demasiado largo: se recorta
    assert topes.dpi_para(1440, 1440) == 273                                 # 20×20 pulgadas: manda el tope de píxeles
    mala = PaginaOcr(1, [_l("poco legible aqui", 0.70)], None, 0.1, None, None, 300)
    t = ocr.TrabajoPagina(1, (Caja(0, 0, 1, 1),), 612 * 3, 792 * 3)
    motor = MotorRelectura([], [_l("x", 0.99)])
    _, inf = ocr.releer_mayor_resolucion(motor, "x.pdf", [t], {1: mala}, topes)
    assert inf[1]["omitida"] == "tope_de_resolucion" and motor.llamadas == []
    t1 = ocr.TrabajoPagina(1, (Caja(0, 0, 1, 1),), 612.0, 792.0)
    t2 = ocr.TrabajoPagina(2, (Caja(0, 0, 1, 1),), 612.0, 792.0)
    previas = {1: mala, 2: PaginaOcr(2, [_l("poco legible", 0.70)], None, 0.1, None, None, 300)}
    _, inf = ocr.releer_mayor_resolucion(motor, "x.pdf", [t1, t2], previas, TopesRelectura(paginas_max=1))
    assert "omitida" not in inf[1] and inf[2]["omitida"] == "tope_de_paginas"
    motor.llamadas.clear()
    _, inf = ocr.releer_mayor_resolucion(motor, "x.pdf", [t1], previas, TopesRelectura(plazo_total_s=0))
    assert inf[1]["omitida"] == "tope_de_tiempo_total" and motor.llamadas == []


def test_casillas_y_campos_de_un_formulario_escaneado():
    assert normalizar_casillas("☒ Casado ☐ Soltero [x] Hijos [ ] Otro") == (
        "[X] Casado [ ] Soltero [X] Hijos [ ] Otro", [True, False, True, False])
    motor = MotorRelectura([_l("Nombre: Rodrigo Díaz", 0.95), _l("Fecha: ________", 0.92, ABAJO),
                            _l("☒ Casado ☐ Soltero", 0.90, Caja(0.1, 0.7, 0.8, 0.05)),
                            _l("A las 10:30 partió", 0.95, Caja(0.1, 0.8, 0.8, 0.05))], [])
    doc = leer_pdf(_pdf([ESCANEADA]), nombre="f.pdf", ocr=motor)
    assert "[X] Casado [ ] Soltero" in doc.texto and "☒" not in doc.texto
    campos = doc.informe_paginas[1]["campos_ocr"]
    resumen = [(c["tipo"], c["etiqueta"], c.get("valor"), c.get("marcada")) for c in campos]
    assert resumen == [("campo", "Nombre", "Rodrigo Díaz", None), ("campo", "Fecha", None, None),
                       ("casilla", "Casado", None, True), ("casilla", "Soltero", None, False)]
    assert all(c["pagina"] == 1 and c["caja"] and c["confianza"] and c["procedencia"] for c in campos)
    lineas, campos = casillas_y_campos([LineaOcr("☑ Acepto", 0.9, ARRIBA, 2, (0, 1, 1), "relectura@400ppp")], 3)
    assert lineas[0].texto == "[X] Acepto" and campos[0]["procedencia"] == "relectura@400ppp"
    assert campos[0]["pagina"] == 3


def test_la_reanudacion_no_repite_la_relectura(tmp_path):
    def motor():
        return MotorRelectura([_l("Rodnigo de Vivar parti0", 0.70)], [_l("Rodrigo de Vivar partió", 0.93)],
                              dir_reanudacion=tmp_path / "rean")
    pdf = _pdf([ESCANEADA])
    m1 = motor()
    primera = leer_pdf(pdf, nombre="e.pdf", ocr=m1)
    assert [ll[2] for ll in m1.llamadas] == [None, 400]
    m2 = motor()
    segunda = leer_pdf(pdf, nombre="e.pdf", ocr=m2)
    assert m2.llamadas == []                                               # ni la lectura ni la relectura
    assert segunda.texto == primera.texto and "Rodrigo de Vivar partió" in segunda.texto
    rel = segunda.informe_paginas[1]["relectura"]
    assert rel["reanudada"] is True and rel["zonas"][0]["elegida"] == "relectura" and rel["dpi_relectura"] == 400


def test_la_lectura_elegida_trae_sus_contadores_y_lo_que_depende_del_reloj_lleva_huella(tmp_path):
    """Si gana la relectura, los contadores de formularios (y sus avisos y versión) son los de la relectura. Un
    texto que dependió del reloj (relectura cortada por el tope total, casillas cortadas por plazo) lleva la huella
    del texto en la versión y no se guarda como definitivo; sin formularios y con la relectura terminada, ni
    versión nueva ni huella (los ids de siempre)."""
    from s9k_integracion import ocr

    class ConFormularios(MotorRelectura):
        def leer_pagina_pdf(self, *a, dpi=None, **k):
            p = super().leer_pagina_pdf(*a, dpi=dpi, **k)
            ocr.contadores_de_zonas(p, [{"casillas": 1, "casillas_dudosas": 2, "uniones_etiqueta_valor": 0,
                                         "casillas_descartadas": {"peine": 2}} if dpi else {}])
            # Recuadros: la original leyó una tira de 3; la relectura, una de 2 y otra sin tiempo.
            tira = {"caja": [0.1, 0.1, 0.2, 0.05], "con_tinta": 3, "entra": "280", "motivo": None}
            p.recuadros_tiras = ([{**tira, "con_tinta": 2, "entra": "28"},
                                  {**tira, "caja": [0.1, 0.3, 0.2, 0.05], "entra": None, "motivo": "error"}]
                                 if dpi else [tira])
            p.recuadros_leidos = 2 if dpi else 3
            return p
    malas = [_l("Rodnigo de Vivar parti0", 0.70)]
    motor = ConFormularios(malas, [_l("[X] Rodrigo de Vivar partió", 0.93)])
    doc = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=motor)
    fila = doc.informe_paginas[1]
    assert fila["relectura"]["zonas"][0]["elegida"] == "relectura"
    assert (fila["casillas"], fila["casillas_dudosas"], fila["casillas_descartadas"]) == (1, 2, {"peine": 2})
    assert doc.versiones_texto[0] == "formularios-v1" and doc.versiones_texto[-1].startswith("huella-")
    assert any(a["code"] == "casillas_dudosas" and "pegados" in a["message_es"] for a in doc.avisos_paginas)
    # Y los recuadros leídos y las tiras, los de la relectura (con su tira fallida, que da versión propia).
    assert (fila["recuadros_leidos"], fila["recuadros_tiras_fallidas"]) == (2, 1)
    assert "recuadros-v1" in doc.versiones_texto
    # Sin formularios: relectura terminada, ids de siempre; cortada por el tope total, huella del texto.
    motor = MotorRelectura(malas, [_l("Rodrigo de Vivar partió", 0.93)])
    assert leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=motor).versiones_texto == []
    cortada = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=motor, relectura=TopesRelectura(plazo_total_s=0))
    assert cortada.informe_paginas[1]["relectura"]["omitida"] == "tope_de_tiempo_total"
    assert [v[:7] for v in cortada.versiones_texto] == ["huella-"]
    # Casillas cortadas por el reloj: no se guarda para reanudar.
    r = ocr.Reanudacion(tmp_path, "h" * 64, "spa|150")
    p = PaginaOcr(3, [_l("texto", 0.9)], None, 0.1, None, None, 300)
    ocr.contadores_de_zonas(p, [{}, {"casillas_no_buscadas": "plazo_agotado"}])
    r.guardar(p)
    assert r.cargar(3) is None and ocr.lectura_provisional(p)
    ocr.contadores_de_zonas(p, [{}, {"casillas_no_buscadas": "demasiado_trabajo"}])
    r.guardar(p)
    assert r.cargar(3) is not None
    # Lectura de recuadros cortada por su tiempo común: provisional, no se reanuda, versión propia y huella.
    from s9k_integracion.documentos import _versiones_texto
    p4 = PaginaOcr(4, [_l("texto", 0.9)], None, 0.1, None, None, 300)
    p4.recuadros_sin_tiempo = True
    r.guardar(p4)
    assert r.cargar(4) is None and ocr.lectura_provisional(p4)
    v = _versiones_texto({1: {"recuadros_sin_tiempo": True, "recuadros_tiras_fallidas": 1}}, "x")
    assert v[0] == "recuadros-v1" and v[1].startswith("huella-")


def test_al_continuar_las_relecturas_recuperadas_cuentan_para_el_tope_y_el_plazo_completo_se_guarda(tmp_path):
    """Dos pasadas con reanudación y `paginas_max=1` dan el mismo texto (la relectura recuperada cuenta para el
    tope). Una relectura que agotó su plazo completo de página se guarda (se agotaría siempre); la recortada por el
    tope total, no. Una primera lectura cortada por el reloj lleva huella."""
    from s9k_integracion import ocr
    from s9k_integracion.documentos import _versiones_texto

    entera = Caja(0, 0, 1, 1)
    t1, t2 = ocr.TrabajoPagina(1, (entera,), 612.0, 792.0), ocr.TrabajoPagina(2, (entera,), 612.0, 792.0)
    previas = {1: PaginaOcr(1, [_l("poco legible aqui", 0.70)], None, 0.1, None, None, 300),
               2: PaginaOcr(2, [_l("poco legible alli", 0.70)], None, 0.1, None, None, 300)}
    motor = MotorRelectura([], [_l("bien legible ahora", 0.95)])
    textos = []
    for _ in range(2):
        r = ocr.Reanudacion(tmp_path / "a", "h" * 64, "spa|150")
        pags, _ = ocr.releer_mayor_resolucion(motor, "x.pdf", [t1, t2], previas, TopesRelectura(paginas_max=1),
                                              reanudacion=r)
        textos.append([[x.texto for x in pags[n].lineas] for n in (1, 2)])
    assert textos[0] == textos[1] == [["bien legible ahora"], ["poco legible alli"]]

    class Agotada(MotorRelectura):
        def leer_pagina_pdf(self, pdf, pagina, regiones, *a, dpi=None, **k):
            if dpi is None:
                return super().leer_pagina_pdf(pdf, pagina, regiones, *a, dpi=dpi, **k)
            return PaginaOcr(pagina, [], ocr.OCR_TIEMPO_AGOTADO, 1.0, None, None, dpi)
    for topes, guardada in ((TopesRelectura(), True), (TopesRelectura(plazo_total_s=100), False)):
        r = ocr.Reanudacion(tmp_path / "b", "h" * 64, "spa|150")
        _, inf = ocr.releer_mayor_resolucion(Agotada([], []), "x.pdf", [t1], previas, topes, reloj=lambda: 0.0,
                                             reanudacion=r)
        assert inf[1]["diagnostico_relectura"] == ocr.OCR_TIEMPO_AGOTADO
        assert inf[1]["plazo_recortado"] is not guardada
        assert (r.cargar_relectura(1, ocr._clave_relectura(topes)) is not None) is guardada
    assert [v[:7] for v in _versiones_texto({1: {"diagnostico": "OCR_FUERA_DE_PLAZO"}}, "x")] == ["huella-"]
    assert _versiones_texto({1: {"diagnostico": None}}, "x") == []


def test_releer_sin_mejora_se_senala_y_releer_revision_es_opcional_y_no_da_la_pagina_por_buena():
    """Una página «releer» que se queda en «releer» (la relectura no mejora, se omite o no se hace) queda dudosa y
    con aviso: no se pierde en silencio. Releer también las de revisión humana es opcional (apagado por defecto) y,
    aunque gane, la página sigue marcada para revisión."""
    malas = [_l("Rodnigo de Vivar parti0", 0.70), _l("hacia el destierr0", 0.72, ABAJO)]
    for relectura, por_que in ((TopesRelectura(), "no mejoró"), (None, "sin relectura"),
                               (TopesRelectura(plazo_total_s=0), "tope_de_tiempo_total")):
        motor = MotorRelectura(malas, [_l("Rodrigo", 0.99)])          # pierde palabras: no gana
        doc = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=motor, relectura=relectura)
        (aviso,) = [a for a in doc.avisos_paginas if a["code"] == "pagina_releer_sin_mejora"]
        assert por_que in aviso["message_es"] and doc.paginas_confianza_baja == [1]
        assert all(t.dudoso for t in doc.tramos if t.ocr) and "Rodnigo" in doc.texto
    # Revisión humana: por defecto no se relee; con la opción, se relee, gana y la página sigue marcada.
    pobre = [_l("Rodnigo de Vivar parti0", 0.40), _l("hacia el destierr0", 0.42, ABAJO)]
    buena = [_l("Rodrigo de Vivar partió", 0.95), _l("hacia el destierro", 0.94, ABAJO)]
    motor = MotorRelectura(pobre, buena)
    doc = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=motor)
    assert [ll[2] for ll in motor.llamadas] == [None] and "Rodnigo" in doc.texto
    motor = MotorRelectura(pobre, buena)
    doc = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=motor, relectura=TopesRelectura(releer_revision=True))
    assert [ll[2] for ll in motor.llamadas] == [None, 400] and "Rodrigo de Vivar partió" in doc.texto
    assert doc.informe_paginas[1]["calidad_ocr"]["decision"] == "aceptar"
    assert [a["code"] for a in doc.avisos_paginas] == ["pagina_confianza_baja"] and doc.paginas_confianza_baja == [1]
    assert "None" not in doc.avisos_paginas[0]["message_es"] and "primera lectura" in doc.avisos_paginas[0]["message_es"]


def test_lectura_elegida_bajo_el_umbral_queda_dudosa_a_cualquier_resolucion():
    """A 400 ppp ya no se pide «releer», pero una lectura elegida por debajo de `RELEER_SI_MEDIA_MENOR` tampoco se da
    por buena: 0,62 releída a 0,65 gana, sale «aceptar» y queda dudosa con el motivo cierto (mejoró, no llega)."""
    flojas = [_l("Rodnigo de Vivar parti0", 0.62), _l("hacia el destierr0", 0.62, ABAJO)]
    algo_mejor = [_l("Rodrigo de Vivar parti0", 0.65), _l("hacia el destierro", 0.65, ABAJO)]
    doc = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=MotorRelectura(flojas, algo_mejor))
    fila = doc.informe_paginas[1]
    assert fila["relectura"]["zonas"][0]["elegida"] == "relectura" and fila["calidad_ocr"]["decision"] == "aceptar"
    (aviso,) = [a for a in doc.avisos_paginas if a["code"] == "pagina_releer_sin_mejora"]
    assert "mejoró pero no llega" in aviso["message_es"] and doc.paginas_confianza_baja == [1]
    assert all(t.dudoso for t in doc.tramos if t.ocr)
    # Por encima del umbral, nada.
    buenas = [_l("Rodrigo de Vivar partió", 0.80), _l("hacia el destierro", 0.80, ABAJO)]
    doc = leer_pdf(_pdf([ESCANEADA]), nombre="e.pdf", ocr=MotorRelectura(buenas, buenas))
    assert doc.paginas_confianza_baja == [] and not doc.avisos_paginas
