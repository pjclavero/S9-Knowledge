"""Un navegador mínimo que llama a la aplicación ASGI sin red: cookies, formularios y nada más."""
from __future__ import annotations

import asyncio
import html
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlencode, urlsplit

from s9k_web.http import Ajustes, Servicios, crear_aplicacion
from s9k_web.http.nucleo import personajes_de
from s9k_web.paginas import Paginas

ORIGEN = "https://web.prueba"


def montar(w, **cambios):
    """La aplicación sobre el `Puesto` de las demás pruebas."""
    s = dict(cuentas=w.cuentas, lectura=w.lectura, ordenes=w.ordenes, accesos=w.accesos,
             bovedas_de=w.directorio.bovedas_de, bovedas=lambda: w.lector.bovedas()[0],
             personajes_de=personajes_de(w.directorio), paginas=Paginas(w.lector))
    return crear_aplicacion(Servicios(**{**s, **cambios}), Ajustes.de_textos(ORIGEN))


@dataclass(frozen=True)
class Respuesta:
    estado: int
    cabeceras: tuple[tuple[str, str], ...]
    cuerpo: bytes

    @property
    def texto(self) -> str:
        return self.cuerpo.decode("utf-8")

    def cabecera(self, nombre: str) -> str | None:
        return next((v for k, v in self.cabeceras if k == nombre), None)

    def cookies(self) -> list[str]:
        return [v for k, v in self.cabeceras if k == "set-cookie"]


class Navegador:
    def __init__(self, app, direccion: str = "198.51.100.7") -> None:
        self.app, self.direccion, self.cookies = app, direccion, {}

    def pedir(self, metodo: str, ruta: str, cuerpo: bytes = b"", cabeceras: dict[str, str] | None = None) -> Respuesta:
        u = urlsplit(ruta)
        cs = {"host": "web.prueba", **(cabeceras or {})}
        if self.cookies:
            cs["cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1", "method": metodo, "scheme": "https",
                 "path": unquote(u.path), "raw_path": u.path.encode("ascii"), "query_string": u.query.encode("ascii"), "root_path": "",
                 "headers": [(k.encode("latin-1"), v.encode("latin-1")) for k, v in cs.items()], "client": (self.direccion, 40000),
                 "server": ("web.prueba", 443)}
        entrada, salida = [{"type": "http.request", "body": cuerpo, "more_body": False}], []

        async def recibir():
            return entrada.pop(0) if entrada else {"type": "http.disconnect"}

        async def enviar(m):
            salida.append(m)
        asyncio.run(self.app(scope, recibir, enviar))
        inicio = salida[0]
        r = Respuesta(inicio["status"], tuple((k.decode("latin-1").lower(), v.decode("latin-1")) for k, v in inicio["headers"]),
                      b"".join(m.get("body", b"") for m in salida[1:]))
        for g in r.cookies():
            nombre, _, valor = g.split(";")[0].partition("=")
            if "max-age=0" in g.lower():
                self.cookies.pop(nombre, None)
            else:
                self.cookies[nombre] = valor
        return r

    def ver(self, ruta: str) -> Respuesta:
        return self.pedir("GET", ruta)

    def enviar(self, ruta: str, datos: dict[str, str | list[str]], **cabeceras: str) -> Respuesta:
        cs = {"content-type": "application/x-www-form-urlencoded", "origin": ORIGEN, **{k.replace("_", "-"): v for k, v in cabeceras.items()}}
        return self.pedir("POST", ruta, urlencode(datos, doseq=True).encode("ascii"), cs)

    def csrf(self, ruta: str = "/cuenta") -> str:
        """El token que lleva un formulario de esa página."""
        return re.search('name="csrf" value="([0-9a-f]{64})"', self.ver(ruta).texto)[1]

    def entrar(self, nombre: str, clave: str, siguiente: str = "/") -> Respuesta:
        return self.enviar("/entrar", {"csrf": self.csrf("/entrar"), "nombre": nombre, "clave": clave, "siguiente": siguiente})


def a_la_vista(pagina: str) -> str:
    """Lo que se lee, sin etiquetas."""
    return html.unescape(re.sub("<[^>]*>", " ", pagina))


def campos(pagina: str, accion: str, **fijos: str) -> dict[str, str]:
    """Lo que el navegador mandaría, sin tocar nada, con el primer formulario cuya dirección contiene `accion` y lleva esos `fijos`."""
    formularios = (_campos(c) for a, c in re.findall(r'<form method="post" action="([^"]*)"[^>]*>(.*?)</form>', pagina, re.S) if accion in html.unescape(a))
    return next(x for x in formularios if fijos.items() <= x.items())


def _campos(cuerpo: str) -> dict[str, str]:
    res = {}
    for etiqueta in re.findall("<input[^>]*>", cuerpo):
        nombre, valor = (re.search(f' {x}="([^"]*)"', etiqueta) for x in ("name", "value"))
        if nombre and "checkbox" not in etiqueta:
            res[nombre[1]] = html.unescape(valor[1]) if valor else ""
    for nombre, opciones in re.findall(r'<select[^>]* name="([^"]*)"[^>]*>(.*?)</select>', cuerpo, re.S):
        elegida = re.search(r'value="([^"]*)" selected', opciones) or re.search(r'value="([^"]*)"', opciones)
        res[nombre] = elegida[1]
    return res
