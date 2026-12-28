"""Conexión a Nextcloud para la web: alta, credencial protegida, prueba y listado de bóvedas, en solo lectura; y la subida de
documentos nuevos, solo donde se admita.
Solo un servidor WebDAV simulado en `localhost` (y ninguna conexión a Internet); ninguna clave real."""
from __future__ import annotations

import base64
import io
import json
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote

import pytest

from s9k_integracion import http_seguro, origenes
from s9k_integracion.credenciales import ENV_CLAVE_MAESTRA
from s9k_integracion.errores import ConfiguracionInvalida, DestinoNoPermitido, SubidaRechazada, SubidaSinConfirmar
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
        self.subidos: dict[str, bytes] = {}
        self.estado_al_subir: int | None = None
        self.contesta_de_otra = False
        padre = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _otro(self):
                padre.peticiones.append((self.command, None))
                self.send_response(405)
                self.end_headers()

            def do_PUT(self):
                cuerpo = self.rfile.read(int(self.headers["Content-Length"]))
                padre.peticiones.append(("PUT", self.headers.get("If-None-Match")))
                ruta = unquote(self.path)
                estado = padre.estado_al_subir or (412 if ruta in padre.subidos else 201)
                if estado == 201:
                    padre.subidos[ruta] = cuerpo
                self.send_response(estado)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_DELETE = do_MKCOL = do_MOVE = do_COPY = do_POST = do_PROPPATCH = _otro

            def do_PROPFIND(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                padre.peticiones.append(("PROPFIND", self.headers.get("Depth")))
                esperado = "Basic " + base64.b64encode(f"lector:{CLAVE}".encode()).decode()
                if self.headers.get("Authorization") != esperado:
                    self.send_response(401)
                    self.end_headers()
                    return
                yo = self.path
                propia = "/otra/" if padre.contesta_de_otra else yo
                filas = [f"<d:response><d:href>{propia}</d:href><d:propstat><d:prop><d:resourcetype><d:collection/>"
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
    assert v["admite_subidas"] is False and not v["credencial"]["existe"] and v["avisos"] == [AVISO_HTTP]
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


def test_subir_solo_anade_ficheros_nuevos_y_solo_donde_se_admite(nube, tmp_path):
    adm = AdministracionOrigenes(tmp_path / "origenes", env={ENV_CLAVE_MAESTRA: "m" * 40})
    adm.alta(YO, nombre="casa", url_webdav=nube.url + BASE, usuario="lector")
    adm.guardar_credencial(YO, "casa", CLAVE)
    carpeta = {x["carpeta"]: x["vault_id"] for x in adm.listar_bovedas("casa")["bovedas"]}["Cuaderno Uno"]

    def sube(nombre="Acta 1.pdf", v=carpeta, texto=b"contenido"):
        return adm.subir(YO, v, nombre, io.BytesIO(texto), len(texto))

    def codigo(*a, **kw):
        with pytest.raises(SubidaRechazada) as e:
            sube(*a, **kw)
        return e.value.codigo

    def enviados():
        return [d for m, d in nube.peticiones if m == "PUT"]
    assert not adm.admite_subidas() and codigo() == "sin_conexion"           # apagada mientras no se diga
    assert adm.admitir_subidas(YO, "casa", True)["admite_subidas"] and adm.admite_subidas()
    for malo in ("", "../fuera.pdf", "a/b.pdf", "a\\b.pdf", ".oculto.pdf", "a\n.pdf", "a.pdf.", "x" * 200 + ".pdf"):
        assert codigo(malo) == "nombre_no_valido", malo
    assert codigo("programa.exe") == "formato_no_admitido" and codigo(texto=b"") == "vacio"
    assert codigo(v="no-esta") == "sin_conexion" and codigo("SUELTO.md") == "ya_existe"      # ya hay un «suelto.md»
    assert enviados() == [] and nube.subidos == {}
    sube()
    assert nube.subidos == {f"{BASE}/Cuaderno Uno/Acta 1.pdf": b"contenido"} and enviados() == ["*"]
    assert codigo(texto=b"otro") == "ya_existe" and list(nube.subidos.values()) == [b"contenido"]
    for estado, cual in ((401, "autenticacion_rechazada"), (403, "sin_permiso"), (404, "subida_rechazada"), (507, "sin_espacio")):
        nube.estado_al_subir = estado
        assert codigo("otra.pdf") == cual
    # Puede que esté: no se da por hecha ni por no hecha. Con 200 y 204 puede que esté encima de otro.
    for estado, cual in ((200, "pudo_sustituir"), (204, "pudo_sustituir"), (202, "subida_sin_confirmar"), (503, "subida_sin_confirmar")):
        nube.estado_al_subir = estado
        with pytest.raises(SubidaSinConfirmar) as e:
            sube("otra.pdf")
        assert e.value.codigo == cual
    assert {m for m, _ in nube.peticiones} == {"PROPFIND", "PUT"}
    anotado = adm.auditoria()
    assert [x["accion"] for x in anotado[:2]] == ["subida_terminada", "subida"] and "Acta" not in json.dumps(anotado)
    assert anotado[0]["detalle"]["resultado"] == "subida_sin_confirmar"

    nube.estado_al_subir, antes = None, len(enviados())
    adm.alta(YO, nombre="otra", url_webdav=nube.url + BASE, usuario="lector")
    adm.guardar_credencial(YO, "otra", CLAVE)
    adm.admitir_subidas(YO, "otra", True)
    assert codigo("otra.pdf") == "varias_conexiones"
    adm.borrar_credencial(YO, "otra")                                        # una que no se puede mirar: tampoco por la que sí
    assert codigo("otra.pdf") == "sin_mirar"
    adm.admitir_subidas(YO, "otra", False)
    nube.contesta_de_otra = True                                             # del listado previo no se fía si no es de esa carpeta
    assert codigo("otra.pdf") == "respuesta_no_valida"
    adm.admitir_subidas(YO, "casa", False)
    assert codigo("otra.pdf") == "sin_conexion" and len(enviados()) == antes


def test_si_no_se_llega_al_servidor_no_se_ha_subido(nube, tmp_path, monkeypatch):
    adm = AdministracionOrigenes(tmp_path / "origenes", env={ENV_CLAVE_MAESTRA: "m" * 40})
    adm.alta(YO, nombre="casa", url_webdav=nube.url + BASE, usuario="lector")
    adm.guardar_credencial(YO, "casa", CLAVE)
    adm.admitir_subidas(YO, "casa", True)
    monkeypatch.setattr(origenes, "MAX_SUBIDA", 3)
    with pytest.raises(SubidaRechazada) as e:
        adm.subir(YO, "boveda-b", "a.txt", io.BytesIO(b"cuatro"), 6)
    assert e.value.codigo == "demasiado_grande"
    de_verdad = http_seguro.abrir_local

    def abrir(req, timeout=None):
        if req.get_method() != "PUT":
            return de_verdad(req, timeout=timeout)
        exc = OSError("corte")
        exc.s9k_sin_conexion = sin_conexion
        raise exc
    monkeypatch.setattr(http_seguro, "abrir_local", abrir)
    for sin_conexion, cual in ((True, SubidaRechazada), (False, SubidaSinConfirmar)):
        with pytest.raises(cual):
            adm.subir(YO, "boveda-b", "a.txt", io.BytesIO(b"tr"), 2)
    assert nube.subidos == {}


def test_el_envio_tiene_un_plazo_en_total(nube, tmp_path, monkeypatch):
    adm = AdministracionOrigenes(tmp_path / "origenes", env={ENV_CLAVE_MAESTRA: "m" * 40})
    adm.alta(YO, nombre="casa", url_webdav=nube.url + BASE, usuario="lector")
    adm.guardar_credencial(YO, "casa", CLAVE)
    adm.admitir_subidas(YO, "casa", True)
    de_verdad, suelta = http_seguro.abrir_local, threading.Event()

    def abrir(req, timeout=None):
        if req.get_method() == "PUT":
            suelta.wait(30)
        return de_verdad(req, timeout=timeout)
    monkeypatch.setattr(http_seguro, "abrir_local", abrir)
    monkeypatch.setattr(origenes, "PLAZO_ENVIO_S", 0.05)
    fichero = io.BytesIO(b"tr")
    try:
        with pytest.raises(SubidaSinConfirmar):
            adm.subir(YO, "boveda-b", "a.txt", fichero, 2)
        assert adm.auditoria()[0]["detalle"]["resultado"] == "subida_sin_confirmar"
    finally:
        fichero.close()
        suelta.set()


def test_los_acentos_pueden_volver_escritos_de_otra_forma(tmp_path):
    adm = AdministracionOrigenes(tmp_path / "origenes", env={ENV_CLAVE_MAESTRA: "m" * 40})
    adm.alta(YO, nombre="casa", url_webdav="http://localhost:9/dav", usuario="lector")
    adm.guardar_credencial(YO, "casa", CLAVE)
    junta, suelta = (unicodedata.normalize(x, "/dav/Bóveda") for x in ("NFC", "NFD"))
    xml = (f'<d:multistatus xmlns:d="DAV:"><d:response><d:href>{quote(suelta)}/</d:href></d:response>'
           f"<d:response><d:href>{quote(suelta)}/acta.pdf</d:href></d:response></d:multistatus>").encode()
    assert adm._cliente("casa")._leido(xml, quote(junta) + "/") == ([("acta.pdf", False)], True)
