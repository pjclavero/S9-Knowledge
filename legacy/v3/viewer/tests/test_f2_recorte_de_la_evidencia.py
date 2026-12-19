"""F-2 (ronda 3) · el RECORTE de la región se sirve con la MISMA política que el fragmento.

QUÉ DEFIENDE ESTA SUITE
-----------------------
La ingesta deja, junto al paquete de revisión, un PNG pequeño con la región de
cada fragmento con caja (`knowledge_v3.recortes`; su forma y su caja las mide
`data-engine/app/tests/test_f1_ocr_imagenes.py`). Aquí, con la app REAL
(`app.main.app`), autenticación REAL y las fichas que el operador recibe:

* `GET /v3/review/recorte` sirve el recorte SOLO si la propuesta es visible en
  el ámbito de quien pide: otro juego o otra partida dan 404, igual que un
  recorte que no existe; y los controles POSITIVOS dicen que la ruta sirve;
* `GET /panel/resultado/{apply}/hecho/{asercion}/recorte` sirve el recorte
  SOLO de un fragmento que sostiene ESE hecho, visible para quien pide;
* el recorte LLEGA a la pantalla: la cola de revisión, la tarjeta del panel C
  y la ficha de procedencia del resultado pintan la imagen.

El material vive en disco donde lo deja la ingesta (`review_paths.
ruta_del_recorte`, la única derivación), pero sus bytes se fabrican aquí (el
visor no tiene Pillow): una PNG mínima válida con una marca propia.

Cada aserción lleva el prefijo de su causa (`F1 <CAUSA>:`), que exige
`scripts/calibracion/mutaciones_f1_ocr_imagenes.py`.
"""
from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import pytest

from app.services.v3_review import _engine_review_paths
from test_b1_h03_aislamiento_workspace_review import (  # noqa: F401 - fixtures
    FLAG_C,
    PARTIDA_1,
    PARTIDA_2,
    WS_A,
    WS_B,
    _cliente,
    _propuesta,
    ambito_mutable,
    concesiones_distintas,
    entorno,
)
from test_resultado_procedencia import (  # noqa: F401 - fixtures
    APPLY,
    CLAVE_PANTALLA,
    OTRO_WS,
    WS,
    LectorFalso,
    ProveedorEspia,
    entorno_pantalla,
)

#: La caja de OCR tal como la deja el exportador (`review_export`).
CAJA = {"x": 0.1, "y": 0.25, "width": 0.5, "height": 0.125}


def _png(marca: str) -> bytes:
    """Una PNG mínima VÁLIDA (1x1, gris) con `marca` en un trozo de texto."""
    def trozo(tipo: bytes, datos: bytes) -> bytes:
        return (struct.pack(">I", len(datos)) + tipo + datos
                + struct.pack(">I", zlib.crc32(tipo + datos) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + trozo(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
            + trozo(b"tEXt", b"Comment\x00" + marca.encode("ascii"))
            + trozo(b"IDAT", zlib.compress(b"\x00\x80"))
            + trozo(b"IEND", b""))


def _con_region(proposal_id: str, workspace: str, partida_id: str | None = None) -> dict:
    documento = _propuesta(proposal_id, workspace, partida_id=partida_id)
    documento["evidence"] = dict(documento["evidence"], page=1, bbox=dict(CAJA),
                                 media_type="OCR_TEXT", frame={"width": 1900, "height": 270},
                                 fragment_id=f"fragment:{proposal_id}")
    return documento


def _guardar_recorte(base: Path, workspace: str, fragment_id: str, marca: str) -> bytes:
    datos = _png(marca)
    fichero = _engine_review_paths().ruta_del_recorte(base, workspace, fragment_id)
    fichero.parent.mkdir(parents=True, exist_ok=True)
    fichero.write_bytes(datos)
    return datos


@pytest.fixture
def con_recortes(entorno):
    """Propuestas CON REGION en los dos juegos y en dos partidas, cada una con su recorte."""
    base = entorno["service"].proposals_dir
    propuestas = [
        _con_region("rc-a", WS_A),
        _con_region("rc-b", WS_B),
        _con_region("rc-p1", WS_A, partida_id=PARTIDA_1),
        _con_region("rc-p2", WS_A, partida_id=PARTIDA_2),
        # Con region pero SIN recorte en disco: ni imagen ni 200.
        _con_region("rc-sin", WS_A),
    ]
    (base / "recortes-f2.json").write_text(
        json.dumps({"items": propuestas}, ensure_ascii=False), encoding="utf-8")
    bytes_de = {}
    for p in propuestas[:-1]:
        bytes_de[p["proposal_id"]] = _guardar_recorte(
            base, p["workspace"], p["evidence"]["fragment_id"], f"marca-{p['proposal_id']}")
    entorno["recortes"] = bytes_de
    return entorno


def _recorte(cliente, workspace: str, proposal_id: str):
    return cliente.get("/v3/review/recorte",
                       params={"workspace": workspace, "proposal_id": proposal_id})


# ===========================================================================
# 1. Revisión: la ruta del recorte aplica la política de la propuesta
# ===========================================================================
class TestRecorteDeRevision:
    def test_positivo_el_revisor_del_juego_ve_su_recorte(self, con_recortes,
                                                         concesiones_distintas):
        e = con_recortes
        r = _recorte(_cliente(e, "rev_a"), WS_A, "rc-a")
        assert r.status_code == 200, f"F1 RECORTE NO SE SIRVE: HTTP {r.status_code}"
        assert r.content == e["recortes"]["rc-a"], "F1 RECORTE NO SE SIRVE: otros bytes"
        assert r.headers["content-type"] == "image/png", r.headers
        assert "no-store" in r.headers.get("cache-control", ""), (
            f"F1 RECORTE CACHEABLE: {r.headers}")
        assert r.headers.get("x-content-type-options") == "nosniff", r.headers
        # Y el del otro juego, para SU revisor: la ruta no es un 404 universal.
        r_b = _recorte(_cliente(e, "rev_b"), WS_B, "rc-b")
        assert r_b.status_code == 200 and r_b.content == e["recortes"]["rc-b"], (
            f"F1 RECORTE NO SE SIRVE: rev_b no ve el suyo: HTTP {r_b.status_code}")

    def test_otro_juego_da_404(self, con_recortes, concesiones_distintas):
        e = con_recortes
        cliente = _cliente(e, "rev_a")
        for workspace in (WS_B, WS_A):
            r = _recorte(cliente, workspace, "rc-b")
            assert r.status_code == 404, (
                f"F1 RECORTE SIN AUTORIZACION: rev_a ve el recorte de otro juego "
                f"(workspace={workspace}): HTTP {r.status_code}")
            assert e["recortes"]["rc-b"] not in r.content, (
                "F1 RECORTE SIN AUTORIZACION: los bytes del otro juego salen en la respuesta")

    def test_otra_partida_da_404(self, con_recortes, ambito_mutable):
        e, mapa = ambito_mutable
        mapa["rev_a"] = (WS_A, PARTIDA_1)
        cliente = _cliente(e, "rev_a")
        control = _recorte(cliente, WS_A, "rc-p1")
        assert control.status_code == 200, (
            f"F1 RECORTE NO SE SIRVE: la partida activa no ve el suyo: HTTP {control.status_code}")
        r = _recorte(cliente, WS_A, "rc-p2")
        assert r.status_code == 404, (
            f"F1 RECORTE SIN AUTORIZACION: con la partida 1 activa se ve el recorte de la "
            f"partida 2: HTTP {r.status_code}")

    def test_sin_recorte_en_disco_da_404_y_no_se_pinta(self, con_recortes,
                                                       concesiones_distintas):
        e = con_recortes
        cliente = _cliente(e, "rev_a")
        assert _recorte(cliente, WS_A, "rc-sin").status_code == 404, (
            "F1 RECORTE INVENTADO: se sirve un recorte que la ingesta no dejo")
        assert _recorte(cliente, WS_A, "no-existe").status_code == 404

    def test_anonimo_no_recibe_el_recorte(self, con_recortes):
        from fastapi.testclient import TestClient

        anonimo = TestClient(con_recortes["app"], raise_server_exceptions=False,
                             follow_redirects=False)
        r = _recorte(anonimo, WS_A, "rc-a")
        assert r.status_code in (302, 303, 401, 403), (
            f"F1 RECORTE SIN AUTORIZACION: un anonimo recibe HTTP {r.status_code}")
        assert con_recortes["recortes"]["rc-a"] not in r.content


# ===========================================================================
# 2. El recorte LLEGA a las dos fichas de revisión
# ===========================================================================
class TestRecorteEnLaPantallaDeRevision:
    def test_la_cola_pinta_el_recorte_y_no_el_ajeno(self, con_recortes, concesiones_distintas):
        html = _cliente(con_recortes, "rev_a").get(
            "/v3/review", params={"workspace": WS_A}).text
        assert html.find('data-role="recorte-de-la-evidencia"') >= 0, (
            "F1 RECORTE NO LLEGA A LA PANTALLA: la cola no pinta la imagen")
        assert html.find("proposal_id=rc-a") >= 0, (
            "F1 RECORTE NO LLEGA A LA PANTALLA: la imagen no apunta al recorte de rc-a")
        assert html.find("proposal_id=rc-sin") < 0, (
            "F1 RECORTE INVENTADO: se pinta una imagen sin recorte en disco")

    def test_la_tarjeta_del_panel_pinta_el_recorte(self, con_recortes, concesiones_distintas):
        r = _cliente(con_recortes, "rev_a").get(
            "/panel/review/item/rc-a", params={"workspace": WS_A})
        assert r.status_code == 200, (r.status_code, r.text[:300])
        assert r.text.find('data-role="recorte-de-la-evidencia"') >= 0, (
            "F1 RECORTE NO LLEGA A LA PANTALLA: la tarjeta del panel no pinta la imagen")
        assert r.text.find("/v3/review/recorte?workspace=") >= 0, r.text[:2000]


# ===========================================================================
# 3. Resultado: solo el recorte de un soporte de ESE hecho, visible
# ===========================================================================
def _lector_con_region(fragment_id: str = "fragment:r1") -> LectorFalso:
    from app.providers import provenance_reader as lector

    return LectorFalso(
        aserciones=[{"assertion_id": "assertion:1", "subject_entity_id": "entity:a",
                     "object_entity_id": None, "predicate": "MEMBER_OF",
                     "idempotency_key": "k1"}],
        fragmentos=[{c: None for c in lector.CAMPOS_FRAGMENTO} | {
            "fragment_id": fragment_id, "literal_text": "Sela Marrec", "page": 1,
            "media_type": "OCR_TEXT", "bbox_x": 0.1, "bbox_y": 0.25,
            "bbox_width": 0.5, "bbox_height": 0.125,
            "bbox_frame_width": 1900, "bbox_frame_height": 270}],
    )


@pytest.fixture
def cliente_resultado(entorno_pantalla, monkeypatch):
    """Cliente admin autenticado contra la app REAL, con lector y proveedor dados."""
    from fastapi.testclient import TestClient

    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.auth.passwords import hash_password
    from app.auth.sessions import create_session
    from app.authz.dependencies import get_filtered_provider
    from app.main import app
    from app.routers import resultado as ruta_resultado

    with auth_db.get_conn(entorno_pantalla) as conn:
        u = auth_db.create_user(
            conn, username="f2-recorte", display_name="F2",
            password_hash=hash_password(CLAVE_PANTALLA), role="admin")
        auth_db.update_user(conn, u.id, must_change_password=False)
        u = auth_db.get_user_by_id(conn, u.id)
        token, _ = create_session(conn, u)

    def preparar(lector, proveedor):
        monkeypatch.setattr(ruta_resultado, "reader_for", lambda _p: lector)
        app.dependency_overrides[get_filtered_provider] = lambda: proveedor
        cliente = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
        cliente.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, token)
        return cliente

    yield preparar
    app.dependency_overrides.pop(get_filtered_provider, None)


def _recorte_de_resultado(cliente, fragmento: str, workspace: str = WS):
    return cliente.get(f"/panel/resultado/{APPLY}/hecho/assertion:1/recorte",
                       params={"fragmento": fragmento, "workspace": workspace})


class TestRecorteDelResultado:
    def test_positivo_y_llega_a_la_ficha(self, cliente_resultado):
        datos = _guardar_recorte(_engine_review_paths().default_proposals_dir(), WS,
                                 "fragment:r1", "marca-resultado")
        cliente = cliente_resultado(_lector_con_region(), ProveedorEspia(visibles=["entity:a"]))
        r = _recorte_de_resultado(cliente, "fragment:r1")
        assert r.status_code == 200 and r.content == datos, (
            f"F1 RECORTE NO SE SIRVE: HTTP {r.status_code}")
        ficha = cliente.get(f"/panel/resultado/{APPLY}/hecho/assertion:1",
                            params={"workspace": WS})
        assert ficha.status_code == 200, ficha.status_code
        assert ficha.text.find('data-role="recorte-de-la-evidencia"') >= 0, (
            "F1 RECORTE NO LLEGA A LA PANTALLA: la ficha de procedencia no pinta la imagen")
        assert ficha.text.find("fragmento=fragment%3Ar1") >= 0, ficha.text[:2000]

    def test_quien_no_ve_el_hecho_recibe_404(self, cliente_resultado):
        datos = _guardar_recorte(_engine_review_paths().default_proposals_dir(), WS,
                                 "fragment:r1", "marca-resultado")
        # El hecho no es visible (su sujeto no esta en el ambito: otra partida
        # o un permiso que no se tiene): el MISMO 404 que si no existiera.
        cliente = cliente_resultado(_lector_con_region(), ProveedorEspia(visibles=[]))
        r = _recorte_de_resultado(cliente, "fragment:r1")
        assert r.status_code == 404 and datos not in r.content, (
            f"F1 RECORTE SIN AUTORIZACION: sin ver el hecho se sirve su recorte: "
            f"HTTP {r.status_code}")

    def test_otro_juego_da_404(self, cliente_resultado):
        _guardar_recorte(_engine_review_paths().default_proposals_dir(), OTRO_WS,
                         "fragment:r1", "marca-otro-juego")
        cliente = cliente_resultado(_lector_con_region(), ProveedorEspia(visibles=["entity:a"]))
        r = _recorte_de_resultado(cliente, "fragment:r1", workspace=OTRO_WS)
        assert r.status_code == 404, (
            f"F1 RECORTE SIN AUTORIZACION: el recorte de otro juego se sirve: "
            f"HTTP {r.status_code}")

    def test_un_fragmento_que_no_sostiene_el_hecho_da_404(self, cliente_resultado):
        ajeno = _guardar_recorte(_engine_review_paths().default_proposals_dir(), WS,
                                 "fragment:de-otro-hecho", "marca-ajena")
        cliente = cliente_resultado(_lector_con_region(), ProveedorEspia(visibles=["entity:a"]))
        r = _recorte_de_resultado(cliente, "fragment:de-otro-hecho")
        assert r.status_code == 404 and ajeno not in r.content, (
            f"F1 RECORTE SIN AUTORIZACION: se sirve el recorte de un fragmento que no "
            f"sostiene el hecho: HTTP {r.status_code}")
