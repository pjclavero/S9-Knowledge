# -*- coding: utf-8 -*-
"""QUÉ CARPETAS DE LA BÓVEDA SON JUEGOS, Y CUÁLES DECLARAN EL MISMO — una sola regla.

M-1 (varios juegos) y N-4 (dos carpetas que declaran el mismo juego). Antes de
este módulo la misma pregunta se contestaba en tres sitios con tres criterios:
la autoridad de workspace seguía enlaces simbólicos y contaba cualquier perfil,
el catálogo de fuentes contaba cualquier perfil salvo las carpetas `_`, y la
pantalla de juegos solo contaba los perfiles válidos y no seguía enlaces. Tres
criterios son tres respuestas distintas a «¿este juego está repetido?».

Aquí vive la ÚNICA respuesta. Ningún consumidor tiene su propio bucle sobre
la raíz de bóvedas; la tabla de consumidores está en `docs/v3/66` (regla N-4):
la autoridad (`authz.autoridad_workspace`), el catálogo de fuentes
(`sources_catalog`), la pantalla de juegos y el alta (`glosario_juego`), las
etiquetas y el escritor de etiquetas (`presentacion_etiquetas`), el health
(`health/checks.py`) y el worker de ingesta, que la carga POR RUTA antes de
ingerir (`jobs/handlers/ingest_v3.py`).

LA REGLA
--------
* Carpeta de juego: carpeta de primer nivel de la raíz de bóvedas que NO
  empieza por `_` (la plantilla, `docs/89` §2: no se ingiere) ni por `.`
  (oculta), y que NO es un enlace simbólico: lo que hay detrás de un enlace no
  es una carpeta de la bóveda, y la aplicación nunca escribe a través de uno.
* Declaración: el `perfil-operador.json` de esa carpeta, si se puede leer
  como JSON y trae un `workspace` de texto no vacío. Un perfil que es un
  enlace simbólico se lee (escribir a través de él lo rechaza el escritor,
  H-06/H-08). Sirve cualquier perfil que DECLARE un
  juego, sea o no un perfil completo para el motor: para saber si dos carpetas
  dicen ser el mismo juego basta con lo que dicen.
* Repetido (N-4): un `workspace` que declaran dos o más carpetas de juego.
  Ninguna de ellas se usa hasta que quede una sola.

Solo biblioteca estándar y sin imports del paquete: el worker la carga por ruta
desde un proceso que no tiene el visor instalado.
"""
from __future__ import annotations

import json
from pathlib import Path

NOMBRE_PERFIL = "perfil-operador.json"


def es_carpeta_de_juego(ruta: Path) -> bool:
    """¿Es `ruta` una carpeta de juego de la raíz de bóvedas? (ver la regla)."""
    nombre = ruta.name
    if not nombre or nombre.startswith(("_", ".")):
        return False
    if ruta.is_symlink():
        return False
    return ruta.is_dir()


def _entradas(raiz: Path, estricto: bool) -> list:
    try:
        return sorted(raiz.iterdir())
    except OSError:
        if estricto:
            raise
        return []


def carpetas_de_juego(raiz: Path, *, estricto: bool = False) -> list:
    """Las carpetas de juego de `raiz`, ordenadas.

    Una raíz ilegible no tiene ninguna; con `estricto=True` levanta `OSError`
    para quien necesita distinguir «no se puede mirar» de «no hay juegos».
    """
    return [p for p in _entradas(raiz, estricto) if es_carpeta_de_juego(p)]


def carpetas_que_no_son_de_juego(raiz: Path) -> list:
    """Nombres de las carpetas (o enlaces) de primer nivel que NO son de juego.

    Para quien tiene que DECIR que una carpeta no cuenta (el catálogo de
    fuentes la rechaza con su motivo) en vez de saltarla en silencio.
    """
    return [
        p.name for p in _entradas(raiz, False)
        if not es_carpeta_de_juego(p) and (p.is_symlink() or p.is_dir())
    ]


def _leer_json(perfil: Path):
    return json.loads(perfil.read_text(encoding="utf-8"))


def workspace_declarado(perfil: Path, leer_json=None) -> str:
    """El `workspace` que declara `perfil`. Levanta `ValueError`/`OSError` si no declara.

    Un fichero que no es JSON o que no trae `workspace` no declara nada. Un
    perfil que es un enlace simbólico SE LEE, como antes de M-1: leer no
    escribe a través de él, y la política H-06/H-08 exige que quien intente
    escribirlo reciba un rechazo explícito del escritor
    (`vault_writer._asegurar_ruta_segura`), no un «no existe». La CARPETA que
    es un enlace, en cambio, no es un juego (`es_carpeta_de_juego`).
    `leer_json` permite a quien ya memoiza lecturas por petición (las
    etiquetas de presentación) usar la suya; la REGLA es la misma.
    """
    datos = (leer_json or _leer_json)(perfil)
    if not isinstance(datos, dict):
        raise ValueError("el perfil no es un objeto JSON")
    ws = datos.get("workspace")
    if not isinstance(ws, str) or not ws.strip():
        raise ValueError("el perfil no declara `workspace`")
    return ws.strip()


def declaraciones(raiz: Path, leer_json=None) -> list:
    """`[(carpeta, workspace)]` de cada carpeta de juego cuyo perfil declara uno."""
    salida = []
    for carpeta in carpetas_de_juego(raiz):
        try:
            ws = workspace_declarado(carpeta / NOMBRE_PERFIL, leer_json)
        except (OSError, ValueError):
            continue
        salida.append((carpeta.name, ws))
    return salida


def repetidos(raiz: Path) -> dict:
    """N-4. `{workspace: (carpeta, carpeta, ...)}` de los juegos que declaran dos o más carpetas."""
    por_juego: dict = {}
    for carpeta, ws in declaraciones(raiz):
        por_juego.setdefault(ws, []).append(carpeta)
    return {ws: tuple(sorted(c)) for ws, c in por_juego.items() if len(c) > 1}


def carpeta_del_juego(raiz: Path, workspace: str, leer_json=None):
    """La ÚNICA carpeta de juego que declara `workspace`, o `None`.

    `None` si ninguna lo declara y también si lo declaran dos o más (N-4):
    elegir una sería inventar cuál es la buena.
    """
    if not isinstance(workspace, str) or not workspace.strip():
        return None
    ws = workspace.strip()
    carpetas = [c for c, declarado in declaraciones(raiz, leer_json) if declarado == ws]
    return raiz / carpetas[0] if len(carpetas) == 1 else None
