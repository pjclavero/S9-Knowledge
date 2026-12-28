"""B02.4, quinta revisión: cifras (por exceso y por defecto) y reserva de verificación medida con el primer fragmento.
Nombres inventados; tablas en castellano, a favor y en contra."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from fabricas import AnalizadorFalso, GeneradorFalso, VerificadorFalso, contexto, fragmento, respuesta_le, resultado
from test_motor import sin_violaciones
from test_revision_tercera import _ejecutor

F = "+ hecho narrador"


def P(t):
    return ("entidad", t, {"tipo": "persona"})


def L(t):
    return ("entidad", t, {"tipo": "lugar"})


def _cifra(cita, val, unidad, adj=()):
    from s9k_engine import claims as cl
    r, _ = cl.valor(SimpleNamespace(attributes={"valor": val, "unidad": unidad, "tipo_valor": "cantidad"}), cita, None,
                    lambda w: "ADJ" if w in adj else "NOUN")
    return r.number, r.unit


# ------------------------------------------------------------------ cifras
#: Quedan como texto (sin número): por exceso (lo de DETRÁS cambia el número, con unidad o sin ella) y dudas reales.
DUDOSAS = [
    # por exceso: multiplicador, otra cifra, fracción, rango o disyunción detrás
    ("Aldo Ferro mandó 12 mil hombres.", "12", None),
    ("Aldo Ferro mandó 12 000 hombres.", "12", None),
    ("Aldo Ferro mandó 12 millones de monedas.", "12", None),
    ("Aldo Ferro mandó 12 o 15 naves.", "12", None),
    ("Aldo Ferro mandó 7 u 8 naves.", "7", None),
    ("Aldo Ferro mandó 12 a 15 naves.", "12", "naves"),
    ("Aldo Ferro mandó 12-15 naves.", "12", None),
    ("Aldo Ferro pagó 12 y medio quintales.", "12", None),
    ("Aldo Ferro pagó 12 1/2 quintales.", "12", None),
    ("Aldo Ferro pagó 12,5 quintales.", "12", None),
    ("Aldo Ferro esperó de 10 a 12 días.", "10", None),
    ("Aldo Ferro esperó entre 10 y 12 días.", "10", None),
    ("Aldo Ferro esperó de las 10 a las 12.", "10", None),
    ("Aldo Ferro mandó 12 docenas de flechas.", "12", None),
    # por lo de DELANTE: un número pegado o unido por o/u/y/a/hasta/-
    ("Aldo Ferro mandó entre 10 y 12 naves.", "12", "naves"),
    ("Aldo Ferro mandó de 10 a 12 naves.", "12", "naves"),
    ("Aldo Ferro mandó 10 o 12 naves.", "12", "naves"),
    ("Aldo Ferro mandó diez o 12 naves.", "12", "naves"),
    ("Aldo Ferro esperó 10 hasta 12 días.", "12", "días"),
    ("Aldo Ferro mandó 1 200 naves.", "200", "naves"),
    ("Aldo Ferro mandó 1.200 naves.", "200", "naves"),
    ("Aldo Ferro mandó dos mil 300 naves.", "300", "naves"),
    # sexta revisión: «ó» con tilde, «al», y el artículo entre la unión y el número, por delante y por detrás
    ("Aldo Ferro mandó 10 ó 12 naves.", "12", "naves"),
    ("Aldo Ferro reinó entre los 10 y los 12 años.", "12", "años"),
    ("Aldo Ferro reinó entre los 10 y los 12 años.", "10", None),
    ("Aldo Ferro reinó de los 10 a los 12 años.", "12", "años"),
    ("Aldo Ferro reinó de los 10 a los 12 años.", "10", None),
    ("Aldo Ferro subió el tributo del 10 al 12 %.", "12", None),
    ("Aldo Ferro subió el tributo del 10 al 12 %.", "10", None),
    # aproximación sin comparador del contrato y hora del día
    ("Aldo Ferro mandó casi 12 naves.", "12", "naves"),
    ("Aldo Ferro mandó como 12 naves.", "12", "naves"),
    ("Aldo Ferro llegó a las 12 horas.", "las 12 horas", "horas"),
    ("Aldo Ferro esperó hasta las 12 horas.", "las 12 horas", "horas"),
    # el valor repetido con unidades distintas
    ("Aldo Ferro mandó 12 naves y 12 jinetes.", "12", "naves"),
    ("Aldo Ferro mandó 12 naves; Bruno Sala, 12 jinetes.", "12", None),
]

#: Cifras buenas y frecuentes que se publican con su número (antes la regla de V4 las dejaba como texto).
CLARAS = [
    ("Aldo Ferro mandó una flota de 12 naves.", "12", "naves", 12.0),
    ("Aldo Ferro acampó a 12 leguas de Torre Alta.", "12", "leguas", 12.0),
    ("En 1204 Aldo Ferro mandó 12 naves.", "12", "naves", 12.0),
    ("En 1204, 12 naves zarparon de Torre Alta.", "12", "naves", 12.0),
    ("Aldo Ferro mandó 300 infantes y 40 jinetes.", "40", "jinetes", 40.0),
    ("Aldo Ferro mandó 300 infantes y 40 jinetes.", "300", "infantes", 300.0),
    ("Aldo Ferro reunió a 40 jinetes.", "40", "jinetes", 40.0),
    ("Aldo Ferro reunió 40 jinetes y Bruno Sala, 12 naves.", "12", "naves", 12.0),
    ("Aldo Ferro mandó 12 naves.", "12", "naves", 12.0),
    ("Aldo Ferro mandó más de 12 naves.", "12", "naves", 12.0),
    ("Aldo Ferro mandó 12 naves o más.", "12", "naves", 12.0),
    ("Aldo Ferro mandó las 12 naves.", "las 12 naves", "naves", 12.0),
    ("Aldo Ferro mandó 12 grandes naves.", "12 grandes naves", "naves", 12.0),
    ("Aldo Ferro tenía 12 hermanos y una hermana.", "12", "hermanos", 12.0),
    ("Aldo Ferro perdió dos de las 12 naves.", "12", "naves", 12.0),
    ("Aldo Ferro y los 12 jinetes llegaron a Torre Alta.", "12", "jinetes", 12.0),
    ("Aldo Ferro reinó durante los 12 años de paz.", "12", "años", 12.0),
    # el valor repetido: todas sus apariciones claras y con la misma unidad
    ("Aldo Ferro mandó 12 naves. Las 12 naves ardieron.", "12", "naves", 12.0),
    ("Aldo Ferro mandó 12 naves y Bruno Sala quemó las 12 naves.", "12", "naves", 12.0),
    # sin unidad
    ("Aldo Ferro contó 12 en total.", "12", None, 12.0),
    ("De los 12, Aldo Ferro eligió a 3.", "3", None, 3.0),
]


@pytest.mark.parametrize("cita,val,unidad", DUDOSAS)
def test_cifras_dudosas_quedan_como_texto(cita, val, unidad):
    assert _cifra(cita, val, unidad, ("grandes",)) == (None, None)


@pytest.mark.parametrize("cita,val,unidad,num", CLARAS)
def test_cifras_claras_se_publican_con_su_numero(cita, val, unidad, num):
    assert _cifra(cita, val, unidad, ("grandes",)) == (num, unidad)


# ------------------------------------------------------------------ reserva medida
def _cuatro():
    pares = [("Aldo Ferro", "Torre Alta"), ("Bruno Sala", "Villa Roca"), ("Carlos Vega", "Puerto Gris"),
             ("Dario Luz", "Isla Rota")]
    chs, ini = [], 0
    for i, (p, l) in enumerate(pares):
        t = f"{p} atacó {l}."
        chs.append(fragmento(t, seq=i, inicio=ini))
        ini += len(t) + 1
    return chs


def _generador(chs, reloj=None, paso=0.0):
    def responder(req):
        if reloj is not None:
            reloj[0] += paso
        c = next(c for c in chs if c.text in req.prompt)
        p, l = c.text[:-1].split(" atacó ")
        return resultado(respuesta_le([P(p), L(l), ("afirmacion", "atacó", {"s": p, "o": l, "f": F})]))
    return GeneradorFalso(responder)


def test_la_reserva_pasa_a_lo_medido_al_verificar_el_primer_fragmento():
    """Reserva configurada de 10 s (solo hasta la primera medida) y verificaciones de 1.000 s: medido el primer
    fragmento, la reserva pasa a 1,5 × 1.000 s y cuenta solo para lo que falta por verificar. Con 3.000 s se extrae
    un fragmento más (cabe con su verificación) y ninguno cuya verificación no cabría; nada se pide dos veces."""
    from s9k_engine.engine import ConfiguracionMotor, MotorIntegrado
    chs, reloj = _cuatro(), [0.0]

    class V(VerificadorFalso):
        def generate(self, req):
            reloj[0] += 1000
            return super().generate(req)
    gen, ver = _generador(chs, reloj, 100), V()
    motor = MotorIntegrado(ConfiguracionMotor(reserva_verificacion_s=10.0), analizador=AnalizadorFalso({}))
    lote = motor.process(chs, contexto(gen, ver, plazo=3000.0), reloj=lambda: reloj[0])
    sin_violaciones(lote, *chs)
    sonda = motor.diagnostico["sonda_verificacion"]
    assert sonda["fragmento"] == chs[0].chunk_id and sonda["segundos"] == 1000 and sonda["reserva_s"] == 1500
    assert len(gen.peticiones) == 2                                   # ninguna extracción sin verificación posible
    assert lote.chunk_ids_processed == [c.chunk_id for c in chs[:2]]
    assert lote.chunk_ids_pending == [c.chunk_id for c in chs[2:]]
    assert all(c.decision.auto_accepted for c in lote.claims) and len(lote.claims) == 2
    assert len({p.prompt for p in ver.peticiones}) == len(ver.peticiones)   # nada se pide dos veces


def test_los_veredictos_de_la_sonda_no_se_vuelven_a_pedir():
    from s9k_engine.engine import MotorIntegrado
    chs = _cuatro()[:2]
    ver = VerificadorFalso()
    motor = MotorIntegrado(analizador=AnalizadorFalso({}))
    lote = motor.process(chs, contexto(_generador(chs), ver))
    sin_violaciones(lote, *chs)
    assert lote.chunk_ids_processed == [c.chunk_id for c in chs] and motor.diagnostico["sonda_verificacion"]
    assert len([p for p in ver.peticiones if chs[0].text in p.prompt]) == 1
    assert len([p for p in ver.peticiones if chs[1].text in p.prompt]) == 1
    assert all(c.decision.auto_accepted for c in lote.claims) and len(lote.claims) == 2


def test_con_verificaciones_de_900_s_queda_algo_medible(tmp_path, monkeypatch):
    """w3 de la cuarta revisión: 12 fragmentos, extracción de 500 s y verificación de 900 s con 5.400 s. Antes, 8
    extraídos y 0 procesados; con la reserva medida, lo extraído se verifica."""
    _, _, r = _ejecutor(tmp_path, monkeypatch, ver=900)
    f = r["documentos"][0]["ER"]
    assert f["procesados"] >= 1 and f["aceptadas"] == f["procesados"] and f["fallidos"] == 0
    assert f["procesados"] + f["pendientes"] == 12 and r["presupuesto"]["usados_s"] <= 5400


def test_una_sonda_sin_peticiones_o_de_la_cache_no_vale_y_se_sondea_el_siguiente():
    """Sexta revisión: una portada (nada que verificar) no da medida; se sondea el siguiente fragmento. Relanzado
    con el mismo motor, todo sale de la caché: ninguna sonda vale y la reserva sigue siendo la fija."""
    from s9k_engine.engine import MotorIntegrado
    portada = fragmento("Crónica de la guerra.", seq=0)
    chs, ini = [portada], len(portada.text) + 1
    for i, t in enumerate(("Aldo Ferro atacó Torre Alta.", "Bruno Sala atacó Villa Roca.")):
        chs.append(fragmento(t, seq=i + 1, inicio=ini))
        ini += len(t) + 1
    normal = _generador(chs[1:])
    gen = GeneradorFalso(lambda req: resultado(respuesta_le([])) if portada.text in req.prompt
                         else normal.generate(req))
    motor = MotorIntegrado(analizador=AnalizadorFalso({}))
    lote = motor.process(chs, contexto(gen, VerificadorFalso()))
    sin_violaciones(lote, *chs)
    sondas = motor.diagnostico["sondas"]
    assert [(x["fragmento"], x["valida"]) for x in sondas] == [(portada.chunk_id, False), (chs[1].chunk_id, True)]
    assert sondas[0]["peticiones"] == 0 and motor.diagnostico["sonda_verificacion"]["fragmento"] == chs[1].chunk_id
    assert len(lote.chunk_ids_processed) == 3
    ver2 = VerificadorFalso()
    motor.process(chs, contexto(gen, ver2))
    assert ver2.peticiones == [] and "sonda_verificacion" not in motor.diagnostico
    assert motor.diagnostico["sondas"] and not any(x["valida"] for x in motor.diagnostico["sondas"])


def test_un_corte_despues_de_la_sonda_no_se_come_la_verificacion_de_los_demas():
    """V1 tras la sonda: verificación medida de 60 s (reserva: el suelo, 150 s), extracción de 100 s y un corte en el
    tercer fragmento con 850 s. El reintento (200 s) solo cabe si deja la reserva de TODO lo extraído sin
    verificar; aquí no cabe: se publica lo recuperado y lo extraído se verifica entero (las demás verificaciones
    tardan 140 s, dentro del margen)."""
    from s9k_contrato.proveedores import FinishReason
    from s9k_engine.engine import ConfiguracionMotor, MotorIntegrado
    chs, reloj, veces = _cuatro(), [0.0], {}

    def responder(req):
        c = next(c for c in chs if c.text in req.prompt)
        veces[c.chunk_id] = veces.get(c.chunk_id, 0) + 1
        p, l = c.text[:-1].split(" atacó ")
        txt = respuesta_le([P(p), L(l), ("afirmacion", "atacó", {"s": p, "o": l, "f": F})])
        if c is chs[2] and veces[c.chunk_id] == 1:
            reloj[0] += 100
            return resultado(txt[:-30], FinishReason.length)
        reloj[0] += 200 if veces[c.chunk_id] > 1 else 100
        return resultado(txt)

    class V(VerificadorFalso):
        def generate(self, req):
            reloj[0] += 60 if chs[0].text in req.prompt else 140
            return super().generate(req)
    gen, ver = GeneradorFalso(responder), V()
    motor = MotorIntegrado(ConfiguracionMotor(), analizador=AnalizadorFalso({}))
    lote = motor.process(chs, contexto(gen, ver, plazo=850.0), reloj=lambda: reloj[0])
    sin_violaciones(lote, *chs)
    assert motor.diagnostico["sonda_verificacion"]["reserva_s"] == 150
    assert len(gen.peticiones) == 3                                   # sin reintento: no cabía
    assert lote.chunk_ids_processed == [c.chunk_id for c in chs[:3]]
    assert lote.chunk_ids_pending == [chs[3].chunk_id]
    assert any(i.code == "respuesta_cortada" and i.chunk_id == chs[2].chunk_id for i in lote.issues)


def test_relanzar_con_todo_grabado_no_hace_ninguna_llamada_con_sonda_y_presupuesto_justo(tmp_path, monkeypatch):
    """Sexta revisión: lo que protege la medición. Ejecutor real (grabaciones), 12 fragmentos con identidad entre
    ellos, sonda y presupuesto que se agota: relanzado sobre la misma salida, ninguna llamada y el mismo resultado."""
    llamadas = []
    _, rc, r = _ejecutor(tmp_path, monkeypatch, salida=tmp_path / "sal", llamadas=llamadas)
    assert llamadas and r["presupuesto"]["agotado"]
    llamadas.clear()
    _, rc2, r2 = _ejecutor(tmp_path, monkeypatch, salida=tmp_path / "sal", llamadas=llamadas)
    assert llamadas == [] and rc2 == rc
    campos = ("outcome", "procesados", "pendientes", "fallidos", "cortados", "aceptadas")
    assert [r2["documentos"][0]["ER"][k] for k in campos] == [r["documentos"][0]["ER"][k] for k in campos]


def test_la_misma_pregunta_es_la_misma_peticion_aunque_cambie_la_numeracion():
    """Sexta revisión: los ids de la petición van por posición en ella, no por la numeración de la consolidación."""
    from s9k_engine.verification import Elemento, _peticiones
    a = [Elemento("e7", "«Bruno Sala» es persona", ["Bruno Sala atacó Villa Roca."]),
         Elemento("c9", "«Bruno Sala» — atacó — «Villa Roca»", ["Bruno Sala atacó Villa Roca."])]
    b = [Elemento("e0", a[0].proposicion_es, a[0].citas), Elemento("c1", a[1].proposicion_es, a[1].citas)]
    assert [p for _, p in _peticiones(a)] == [p for _, p in _peticiones(b)]
