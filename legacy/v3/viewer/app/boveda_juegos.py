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
* Declaración (`workspace_de_carpeta`). UN JUEGO ES SU CARPETA (`docs/89`
  §2-§3: `rol/<juego>/` es el workspace; el contrato no exige ningún perfil):
  - con `perfil-operador.json` (cualquier entrada con ese nombre, también un
    enlace o un fichero roto): EL PERFIL MANDA, como siempre. Declara si se
    puede leer como JSON y trae un `workspace` de texto no vacío; si no, la
    carpeta NO declara nada (fail-closed: un perfil roto no se sustituye en
    silencio por el nombre de la carpeta). Un perfil que es un enlace
    simbólico se lee (escribir a través de él lo rechaza el escritor,
    H-06/H-08). Sirve cualquier perfil que DECLARE un juego, sea o no un
    perfil completo para el motor.
  - sin perfil: el workspace es el NOMBRE DE LA CARPETA, tal cual, si es un
    identificador válido (`PATRON_IDENTIFICADOR`: el de
    `_common-v3.schema.json#/$defs/workspace`, acotado a 64 caracteres, que
    es lo que admiten las rutas de revisión del visor). NO se normaliza nada
    (ni mayúsculas, ni espacios, ni acentos): normalizar haría que dos
    carpetas distintas fueran el mismo juego sin que nadie lo decidiera. Un
    nombre que no es identificador válido no declara juego, y quien lo
    enumera lo dice con su motivo.
* Repetido (N-4): un `workspace` que declaran dos o más carpetas de juego,
  por perfil o por nombre (una carpeta `l5r/` sin perfil y otra cuyo perfil
  declara `l5r` repiten). Ninguna de ellas se usa hasta que quede una sola.
* Ingesta sin perfil: el motor recibe `perfil_por_defecto(workspace)`, el
  perfil neutro de la plantilla (los mismos tipos, predicados y prioridades
  que escribe el alta de `/admin/juegos`, sin alias, facciones ni ningún otro
  dato de juego). La visibilidad sigue saliendo de la RUTA.

Solo biblioteca estándar y sin imports del paquete: el worker la carga por ruta
desde un proceso que no tiene el visor instalado.
"""
from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path

NOMBRE_PERFIL = "perfil-operador.json"

#: Identificador de juego que puede salir del NOMBRE de una carpeta sin
#: perfil: el patrón del contrato (`_common-v3.schema.json#/$defs/workspace`)
#: acotado a 64 caracteres (`main._WORKSPACE_ID_RE`). Sin normalización.
PATRON_IDENTIFICADOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

#: Tipos, predicados y prioridades de la PLANTILLA del operador
#: (`examples/ingesta-v3/perfil-operador.json`), copiados aquí porque la
#: release no tiene por qué llevar `examples/` y el worker no tiene el visor
#: instalado. Una prueba comprueba que no divergen de la plantilla.
TIPOS_DE_ENTIDAD: tuple = ("Character", "Location", "Faction", "Object", "Event", "Concept")
PREDICADOS_POR_DEFECTO: tuple = (
    {"predicate": "MEMBER_OF", "domain": ["Character"], "range": ["Faction"], "inverse_of": "HAS_MEMBER", "symmetric": False, "transitive": False, "functional": False},
    {"predicate": "HAS_MEMBER", "domain": ["Faction"], "range": ["Character"], "inverse_of": "MEMBER_OF", "symmetric": False, "transitive": False, "functional": False},
    {"predicate": "LEADS", "domain": ["Character"], "range": ["Faction", "Location"], "inverse_of": "LED_BY", "symmetric": False, "transitive": False, "functional": False},
    {"predicate": "LED_BY", "domain": ["Faction", "Location"], "range": ["Character"], "inverse_of": "LEADS", "symmetric": False, "transitive": False, "functional": False},
    {"predicate": "LIVES_IN", "domain": ["Character"], "range": ["Location"], "inverse_of": None, "symmetric": False, "transitive": False, "functional": False},
    {"predicate": "LOCATED_IN", "domain": ["Character", "Object", "Location", "Event", "Faction"], "range": ["Location"], "inverse_of": None, "symmetric": False, "transitive": True, "functional": False},
    {"predicate": "ALLY_OF", "domain": ["Character", "Faction"], "range": ["Character", "Faction"], "inverse_of": None, "symmetric": True, "transitive": False, "functional": False},
    {"predicate": "ENEMY_OF", "domain": ["Character", "Faction"], "range": ["Character", "Faction"], "inverse_of": None, "symmetric": True, "transitive": False, "functional": False},
    {"predicate": "OWNS", "domain": ["Character", "Faction"], "range": ["Object", "Location"], "inverse_of": "OWNED_BY", "symmetric": False, "transitive": False, "functional": False},
    {"predicate": "OWNED_BY", "domain": ["Object", "Location"], "range": ["Character", "Faction"], "inverse_of": "OWNS", "symmetric": False, "transitive": False, "functional": False},
)
PRIORIDADES_POR_DEFECTO: tuple = (
    {"source_kind": "MARKDOWN", "priority": 80},
    {"source_kind": "TEXT", "priority": 75},
    {"source_kind": "TABLE", "priority": 70},
    {"source_kind": "AUDIO", "priority": 50},
    {"source_kind": "IMAGE", "priority": 30},
)


def perfil_por_defecto(workspace: str) -> dict:
    """`GameProfile` neutro de un juego: identificador y plantilla, nada más.

    Es el que usa la ingesta de una carpeta de juego SIN perfil, y la base del
    que escribe el alta de `/admin/juegos` (que solo le añade el nombre
    humano). Sin alias, títulos, facciones, calendarios, reglas ni ejemplos:
    ningún dato de juego inventado.
    """
    return {
        "contract_id": "game-profile/v3-internal-v1",
        "contract_version": "1.0.0",
        "workspace": workspace,
        "source_asset_id": f"profile:{workspace}",
        "source_hash": {"algorithm": "sha256", "value": "0" * 64},
        "provider_trace": [{
            "step": "profile.load",
            "provider": "local",
            "name": "s9k.knowledge_v3",
            "version": "3.0.0",
            "model": None,
            "produced": ["predicates", "entity_types"],
        }],
        "produced_by_step": "profile.load",
        "profile_id": "generic",
        "profile_version": "1.0.0",
        "core_ontology_version": "core-1.4.0",
        "entity_types": list(TIPOS_DE_ENTIDAD),
        "predicates": copy.deepcopy(list(PREDICADOS_POR_DEFECTO)),
        "aliases": [],
        "titles": [],
        "factions": [],
        "calendars": [],
        "identity_rules": [],
        "ambiguous_terms": [],
        "source_priorities": copy.deepcopy(list(PRIORIDADES_POR_DEFECTO)),
        "evaluation_examples": [],
    }


def es_identificador_de_juego(nombre: str) -> bool:
    """¿Puede `nombre` ser, TAL CUAL, el identificador de un juego?"""
    return isinstance(nombre, str) and PATRON_IDENTIFICADOR.fullmatch(nombre) is not None


def tiene_perfil(carpeta: Path) -> bool:
    """¿Hay ALGO llamado `perfil-operador.json` en la carpeta? (enlace o roto, también)."""
    return os.path.lexists(carpeta / NOMBRE_PERFIL)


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


def workspace_de_carpeta(carpeta: Path, leer_json=None) -> str:
    """El juego que declara una carpeta de juego. Levanta `ValueError`/`OSError` si ninguno.

    Con perfil, lo que diga el perfil (`workspace_declarado`; un perfil roto
    NO cae al nombre de la carpeta). Sin perfil, el nombre de la carpeta si es
    un identificador válido (`docs/89` §2: `rol/<juego>/` es el workspace).
    """
    if tiene_perfil(carpeta):
        return workspace_declarado(carpeta / NOMBRE_PERFIL, leer_json)
    if not es_identificador_de_juego(carpeta.name):
        raise ValueError(
            "la carpeta no tiene perfil y su nombre no es un identificador de "
            "juego válido (letras, cifras, «.», «_» o «-», hasta 64, empezando "
            "por letra o cifra)")
    return carpeta.name


#: La carpeta de las partidas dentro de una carpeta de juego (`docs/89` §2).
CARPETA_PARTIDAS = "partidas"


def es_carpeta_de_partida(ruta: Path) -> bool:
    """¿Es `ruta` (hija de `<juego>/partidas/`) una partida? Misma regla que un juego.

    No empieza por `_` ni por `.` y no es un enlace simbólico: lo que hay
    detrás de un enlace no es una carpeta de la bóveda.
    """
    return es_carpeta_de_juego(ruta)


def partidas_de_juego(carpeta: Path) -> list:
    """Nombres de las partidas de una carpeta de juego, ordenados.

    UNA PARTIDA ES SU CARPETA (`docs/89` §2-§3): `<juego>/partidas/<p>/` es la
    partida `<p>` AUNQUE ESTÉ VACÍA. Hasta ahora una partida solo existía si
    tenía algún fichero clasificable dentro: una partida recién creada, sin
    material todavía, no salía en ningún selector y no se podía conceder.

    `partidas/` ausente, ilegible o que no es carpeta (o es un enlace) = ninguna
    partida; no se distingue aquí «no se puede mirar» porque quien llama ya
    sabe si la carpeta de juego se puede leer.
    """
    raiz = carpeta / CARPETA_PARTIDAS
    if raiz.is_symlink() or not raiz.is_dir():
        return []
    return [p.name for p in _entradas(raiz, False) if es_carpeta_de_partida(p)]


def declaraciones(raiz: Path, leer_json=None) -> list:
    """`[(carpeta, workspace)]` de cada carpeta de juego que declara uno (por perfil o por nombre)."""
    salida = []
    for carpeta in carpetas_de_juego(raiz):
        try:
            ws = workspace_de_carpeta(carpeta, leer_json)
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
