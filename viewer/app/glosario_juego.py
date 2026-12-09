# -*- coding: utf-8 -*-
"""JUEGOS Y GLOSARIO DESDE LA WEB — paquete P3 (A12 y A47).

EL PROBLEMA
-----------
El motor V3 sólo reconoce entidades que alguien ya declaró: el glosario de
cada juego. Ese glosario son DOS ficheros de la carpeta del juego en la bóveda,
y hasta este paquete sólo se escribían a mano:

  - ``perfil-operador.json``: el perfil (`GameProfile`): identificador del
    juego, tipos, predicados, alias sin tipo y títulos;
  - ``catalogo-workspace.json``: las entradas con tipo, nombre y alias que
    `ingest_cli.load_catalog` lee y `build_lexicon` convierte en glosario.

Este módulo es la traducción entre lo que el administrador ve («el juego L5R»,
«Doji Hotaru, personaje, alias Hotaru») y esos dos ficheros. NO crea otra
autoridad sobre ellos:

  - la carpeta del juego sale de ENUMERAR la raíz de bóvedas (como hace
    `sources_catalog`), nunca de componer una ruta con lo que llega del
    navegador;
  - el contenido se valida con las MISMAS reglas que el motor (`GameProfile`
    para el perfil; las de `load_catalog` para el catálogo), y el motor sigue
    leyendo exactamente los mismos ficheros con el mismo esquema;
  - la escritura la hace `vault_writer.escribir_documento_de_juego`, la misma
    autoridad que ya escribe el nombre humano del juego (huella, temporal +
    rename, copia de la versión anterior, «escribir nunca es apropiarse»).

NO crea carpetas en la bóveda (eso es la propuesta D03, no aprobada): sólo da
de alta un juego sobre una carpeta que YA existe.

UN SOLO JUEGO DADO DE ALTA, HOY
-------------------------------
`authz.autoridad_workspace` resuelve UN workspace efectivo por despliegue: con
dos perfiles que declaran juegos distintos el producto entero falla cerrado
(`WORKSPACE_AUTHORITY_MULTIPLE_PROFILES`). Dar de alta un segundo juego desde
un botón dejaría sin acceso a todo el producto, así que `dar_de_alta` lo
rechaza con su motivo en vez de provocarlo. El modelo «varios juegos» es
diseño pendiente (`docs/v3/49`), no algo que este paquete pueda decidir.
"""
from __future__ import annotations

import copy
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from app import sources_catalog, vault_mount, vault_writer

#: Tipos canónicos del motor (`_common-v3.schema.json#/$defs/entity_type`), en
#: el orden en que se ofrecen, con su nombre de producto.
TIPOS: tuple[tuple[str, str], ...] = (
    ("Character", "Personaje"),
    ("Location", "Lugar"),
    ("Faction", "Facción"),
    ("Object", "Objeto"),
    ("Event", "Acontecimiento"),
    ("Concept", "Concepto"),
)
NOMBRE_TIPO = dict(TIPOS)

#: Mismo patrón que `_common-v3.schema.json#/$defs/workspace`.
PATRON_IDENTIFICADOR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
#: Topes del esquema del perfil (`aliases[].variants`: 256; `titles`: 128).
LONGITUD_MAXIMA_NOMBRE = 256
LONGITUD_MAXIMA_TITULO = 128

SIN_ALTA = "sin_alta"
DADO_DE_ALTA = "dado_de_alta"
PERFIL_NO_VALIDO = "perfil_no_valido"

#: Tipos de candidato que se pueden incorporar al catálogo como nombre o alias.
#: `ENTITY_TYPE_CANDIDATE` no es un nombre (es un tipo) y
#: `KNOWN_MISRECOGNITION_CANDIDATE` es un error de transcripción, que por
#: contrato NUNCA es un alias (`services.v3_review._glossary_outbox_payload`):
#: esos dos sólo pueden descartarse.
CANDIDATOS_INCORPORABLES = frozenset({
    "ALIAS_CANDIDATE", "CANONICAL_TERM_CANDIDATE", "SPOKEN_FORM_CANDIDATE",
})
NOMBRE_CANDIDATO = {
    "ALIAS_CANDIDATE": "Alias",
    "CANONICAL_TERM_CANDIDATE": "Nombre",
    "SPOKEN_FORM_CANDIDATE": "Forma hablada",
    "ENTITY_TYPE_CANDIDATE": "Tipo",
    "KNOWN_MISRECOGNITION_CANDIDATE": "Error de transcripción",
}
NOMBRE_ESTADO_CANDIDATO = {
    "PROPOSED": "Pendiente",
    "PROMOTED": "Incorporado al glosario",
    "DISCARDED": "Descartado",
}


# ---------------------------------------------------------------------------
# Errores: cada uno con su código HTTP y un mensaje de producto
# ---------------------------------------------------------------------------

class ErrorDeGlosario(Exception):
    estado_http = 400

    def __init__(self, mensaje: str):
        super().__init__(mensaje)
        self.mensaje = mensaje


class DatosNoValidos(ErrorDeGlosario):
    estado_http = 400


class JuegoNoEncontrado(ErrorDeGlosario):
    estado_http = 404


class JuegoYaDadoDeAlta(ErrorDeGlosario):
    estado_http = 409


class UnSoloJuego(ErrorDeGlosario):
    estado_http = 409


class DocumentoNoEditable(ErrorDeGlosario):
    """El fichero existe pero no tiene un formato que el motor acepte. No se
    toca: reescribirlo perdería lo que el operador tenga dentro."""

    estado_http = 422


class BovedaNoDisponible(ErrorDeGlosario):
    estado_http = 503


# ---------------------------------------------------------------------------
# Plantillas: lo que se escribe al dar de alta un juego
# ---------------------------------------------------------------------------

#: Predicados de la plantilla del operador (`examples/ingesta-v3/
#: perfil-operador.json`), copiados aquí porque la release no tiene por qué
#: llevar `examples/`. La prueba de este paquete comprueba que no divergen.
_PREDICADOS_PLANTILLA: tuple[dict[str, Any], ...] = (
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


def perfil_nuevo(workspace: str, nombre: str) -> dict[str, Any]:
    """El perfil de un juego recién dado de alta: la plantilla del operador
    SIN el contenido del ejemplo (sin alias, facciones, títulos, calendarios,
    reglas ni ejemplos de la Cofradía de Ámbar), con su nombre humano."""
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
        "entity_types": [tipo for tipo, _ in TIPOS],
        "predicates": copy.deepcopy(list(_PREDICADOS_PLANTILLA)),
        "aliases": [],
        "titles": [],
        "factions": [],
        "calendars": [],
        "identity_rules": [],
        "ambiguous_terms": [],
        "source_priorities": [
            {"source_kind": "MARKDOWN", "priority": 80},
            {"source_kind": "TEXT", "priority": 75},
            {"source_kind": "TABLE", "priority": 70},
            {"source_kind": "AUDIO", "priority": 50},
            {"source_kind": "IMAGE", "priority": 30},
        ],
        "evaluation_examples": [],
        "metadata": {"label": nombre},
    }


def catalogo_nuevo(workspace: str) -> dict[str, Any]:
    """Catálogo vacío: la forma que `load_catalog` lee (`{"entities": [...]}`)."""
    return {"workspace": workspace, "entities": []}


# ---------------------------------------------------------------------------
# Texto que escribe el administrador
# ---------------------------------------------------------------------------

def clave(texto: str) -> str:
    """Forma de comparación: NFKC + minúsculas + espacios colapsados."""
    return " ".join(unicodedata.normalize("NFKC", str(texto or "")).casefold().split())


def _texto(valor: object, *, campo: str, maximo: int) -> str:
    texto = " ".join(unicodedata.normalize("NFC", str(valor or "")).split())
    if not texto:
        raise DatosNoValidos(f"{campo} no puede estar vacío.")
    if len(texto) > maximo:
        raise DatosNoValidos(f"{campo} no puede superar los {maximo} caracteres.")
    if any(unicodedata.category(c) in vault_writer._CATEGORIAS_DE_CONTROL_PROHIBIDAS for c in texto):
        raise DatosNoValidos(
            f"{campo} no puede contener caracteres de control ni caracteres invisibles."
        )
    return texto


def _lista(valor: object, *, campo: str, maximo: int, excluir: tuple[str, ...] = ()) -> list[str]:
    """Una entrada por línea; sin vacías, sin repetidas y sin las de ``excluir``."""
    if isinstance(valor, (list, tuple)):
        lineas = [str(v) for v in valor]
    else:
        lineas = str(valor or "").splitlines()
    vistos = {clave(e) for e in excluir}
    salida: list[str] = []
    for linea in lineas:
        if not linea.strip():
            continue
        texto = _texto(linea, campo=campo, maximo=maximo)
        if clave(texto) in vistos:
            continue
        vistos.add(clave(texto))
        salida.append(texto)
    return salida


def nombre_del_juego(nombre: object, workspace: str, *, obligatorio: bool) -> str:
    """El nombre humano del juego, con las reglas del nombre de contexto que ya
    aplica `/admin/partidas` (contrato de entrada de `vault_writer` y D1: el
    nombre no puede ser el propio identificador)."""
    texto = " ".join(str(nombre or "").split())
    if not texto:
        if obligatorio:
            raise DatosNoValidos("El nombre del juego es obligatorio.")
        return ""
    motivo = vault_writer._label_entrada_invalida(texto)
    if motivo is not None:
        raise DatosNoValidos(motivo[:1].upper() + motivo[1:] + ".")
    if clave(texto) == clave(workspace):
        raise DatosNoValidos(
            "El nombre del juego no puede ser igual a su identificador: "
            "escribe el nombre con el que lo reconoce la mesa."
        )
    return texto


# ---------------------------------------------------------------------------
# Los juegos de la bóveda — por ENUMERACIÓN
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Juego:
    carpeta: str
    ruta: Path
    estado: str
    workspace: Optional[str]
    nombre: str
    causa: Optional[str]

    @property
    def nombre_visible(self) -> str:
        return self.nombre or self.carpeta


def _raiz_verificada():
    """``(raiz, montaje)`` de la bóveda, o `BovedaNoDisponible` con su motivo."""
    raiz = sources_catalog.raiz_de_bovedas()
    if raiz is None:
        raise BovedaNoDisponible(
            "Esta instalación no tiene declarada una bóveda de juegos "
            "(S9K_VAULT_ROOT), así que no hay carpetas de juego que administrar."
        )
    montaje = vault_mount.inspeccionar(raiz, exigir_montaje=sources_catalog._exigir_montaje())
    if not montaje.utilizable:
        raise BovedaNoDisponible(
            "La bóveda de juegos no se puede leer ahora mismo (%s). No se ha "
            "cambiado nada." % montaje.estado.value
        )
    return raiz, montaje


def _validar_perfil(datos: object, workspace: Optional[str] = None) -> Optional[str]:
    """`None` si el perfil es un `GameProfile` válido (y del juego esperado)."""
    if not isinstance(datos, dict):
        return "el perfil no es un objeto JSON"
    _perfil, error = vault_writer._game_profile_from_dict(copy.deepcopy(datos))
    if error is not None:
        return f"el perfil no cumple el formato que exige el motor ({error})"
    if workspace is not None and datos.get("workspace") != workspace:
        return "el perfil no puede cambiar de identificador de juego"
    return None


def _estado_de_carpeta(raiz: Path, carpeta: str) -> Juego:
    ruta = raiz / carpeta
    perfil = ruta / sources_catalog.NOMBRE_PERFIL
    if not perfil.exists() and not perfil.is_symlink():
        return Juego(carpeta, ruta, SIN_ALTA, None, "", None)
    try:
        datos = json.loads(perfil.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return Juego(carpeta, ruta, PERFIL_NO_VALIDO, None, "",
                     "el perfil del juego no se puede leer como JSON")
    workspace = None
    try:
        workspace = sources_catalog.workspace_de_perfil(datos)
    except ValueError:
        pass
    nombre = vault_writer._label_declarado(datos) if isinstance(datos, dict) else ""
    error = _validar_perfil(datos)
    if error is not None or workspace is None:
        return Juego(carpeta, ruta, PERFIL_NO_VALIDO, workspace, nombre,
                     error or "el perfil no declara a qué juego corresponde")
    return Juego(carpeta, ruta, DADO_DE_ALTA, workspace, nombre, None)


def listar_juegos() -> list[Juego]:
    """Las carpetas de primer nivel de la bóveda, con su estado.

    Se excluyen las que empiezan por ``_`` (la plantilla, `_plantilla/`, que no
    se ingiere) o por ``.`` (ocultas), y los enlaces simbólicos: nunca se
    escribe a través de uno (`vault_writer._asegurar_ruta_segura`).
    """
    raiz, montaje = _raiz_verificada()
    juegos: list[Juego] = []
    for nombre in montaje.entradas or []:
        if nombre.startswith(("_", ".")):
            continue
        ruta = raiz / nombre
        if ruta.is_symlink() or not ruta.is_dir():
            continue
        juegos.append(_estado_de_carpeta(raiz, nombre))
    return sorted(juegos, key=lambda j: j.carpeta)


def juego_por_carpeta(carpeta: str) -> Juego:
    """La carpeta cuyo nombre COINCIDE con uno enumerado. Nunca se compone una
    ruta con lo que llega del navegador antes de esa coincidencia."""
    for juego in listar_juegos():
        if juego.carpeta == carpeta:
            return juego
    raise JuegoNoEncontrado("No hay ninguna carpeta de juego con ese nombre en la bóveda.")


def juego_registrado(carpeta: str) -> Juego:
    juego = juego_por_carpeta(carpeta)
    if juego.estado == SIN_ALTA:
        raise JuegoNoEncontrado(
            f"La carpeta «{juego.carpeta}» todavía no está dada de alta como juego."
        )
    if juego.estado != DADO_DE_ALTA:
        raise DocumentoNoEditable(
            f"El perfil del juego de la carpeta «{juego.carpeta}» no es válido: "
            f"{juego.causa}. Corrígelo en la bóveda; desde aquí no se modifica "
            "para no perder lo que tiene."
        )
    return juego


def juego_de_workspace(workspace: str) -> Juego:
    """El ÚNICO juego dado de alta cuyo perfil declara ``workspace``."""
    encontrados = [j for j in listar_juegos()
                   if j.estado == DADO_DE_ALTA and j.workspace == workspace]
    if not encontrados:
        raise JuegoNoEncontrado(
            "El juego de esta propuesta no está dado de alta en la bóveda: "
            "dalo de alta primero en «Juegos»."
        )
    if len(encontrados) > 1:
        raise ErrorDeGlosario(
            "Hay varias carpetas de la bóveda que declaran el mismo juego; no se "
            "elige ninguna. Deja una sola."
        )
    return encontrados[0]


def identificador_sugerido(carpeta: str, declarado_por_entorno: str, hay_juegos: bool) -> str:
    """Lo que se ofrece en el formulario de alta (el administrador lo confirma).

    Sin ningún juego dado de alta, el identificador que la instalación YA usa
    (`S9K_DEFAULT_WORKSPACE`): así las concesiones de partida existentes siguen
    valiendo y no aparece una divergencia de autoridad. Si no, uno derivado del
    nombre de la carpeta. Es una SUGERENCIA visible, nunca una inferencia
    silenciosa: el perfil es la declaración, y la escribe quien pulsa el botón.
    """
    if declarado_por_entorno and not hay_juegos and PATRON_IDENTIFICADOR.match(declarado_por_entorno):
        return declarado_por_entorno
    base = unicodedata.normalize("NFKD", carpeta).encode("ascii", "ignore").decode("ascii").lower()
    base = re.sub(r"[^a-z0-9._-]+", "-", base).strip("-._")
    return base[:64] or "juego"


# ---------------------------------------------------------------------------
# Lectura de los dos documentos
# ---------------------------------------------------------------------------

@dataclass
class Documento:
    existe: bool
    datos: Any
    huella: "vault_writer.Huella"
    error: Optional[str]

    @property
    def huella_texto(self) -> str:
        return self.huella.a_texto()


def _leer(ruta: Path) -> tuple[Optional[Any], "vault_writer.Huella", Optional[str], bool]:
    contenido, huella = vault_writer.leer_documento_de_juego(ruta)
    if contenido is None:
        return None, huella, None, False
    try:
        return json.loads(contenido.decode("utf-8")), huella, None, True
    except (UnicodeDecodeError, ValueError):
        return None, huella, "no es un JSON válido", True


def leer_perfil(juego: Juego) -> Documento:
    datos, huella, error, existe = _leer(juego.ruta / sources_catalog.NOMBRE_PERFIL)
    if not existe:
        return Documento(False, None, huella, "el juego no tiene perfil")
    if error is None:
        error = _validar_perfil(datos)
    return Documento(True, datos, huella, error)


def validar_catalogo_motor(datos: object) -> Optional[str]:
    """Las reglas con las que `ingest_cli.load_catalog` acepta un catálogo, más
    las que necesita la edición (identificadores únicos). `None` si vale."""
    entidades = datos.get("entities") if isinstance(datos, dict) else datos
    if not isinstance(entidades, list):
        return "el catálogo no tiene una lista «entities» de entradas"
    vistos: set[str] = set()
    for indice, entidad in enumerate(entidades, start=1):
        if not isinstance(entidad, dict):
            return f"la entrada {indice} del catálogo no es un objeto"
        faltan = {"entity_id", "type", "name"} - set(entidad)
        if faltan:
            return f"a la entrada {indice} del catálogo le falta {', '.join(sorted(faltan))}"
        if not isinstance(entidad["name"], str) or not entidad["name"].strip():
            return f"la entrada {indice} del catálogo no tiene nombre"
        alias = entidad.get("aliases")
        if alias is not None and (not isinstance(alias, list)
                                  or not all(isinstance(a, str) for a in alias)):
            return f"los alias de la entrada {indice} del catálogo no son una lista de textos"
        identificador = str(entidad["entity_id"])
        if identificador in vistos:
            return f"hay dos entradas del catálogo con el mismo identificador ({identificador})"
        vistos.add(identificador)
    return None


def leer_catalogo(juego: Juego) -> Documento:
    datos, huella, error, existe = _leer(juego.ruta / sources_catalog.NOMBRE_CATALOGO)
    if not existe:
        return Documento(False, None, huella, None)
    if error is None:
        error = validar_catalogo_motor(datos)
    if error is None and isinstance(datos, dict):
        declarado = datos.get("workspace")
        if declarado is not None and declarado != juego.workspace:
            error = f"el catálogo declara otro juego («{declarado}»)"
    return Documento(True, datos, huella, error)


def exigir_editable(documento: Documento, que: str) -> None:
    if documento.error is not None:
        raise DocumentoNoEditable(
            f"{que} de este juego no se puede editar desde aquí: {documento.error}. "
            "Corrígelo en la bóveda; no se ha tocado para no perder lo que tiene."
        )


def tipos_permitidos(perfil: Documento) -> list[str]:
    declarados = (perfil.datos or {}).get("entity_types") or []
    return [tipo for tipo, _ in TIPOS if tipo in declarados]


# ---------------------------------------------------------------------------
# Cambios sobre el catálogo (sobre una COPIA: el dict leído no se toca)
# ---------------------------------------------------------------------------

def entidades(datos: Any) -> list[dict[str, Any]]:
    if datos is None:
        return []
    return datos["entities"] if isinstance(datos, dict) else datos


def _superficies(entidad: dict[str, Any]) -> list[str]:
    return [str(entidad.get("name") or "")] + [
        a for a in (entidad.get("aliases") or []) if isinstance(a, str)
    ]


def _buscar(lista: list[dict[str, Any]], entity_id: str) -> dict[str, Any]:
    for entidad in lista:
        if str(entidad.get("entity_id")) == entity_id:
            return entidad
    raise JuegoNoEncontrado("Esa entrada ya no está en el glosario; vuelve a cargar la página.")


def _sin_colisiones(lista: list[dict[str, Any]], superficies: list[str], excepto: Optional[str]) -> None:
    ocupadas: dict[str, dict[str, Any]] = {}
    for entidad in lista:
        if excepto is not None and str(entidad.get("entity_id")) == excepto:
            continue
        for superficie in _superficies(entidad):
            ocupadas.setdefault(clave(superficie), entidad)
    for superficie in superficies:
        otra = ocupadas.get(clave(superficie))
        if otra is not None:
            raise DatosNoValidos(
                f"«{superficie}» ya es el nombre o un alias de «{otra.get('name')}» "
                f"({NOMBRE_TIPO.get(otra.get('type'), otra.get('type'))}). Un mismo "
                "nombre no puede señalar dos entradas del glosario."
            )


def _tipo(valor: str, permitidos: list[str]) -> str:
    if valor not in permitidos:
        raise DatosNoValidos(
            "Elige un tipo de la lista: "
            + ", ".join(NOMBRE_TIPO[t] for t in permitidos) + "."
        )
    return valor


def _identificador_nuevo(nombre: str, lista: list[dict[str, Any]]) -> str:
    base = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode("ascii").lower()
    base = re.sub(r"[^a-z0-9]+", "-", base).strip("-")[:120] or "entrada"
    usados = {str(e.get("entity_id")) for e in lista}
    candidato, n = f"entity:{base}", 2
    while candidato in usados:
        candidato, n = f"entity:{base}-{n}", n + 1
    return candidato


def con_entidad_nueva(
    datos: Any, workspace: str, nombre: object, tipo: str, alias: object, permitidos: list[str],
) -> tuple[Any, str]:
    nuevo = copy.deepcopy(datos) if datos is not None else catalogo_nuevo(workspace)
    lista = entidades(nuevo)
    nombre_ok = _texto(nombre, campo="El nombre", maximo=LONGITUD_MAXIMA_NOMBRE)
    tipo_ok = _tipo(tipo, permitidos)
    alias_ok = _lista(alias, campo="Cada alias", maximo=LONGITUD_MAXIMA_NOMBRE, excluir=(nombre_ok,))
    _sin_colisiones(lista, [nombre_ok, *alias_ok], None)
    identificador = _identificador_nuevo(nombre_ok, lista)
    lista.append({"entity_id": identificador, "type": tipo_ok, "name": nombre_ok, "aliases": alias_ok})
    return nuevo, identificador


def con_entidad_editada(
    datos: Any, entity_id: str, nombre: object, tipo: str, alias: object, permitidos: list[str],
) -> Any:
    """Cambia nombre, tipo y alias de UNA entrada; el resto de sus claves (por
    ejemplo `provisional`) y el resto del catálogo se conservan tal cual."""
    nuevo = copy.deepcopy(datos)
    lista = entidades(nuevo)
    entidad = _buscar(lista, entity_id)
    nombre_ok = _texto(nombre, campo="El nombre", maximo=LONGITUD_MAXIMA_NOMBRE)
    tipo_ok = _tipo(tipo, permitidos)
    alias_ok = _lista(alias, campo="Cada alias", maximo=LONGITUD_MAXIMA_NOMBRE, excluir=(nombre_ok,))
    _sin_colisiones(lista, [nombre_ok, *alias_ok], entity_id)
    entidad["name"] = nombre_ok
    entidad["type"] = tipo_ok
    entidad["aliases"] = alias_ok
    return nuevo


def sin_entidad(datos: Any, entity_id: str) -> tuple[Any, dict[str, Any]]:
    nuevo = copy.deepcopy(datos)
    lista = entidades(nuevo)
    entidad = _buscar(lista, entity_id)
    lista.remove(entidad)
    return nuevo, entidad


def con_alias(datos: Any, entity_id: str, alias: object) -> tuple[Any, bool]:
    """Añade ``alias`` a la entrada. ``(datos, False)`` si ya lo tenía: no es un
    error (incorporar dos veces lo mismo no cambia el glosario)."""
    nuevo = copy.deepcopy(datos)
    lista = entidades(nuevo)
    entidad = _buscar(lista, entity_id)
    alias_ok = _texto(alias, campo="El alias", maximo=LONGITUD_MAXIMA_NOMBRE)
    if clave(alias_ok) in {clave(s) for s in _superficies(entidad)}:
        return nuevo, False
    _sin_colisiones(lista, [alias_ok], entity_id)
    actuales = entidad.get("aliases")
    if not isinstance(actuales, list):
        actuales = []
        entidad["aliases"] = actuales
    actuales.append(alias_ok)
    return nuevo, True


def entidad_sugerida(lista: list[dict[str, Any]], candidato: dict[str, Any]) -> Optional[str]:
    """La entrada a la que probablemente se refiere el candidato: la que el
    motor resolvió, o la que ya se llama como su valor canónico."""
    resuelta = candidato.get("resolved_entity_id")
    if resuelta and any(str(e.get("entity_id")) == resuelta for e in lista):
        return str(resuelta)
    buscado = clave(candidato.get("canonical_value") or "")
    if buscado:
        for entidad in lista:
            if buscado in {clave(s) for s in _superficies(entidad)}:
                return str(entidad.get("entity_id"))
    return None


# ---------------------------------------------------------------------------
# Cambios sobre el perfil
# ---------------------------------------------------------------------------

def perfil_editado(datos: dict[str, Any], workspace: str, nombre: object, titulos: object) -> dict[str, Any]:
    """Nombre humano (``metadata.label``; vacío lo borra) y títulos o cargos
    (``titles``, que el motor usa para reconocer «<título> <Nombre>»). Todo lo
    demás del perfil se conserva tal cual."""
    nuevo = copy.deepcopy(datos)
    nombre_ok = nombre_del_juego(nombre, workspace, obligatorio=False)
    metadata = nuevo.get("metadata")
    if nombre_ok:
        if not isinstance(metadata, dict):
            metadata = {}
            nuevo["metadata"] = metadata
        metadata["label"] = nombre_ok
    elif isinstance(metadata, dict):
        metadata.pop("label", None)
    nuevo["titles"] = _lista(titulos, campo="Cada título", maximo=LONGITUD_MAXIMA_TITULO)
    return nuevo


# ---------------------------------------------------------------------------
# Escritura — SIEMPRE por `vault_writer`
# ---------------------------------------------------------------------------

def guardar_perfil(juego: Juego, datos: dict[str, Any], huella: "vault_writer.Huella"):
    workspace = juego.workspace

    def _validar(documento: object) -> Optional[str]:
        motivo = _validar_perfil(documento, workspace)
        return None if motivo is None else motivo[:1].upper() + motivo[1:] + "."

    return vault_writer.escribir_documento_de_juego(
        juego.ruta, sources_catalog.NOMBRE_PERFIL, datos, huella, validar=_validar,
    )


def guardar_catalogo(juego: Juego, datos: Any, huella: "vault_writer.Huella"):
    def _validar(documento: object) -> Optional[str]:
        motivo = validar_catalogo_motor(documento)
        return None if motivo is None else motivo[:1].upper() + motivo[1:] + "."

    return vault_writer.escribir_documento_de_juego(
        juego.ruta, sources_catalog.NOMBRE_CATALOGO, datos, huella, validar=_validar,
    )


def dar_de_alta(carpeta: str, nombre: object, identificador: object, declarados: list[str]) -> tuple[Juego, list]:
    """Crea el perfil (y el catálogo vacío si no hay) en una carpeta que YA existe.

    ``declarados`` son los juegos que la autoridad de workspace ve declarados
    ahora mismo (`autoridad_workspace.declaraciones_de_perfil()`): lo pasa quien
    llama para que esta función no abra una segunda lectura de esa autoridad.
    """
    juego = juego_por_carpeta(carpeta)
    if juego.estado != SIN_ALTA:
        raise JuegoYaDadoDeAlta(
            f"La carpeta «{juego.carpeta}» ya tiene perfil de juego: no se sobrescribe. "
            "Edítalo desde su glosario."
        )
    ident = str(identificador or "").strip()
    if not PATRON_IDENTIFICADOR.match(ident):
        raise DatosNoValidos(
            "El identificador del juego sólo admite letras sin tilde, números, "
            "punto, guion y guion bajo; empieza por letra o número y tiene como "
            "mucho 128 caracteres."
        )
    nombre_ok = nombre_del_juego(nombre, ident, obligatorio=True)
    if ident in declarados:
        raise UnSoloJuego(
            f"Otra carpeta de la bóveda ya declara el juego «{ident}». Dos carpetas "
            "no pueden ser el mismo juego: no se ha creado nada."
        )
    otros = [d for d in declarados if d != ident]
    if otros:
        raise UnSoloJuego(
            "Esta instalación trabaja hoy con un solo juego dado de alta "
            f"(«{otros[0]}»). Dar de alta otro dejaría sin acceso a todo el "
            "producto, porque los permisos de lectura y de revisión todavía no "
            "distinguen varios juegos. No se ha creado nada."
        )
    resultados = [guardar_perfil(
        Juego(juego.carpeta, juego.ruta, SIN_ALTA, ident, nombre_ok, None),
        perfil_nuevo(ident, nombre_ok),
        vault_writer.huella_ausente(),
    )]
    registrado = juego_registrado(carpeta)
    catalogo = leer_catalogo(registrado)
    if not catalogo.existe:
        resultados.append(guardar_catalogo(registrado, catalogo_nuevo(ident), catalogo.huella))
    return registrado, resultados
