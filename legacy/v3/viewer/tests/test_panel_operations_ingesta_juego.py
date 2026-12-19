"""«Procesar todo el juego» desde /panel/operations (capacidad `ingesta_de_juego`).

QUÉ DEFIENDE ESTA SUITE
-----------------------
El botón encola la ingesta de CADA documento nuevo de un juego, sin consola, y
por el MISMO camino que la ingesta de una fuente:

1. la pantalla lo ofrece sólo con los juegos de las fuentes que ya lista;
2. un admin con CSRF válido encola UN trabajo `ingest_v3` por documento nuevo,
   con el plan de la cola de juego del worker (`jobs.cola_de_juego`), y
   repetir la orden no duplica nada;
3. sin elegir juego, o con uno que no es de ninguna fuente, no se encola nada
   y la pantalla dice qué hacer;
4. anónimo, rol insuficiente o CSRF inválido: nada en la cola;
5. queda auditado (quién, qué juego, cuántos trabajos).

La cola es una `jobs.db` DE VERDAD: «aparece un trabajo» no significa nada si
`create_job` fuera un doble.
"""
from __future__ import annotations

import json

from test_panel_operations_alta_fuente import (  # noqa: F401
    EJEMPLOS, SLOT, _cliente, _cookie, _csrf_del_formulario, _csrf_valido,
    _entorno_limpio, _grafo_de_mentira, _salud_aislada, anonimo, auth_on, cola,
    operador, panel_on, real_app,
)

from app import jobs_client, sources_catalog

RUTA = "/panel/operations/ingestas/juego"
JUEGO = "ws-cofradia"


def _trabajos(cola) -> list:
    return jobs_client._load_job_store().list_jobs(db_path=str(cola))


def _fuentes_del_juego() -> list:
    return [f for f in sources_catalog.listar_fuentes()
            if str(f.ambito.workspace or "") == JUEGO]


def _pantalla(operador):
    r = operador.get(SLOT.prefix)
    assert r.status_code == 200
    return r.text


def test_la_pantalla_ofrece_el_boton_con_los_juegos_de_las_fuentes(
        real_app, panel_on, cola, operador, monkeypatch):
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(EJEMPLOS))
    html = _pantalla(operador)
    assert 'data-role="form-ingesta-juego"' in html
    assert 'data-role="procesar-todo-el-juego"' in html
    assert "Procesar todo el juego" in html
    assert f'<option value="{JUEGO}">' in html


def test_procesar_todo_el_juego_encola_cada_documento_nuevo_una_sola_vez(
        real_app, panel_on, cola, operador, monkeypatch):
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(EJEMPLOS))
    esperadas = _fuentes_del_juego()
    assert esperadas, "el arnés no tiene ninguna fuente del juego"
    from app import auditoria_operaciones

    auditados: list = []
    monkeypatch.setattr(auditoria_operaciones, "registrar",
                        lambda evento, resultado, **kw: auditados.append(
                            (evento, resultado, kw)) or True)

    token = _csrf_del_formulario(_pantalla(operador))
    envio = operador.post(RUTA, data={"juego": JUEGO, "csrf_token": token})
    assert envio.status_code == 303, envio.text[:300]
    assert envio.headers["location"].endswith("aviso=GAME_INGEST_REQUESTED")

    trabajos = _trabajos(cola)
    assert len(trabajos) == len(esperadas)
    assert {t["job_type"] for t in trabajos} == {"ingest_v3"}
    payloads = [json.loads(t["payload_json"]) for t in trabajos]
    assert sorted(p["source_path"] for p in payloads) == sorted(
        str(f.ruta) for f in esperadas)
    for p in payloads:
        assert p["workspace"] == JUEGO
        assert p["requested_by"] == "alta_operador"
        assert p["scope_rule"] == sources_catalog.AMBITO_PLANO.regla
        # El catálogo plano no clasifica carpetas: viaja como NO declarada,
        # igual que en la ingesta de una fuente (P4).
        assert p["visibility"] is None
        assert "known_from_session" not in p

    acuse = operador.get(envio.headers["location"])
    assert 'data-aviso-code="GAME_INGEST_REQUESTED"' in acuse.text
    assert "documentos nuevos del juego" in acuse.text

    # AUDITADO: quién, qué juego y cuántos trabajos.
    (evento, resultado, datos), = auditados
    assert evento == "GAME_INGEST_REQUESTED" and resultado == "success"
    assert datos["capacidad"] == "ingesta_de_juego"
    assert datos["metadata"]["juego"] == JUEGO
    assert datos["metadata"]["encolados"] == len(esperadas)

    # REPETIR NO DUPLICA: lo encolado cuenta como ya ingerido.
    token = _csrf_del_formulario(_pantalla(operador))
    otra = operador.post(RUTA, data={"juego": JUEGO, "csrf_token": token})
    assert otra.headers["location"].endswith("aviso=GAME_INGEST_NOTHING_NEW")
    assert len(_trabajos(cola)) == len(esperadas)
    pantalla = operador.get(otra.headers["location"])
    assert 'data-aviso-code="GAME_INGEST_NOTHING_NEW"' in pantalla.text


def test_sin_elegir_juego_no_se_encola_nada(real_app, panel_on, cola, operador,
                                            monkeypatch):
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(EJEMPLOS))
    token = _csrf_del_formulario(_pantalla(operador))
    envio = operador.post(RUTA, data={"juego": "", "csrf_token": token})
    assert envio.headers["location"].endswith("aviso=GAME_NOT_SELECTED")
    pantalla = operador.get(envio.headers["location"])
    assert 'data-aviso-code="GAME_NOT_SELECTED"' in pantalla.text
    assert _trabajos(cola) == []


def test_un_juego_que_no_es_de_ninguna_fuente_no_encola_nada(
        real_app, panel_on, cola, operador, monkeypatch):
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(EJEMPLOS))
    token = _csrf_del_formulario(_pantalla(operador))
    envio = operador.post(RUTA, data={"juego": "../otro-juego", "csrf_token": token})
    assert envio.headers["location"].endswith("aviso=GAME_UNKNOWN")
    assert _trabajos(cola) == []


def test_sin_csrf_valido_no_se_encola_nada(real_app, panel_on, cola, operador,
                                           monkeypatch):
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(EJEMPLOS))
    r = operador.post(RUTA, data={"juego": JUEGO, "csrf_token": "inventado"})
    assert r.status_code == 403, r.status_code
    assert _trabajos(cola) == []


def test_un_anonimo_no_procesa_ningun_juego(real_app, panel_on, cola, anonimo,
                                            monkeypatch):
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(EJEMPLOS))
    r = anonimo.post(RUTA, data={"juego": JUEGO})
    assert r.status_code in (302, 401, 403), r.status_code
    assert _trabajos(cola) == []


def test_un_rol_insuficiente_no_procesa_ningun_juego(real_app, panel_on, cola,
                                                     auth_on, monkeypatch):
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(EJEMPLOS))
    cliente = _cliente(real_app, _cookie(auth_on, "revisor_juego", "reviewer"))
    # CSRF VÁLIDO a propósito: el rechazo tiene que ser por el ROL.
    r = cliente.post(RUTA, data={"juego": JUEGO, "csrf_token": _csrf_valido(cliente)})
    assert r.status_code in (302, 401, 403), r.status_code
    assert _trabajos(cola) == []


def test_con_el_hueco_apagado_no_existe(real_app, cola, operador, monkeypatch):
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(EJEMPLOS))
    r = operador.post(RUTA, data={"juego": JUEGO, "csrf_token": "x"})
    assert r.status_code == 404, r.status_code
    assert _trabajos(cola) == []
