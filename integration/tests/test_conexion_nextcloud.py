"""Conexión a Nextcloud para la web: alta, credencial protegida, prueba y listado de bóvedas, en SOLO LECTURA.
Solo un servidor WebDAV simulado en `localhost` (y ninguna conexión a Internet); ninguna clave real."""
from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import pytest

from s9k_integracion import http_seguro
from s9k_integracion.credenciales import ENV_CLAVE_MAESTRA
from s9k_integracion.errores import ConfiguracionInvalida, DestinoNoPermitido
from s9k_integracion.origenes import AVISO_HTTP, AVISO_PUBLICA, AdministracionOrigenes

CLAVE = "clave-falsa-de-nube-9876"
YO = "admin@prueba"
BASE = "/remote.php/dav/files/lector"


class WebDAVFalso:
    """Responde a PROPFIND con las carpetas programadas; anota cualquier otro método (no debería llegar)."""

    def __init__(self, carpetas, ficheros=()):
        self.carpetas, self.ficheros = list(carpetas), list(ficheros)
        self.peticiones: list[tuple[str, str | None]] = []
        self.con_doctype = False
        padre = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _otro(self):
                padre.peticiones.append((self.command, None))
                self.send_response(405)
                self.end_headers()

            do_GET = do_PUT = do_DELETE = do_MKCOL = do_MOVE = do_COPY = do_POST = do_PROPPATCH = _otro

            def do_PROPFIND(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                padre.peticiones.append(("PROPFIND", self.headers.get("Depth")))
                esperado = "Basic " + base64.b64encode(f"lector:{CLAVE}".encode()).decode()
                if self.headers.get("Authorization") != esperado:
                    self.send_response(401)
                    self.end_headers()
                    return
                yo = self.path
                filas = [f"<d:response><d:href>{yo}</d:href><d:propstat><d:prop><d:resourcetype><d:collection/>"
                         "</d:resourcetype></d:prop></d:propstat></d:response>"]
                filas += [f"<d:response><d:href>{yo}{quote(c)}/</d:href><d:propstat><d:prop><d:resourcetype>"
                          "<d:collection/></d:resourcetype></d:prop></d:propstat></d:response>" for c in padre.carpetas]
                filas += [f"<d:response><d:href>{yo}{quote(f)}</d:href><d:propstat><d:prop><d:resourcetype/>"
                          "</d:prop></d:propstat></d:response>" for f in padre.ficheros]
                cabeza = '<?xml version="1.0"?>' + ('<!DOCTYPE m [<!ENTITY x "y">]>' if padre.con_doctype else "")
                cuerpo = (cabeza + '<d:multistatus xmlns:d="DAV:">' + "".join(filas) + "</d:multistatus>").encode()
                self.send_response(207)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(cuerpo)))
                self.end_headers()
                self.wfile.write(cuerpo)

        self.servidor = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.servidor.server_address[1]}"
        threading.Thread(target=self.servidor.serve_forever, daemon=True).start()

    def cerrar(self):
        self.servidor.shutdown()
        self.servidor.server_close()


@pytest.fixture
def nube():
    s = WebDAVFalso(["Cuaderno Uno", "boveda-b", ".oculta"], ficheros=["suelto.md"])
    yield s
    s.cerrar()


def test_alta_credencial_prueba_y_listado_de_bovedas_en_solo_lectura(nube, tmp_path):
    adm = AdministracionOrigenes(tmp_path / "origenes", env={ENV_CLAVE_MAESTRA: "m" * 40})
    with pytest.raises(ConfiguracionInvalida):                     # la credencial nunca va en la dirección
        adm.alta(YO, nombre="otra", url_webdav=f"http://lector:{CLAVE}@127.0.0.1/dav", usuario="lector")
    v = adm.alta(YO, nombre="nube-casa", url_webdav=nube.url + BASE, usuario="lector", raiz="Bovedas")
    assert v["solo_lectura"] and not v["credencial"]["existe"] and v["avisos"] == [AVISO_HTTP]
    assert adm.probar(YO, "nube-casa")["error"].startswith("sin_credencial")
    adm.guardar_credencial(YO, "nube-casa", "otra-clave-falsa-0000")
    r = adm.probar(YO, "nube-casa")
    assert not r["ok"] and r["error"].startswith("autenticacion_rechazada")
    assert adm.guardar_credencial(YO, "nube-casa", CLAVE)["pista"].endswith("9876")
    assert adm.probar(YO, "nube-casa")["ok"] and adm.ver("nube-casa")["ultima_prueba"]["ok"]

    b = adm.listar_bovedas("nube-casa")
    por_carpeta = {x["carpeta"]: x["vault_id"] for x in b["bovedas"]}
    assert set(por_carpeta) == {"Cuaderno Uno", "boveda-b"} and por_carpeta["boveda-b"] == "boveda-b"
    assert por_carpeta["Cuaderno Uno"].startswith("cuaderno-uno-")            # el mismo id que le dará el lector
    assert {(m, d) for m, d in nube.peticiones} == {("PROPFIND", "1")}         # nada más que listar
    todo = json.dumps([adm.listar(), adm.auditoria()]).encode() + b"".join(
        f.read_bytes() for f in (tmp_path / "origenes").iterdir() if f.is_file())
    assert CLAVE.encode() not in todo
    assert all((f.stat().st_mode & 0o077) == 0 for f in (tmp_path / "origenes").glob("*.json*"))

    nube.con_doctype = True                                                    # declaraciones XML: no se procesan
    assert adm.probar(YO, "nube-casa")["error"].startswith("respuesta_no_valida")
    adm.baja(YO, "nube-casa")
    assert adm.listar() == [] and not adm.credenciales.existe("origen-nube-casa")
    assert [a["accion"] for a in adm.auditoria()][:2] == ["baja", "prueba_de_conexion"]


def test_un_servidor_en_internet_solo_con_https_confirmacion_expresa_y_a_direcciones_publicas(tmp_path, monkeypatch,
                                                                                         red_estricta):
    """El producto no depende de una instalación concreta: un Nextcloud en Internet se admite si es https y quien
    administra lo confirma (escribiendo el nombre de la conexión); se conecta entonces solo a direcciones públicas,
    con el certificado validado y sin redirecciones. http, solo en la red propia; enlace local y metadatos, nunca."""
    adm = AdministracionOrigenes(tmp_path / "origenes", env={ENV_CLAVE_MAESTRA: "m" * 40})
    pub = "https://nube.example.org/remote.php/dav/files/lector"
    with pytest.raises(ConfiguracionInvalida):                     # http hacia Internet: nunca
        adm.alta(YO, nombre="fuera", url_webdav="http://nube.example.org/dav", usuario="lector",
                 confirmar_publica="fuera")
    with pytest.raises(ConfiguracionInvalida):                     # la confirmación es expresa: el nombre
        adm.alta(YO, nombre="fuera", url_webdav=pub, usuario="lector", confirmar_publica="si")
    for interna in ("https://127.0.0.1/dav", "https://169.254.169.254/dav", "https://[fd00:ec2::254]/dav"):
        with pytest.raises(DestinoNoPermitido):                    # «pública» no abre el propio equipo ni metadatos
            adm.alta(YO, nombre="fuera", url_webdav=interna, usuario="lector", confirmar_publica="fuera")
    with pytest.raises(DestinoNoPermitido):                        # sin confirmar: solo la red propia
        adm.alta(YO, nombre="fuera", url_webdav="https://8.8.8.8/dav", usuario="lector")
    assert adm.listar() == []

    v = adm.alta(YO, nombre="fuera", url_webdav=pub, usuario="lector", confirmar_publica="fuera")
    assert v["publica"] and v["avisos"] == [AVISO_PUBLICA] and adm.auditoria()[0]["detalle"]["publica"] is True
    adm.guardar_credencial(YO, "fuera", CLAVE)
    usados = []

    def abridor(cual):
        def abrir(req, timeout=None):
            usados.append((cual, req.full_url, req.get_method(), req.get_header("Depth")))
            raise OSError("sin red en las pruebas")
        return abrir
    monkeypatch.setattr(http_seguro, "abrir_externo", abridor("publica"))
    monkeypatch.setattr(http_seguro, "abrir_local", abridor("red_propia"))
    r = adm.probar(YO, "fuera")
    assert not r["ok"] and r["error"].startswith("origen_no_disponible") and CLAVE not in json.dumps(r)
    assert usados == [("publica", pub + "/", "PROPFIND", "1")]
    assert any(isinstance(h, http_seguro._SinRedirecciones) for h in http_seguro._ABRIDORES[False].handlers)
