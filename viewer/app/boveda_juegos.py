# -*- coding: utf-8 -*-
"""QUÉ CARPETAS DE LA BÓVEDA SON JUEGOS, Y CUÁLES DECLARAN EL MISMO — una sola regla.

M-1 (varios juegos) y N-4 (dos carpetas que declaran el mismo juego). Antes de
este módulo la misma pregunta se contestaba en tres sitios con tres criterios:
la autoridad de workspace seguía enlaces simbólicos y contaba cualquier perfil,
el catálogo de fuentes contaba cualquier perfil salvo las carpetas `_`, y la
pantalla de juegos solo contaba los perfiles válidos y no seguía enlaces. Tres
criterios son tres respuestas distintas a «¿este juego está repetido?».

Aquí vive la ÚNICA respuesta, y la usan la autoridad
(`authz.autoridad_workspace`), el catálogo de fuentes (`sources_catalog`), la
pantalla de juegos (`glosario_juego`) y el worker de ingesta, que la carga POR
RUTA antes de ingerir (`jobs/handlers/ingest_v3.py`).

LA REGLA
--------
* Carpeta de juego: carpeta de primer nivel de la raíz de bóvedas que NO
  empieza por `_` (la plantilla, `docs/89` §2: no se ingiere) ni por `.`
  (oculta), y que NO es un enlace simbólico: lo que hay detrás de un enlace no
  es una carpeta de la bóveda, y la aplicación nunca escribe a través de uno.
* Declaración: el `perfil-operador.json` de esa carpeta, si es un fichero
  normal (un enlace simbólico no declara nada), se puede leer como JSON y trae
  un `workspace` de texto no vacío. Sirve cualquier perfil que DECLARE un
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


def carpetas_de_juego(raiz: Path) -> list:
    """Las carpetas de juego de `raiz`, ordenadas. Una raíz ilegible no tiene ninguna."""
    try:
        entradas = sorted(raiz.iterdir())
    except OSError:
        return []
    return [p for p in entradas if es_carpeta_de_juego(p)]


def workspace_declarado(perfil: Path) -> str:
    """El `workspace` que declara `perfil`. Levanta `ValueError`/`OSError` si no declara.

    Un enlace simbólico no declara nada (`ValueError`), igual que un fichero
    que no es JSON o que no trae `workspace`.
    """
    if perfil.is_symlink():
        raise ValueError("el perfil es un enlace simbolico")
    datos = json.loads(perfil.read_text(encoding="utf-8"))
    if not isinstance(datos, dict):
        raise ValueError("el perfil no es un objeto JSON")
    ws = datos.get("workspace")
    if not isinstance(ws, str) or not ws.strip():
        raise ValueError("el perfil no declara `workspace`")
    return ws.strip()


def declaraciones(raiz: Path) -> list:
    """`[(carpeta, workspace)]` de cada carpeta de juego cuyo perfil declara uno."""
    salida = []
    for carpeta in carpetas_de_juego(raiz):
        try:
            ws = workspace_declarado(carpeta / NOMBRE_PERFIL)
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
