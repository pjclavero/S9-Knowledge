# -*- coding: utf-8 -*-
"""SELLAR y APLICAR desde la consola del operador. El llamador que faltaba.

QUÉ ESTABA ROTO
---------------
`apply_v3(...)` —la única definición de «aplicar V3», con `compute_apply_id` y
`compute_ownership_id` dentro— estaba completa y tenía CERO llamadores desde
`viewer/`. Una función completa sin llamador en el recorrido real del operador
es capacidad NO USABLE: desde el producto, aprobar una propuesta no escribía
nunca nada en el grafo, y nada lo decía.

EL CONTRATO QUE ESTE MÓDULO IMPLEMENTA
--------------------------------------
    ingest run -> propuestas -> decisiones en review.sqlite3
               -> SELLAR PLAN  (snapshot inmutable en review.sqlite3)
               -> APPLY consume ESE snapshot
               -> apply_id

El plan NO se recalcula en el momento de aplicar. Aunque el pipeline fuese
determinista hoy, aplicar un plan recalculado sería aplicar algo distinto de lo
que la persona revisó. Aquí se carga el snapshot sellado y se le entrega TAL
CUAL al núcleo. La mutación que sustituye esa carga por una regeneración del
plan tiene su control negativo en la suite, y se pone roja.

`plan_id` es identidad INTERNA. No se le pide al operador, no se le enseña y no
viaja en ninguna URL: la acción se dirige a la CORRIDA, que es lo que él sí
conoce porque el acuse de la ingesta se la nombró.

QUÉ NO HACE
-----------
No toca rollback, no crea una segunda cola, no crea un segundo almacén de
decisiones y no abre conexión a Neo4j antes de que el gate autorice — para eso
se le pasa `driver_factory` al `GraphWriter`, que es su contrato.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.services.result_provenance import es_apply_id
from app.services.v3_review import (
    ReviewError,
    ReviewService,
    _active_decisions,
    _proposal_id,
    load_proposals,
)
from app.services.v3_review_store import (
    AuditChainBroken,
    SealConflict,
    active_decision_ids,
)

log = logging.getLogger("panel.apply")

#: El nombre del bloque del sobre donde viajan las altas. Se DEFINE en el
#: motor (`knowledge_v3.review_plan.ALTAS_KEY`) y aqui se repite como
#: constante local para no cargar el puente del motor solo para leer una
#: cadena. El arnes comprueba que las dos coinciden: si el motor la renombra,
#: la prueba se pone roja diciendo exactamente eso, en vez de que la pantalla
#: se quede muda.
ALTAS_KEY = "entity_altas"

#: RC2-05 (#301). El origen «lo creo esta misma ingesta» tal como lo escribe el
#: motor (`review_plan.ORIGIN_THIS_RUN`). Constante local por la misma razon
#: que `ALTAS_KEY`, y con el mismo control: el arnes compara las dos.
ORIGEN_ESTA_INGESTA = "THIS_RUN"

#: MOTIVOS por los que un alta APROBADA no llega al plan, traducidos para una
#: persona. Las claves son los codigos del motor (`review_plan.ALTA_CODES`);
#: el texto es del visor, porque los codigos del motor no son para un
#: operador. Se traduce el CODIGO, nunca el texto del motor.
#:
#: UN CODIGO QUE NO SE SEPA TRADUCIR SE NOMBRA, NO SE DESCARTA: `motivo_de
#: _omision` devuelve una frase que dice que la entidad no llego al plan y que
#: el motivo no se sabe interpretar en este despliegue. Callarlo volveria a
#: producir exactamente el fallo que esta tabla existe para cerrar -- una
#: omision que el producto no menciona.
MOTIVOS_DE_ALTA_OMITIDA = {
    "ALTA_NOT_DECLARED_IN_RUN": (
        "Esta ingesta no la declaro entre sus entidades nuevas, asi que no se "
        "sabe como habria que crearla. Vuelve a solicitar la ingesta."
    ),
    "ALTA_NOT_REFERENCED": (
        "Ninguna de las afirmaciones que se van a anadir la menciona, asi que "
        "crearla dejaria una ficha vacia que nada sostiene."
    ),
    "ALTA_WITHOUT_TYPE": (
        "No consta de que clase de cosa se trata, y eso no se supone. Vuelve "
        "a darle el visto bueno indicando el tipo."
    ),
    # RC2-05 (#301). Al preparar se comprobo el conocimiento y la entidad YA
    # esta y no la creo esta ingesta (no siempre consta quien: un nodo sin
    # procedencia tambien cae aqui): no se crea otra vez. La accion que lo
    # resuelve existe y esta en la misma pantalla.
    "ALTA_ALREADY_IN_GRAPH": (
        "Ya esta en el conocimiento y no la anadio esta ingesta, asi que no se "
        "crea otra vez. Si es la misma entidad, pulsa abajo «Usar la entidad "
        "que ya existe» y vuelve a preparar lo aprobado; sus relaciones se anadiran "
        "sobre ella."
    ),
}


#: RC2-05 (H7). Frase de cada codigo por el que un plan sellado NO proyecta una
#: relacion que el operador aprobo. Cerrado: lo que no este aqui se dice como
#: «motivo no interpretable», nunca se descarta.
MOTIVOS_DE_PROYECCION_OMITIDA = {
    "PROJECTION_ALTA_NOT_IN_PLAN": (
        "uno de sus extremos es una entidad nueva cuya alta no entra en el plan"
    ),
    "PROJECTION_NO_ANCHOR": (
        "no se pudo comprobar contra el conocimiento existente a que apunta "
        "alguno de sus extremos"
    ),
    "PROJECTION_ANCHOR_NOT_OBSERVED": (
        "el estado de sus extremos no se leyo del conocimiento existente"
    ),
    "PROJECTION_ENTITY_NOT_IN_GRAPH": (
        "alguno de sus extremos no existe todavia en el conocimiento"
    ),
    "PROJECTION_NEGATED_FACT": "el hecho esta negado en el texto",
    # RC2-05 (#301).
    "PROJECTION_EXISTING_NOT_CONFIRMED": (
        "uno de sus extremos ya esta en el conocimiento (no lo anadio esta "
        "ingesta) y no has aprobado usar esa entidad existente; puedes "
        "hacerlo en la pantalla de entidades nuevas"
    ),
}

#: RC2-05 (#301). Las omisiones que se resuelven con la accion de ENLACE con
#: una entidad existente, y solo con ella. Si todo lo que falta es esto, el
#: acuse lo dice con su propia frase y manda a esa accion.
CODIGOS_DE_ENLACE_PENDIENTE = frozenset({
    "PROJECTION_EXISTING_NOT_CONFIRMED", "ALTA_ALREADY_IN_GRAPH",
})


def motivo_de_proyeccion_omitida(codigo: str) -> str:
    return MOTIVOS_DE_PROYECCION_OMITIDA.get(
        str(codigo or ""),
        "este despliegue no sabe interpretar el motivo que quedo registrado",
    )


#: Un hecho NEGADO no proyecta arista y NO es una relacion aprobada que se
#: pierda: el grafo no aprende lo que el texto niega. Se registra en el log, no
#: se cuenta como omision ante el operador.
CODIGO_HECHO_NEGADO = "PROJECTION_NEGATED_FACT"


def _nombre_de_extremo(entity_id, altas) -> str:
    """El nombre que la corrida declaro para el extremo, o su identificador."""
    declarada = (altas or {}).get(entity_id)
    if isinstance(declarada, dict) and declarada.get("name"):
        return str(declarada["name"])
    return str(entity_id or "")


def entradas_de_omision(omitidas, aprobadas: list, job_id: str) -> list:
    """Las omisiones que se le DICEN al operador, con la relacion identificada.

    `omitidas` son los `OmittedProjection` del sellado. Se descartan los de
    hecho negado (no son una relacion perdida) y a cada una se le anade QUE
    relacion era --extremos y predicado de la propuesta aprobada--, para que la
    pantalla pueda decir cual, no solo cuantas. Los extremos salen del NOMBRE
    que la corrida declaro para el alta o, si no, del identificador.
    """
    por_id = {str(p.get("proposal_id")): p for p in aprobadas or ()}
    salida = []
    for omitida in omitidas or ():
        fila = omitida.to_dict() if hasattr(omitida, "to_dict") else dict(omitida)
        if fila.get("code") == CODIGO_HECHO_NEGADO:
            continue
        propuesta = por_id.get(str(fila.get("proposal_id"))) or {}
        descripcion = describir_propuesta(propuesta, job_id)
        fila["subject"] = descripcion["sujeto"]
        fila["object"] = descripcion["objeto"]
        fila["predicate"] = descripcion["predicado"]
        salida.append(fila)
    return salida


def describir_propuesta(propuesta: dict, job_id: str) -> dict:
    """`{sujeto, predicado, objeto}` de una propuesta, por el nombre que la corrida declaro."""
    cuerpo = propuesta.get("proposal") or {}
    resolucion = propuesta.get("resolution") or {}
    bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id) or {}
    altas = bloque.get("entity_altas") or {}
    sujeto = resolucion.get("subject") or cuerpo.get("subject")
    objeto = resolucion.get("object") or cuerpo.get("object")
    return {
        "sujeto": _nombre_de_extremo(sujeto, altas),
        "predicado": str(cuerpo.get("predicate") or ""),
        "objeto": _nombre_de_extremo(objeto, altas),
    }


def _proyecciones_omitidas_de(fila) -> tuple:
    """`({code, motivo, sujeto, predicado, objeto}, ...)` de la fila de un plan.

    `()` si no consta. Una fila anterior a este corte (sin columna, o a NULL)
    es AUSENCIA DE CONSTANCIA: no se afirma ni que falten relaciones ni que no.
    """
    try:
        crudo = fila["projections_omitted_json"]
    except (KeyError, IndexError):
        return ()
    if not crudo:
        return ()
    try:
        entradas = json.loads(crudo)
    except (TypeError, ValueError):  # pragma: no cover - fila corrupta
        return ()
    salida = []
    for entrada in entradas if isinstance(entradas, list) else ():
        if not isinstance(entrada, dict) or not entrada.get("code"):
            continue
        codigo = str(entrada["code"])
        if codigo == CODIGO_HECHO_NEGADO:
            continue
        salida.append({
            "code": codigo,
            "motivo": motivo_de_proyeccion_omitida(codigo),
            "sujeto": str(entrada.get("subject") or ""),
            "predicado": str(entrada.get("predicate") or ""),
            "objeto": str(entrada.get("object") or ""),
        })
    return tuple(salida)


#: RC2-05 (#301). Nota del apply cuando alguna alta APROBADA no estaba en el
#: plan aplicado. Hermana de `APPLY_RELATIONS_NOT_PROJECTED`.
NOTA_ALTAS_NO_CREADAS = "APPLY_ALTAS_NOT_CREATED"


def _altas_omitidas_de_fila(fila) -> tuple:
    """`({entity_id, code}, ...)` de las altas aprobadas que el plan no trae.

    `()` si no consta (fila anterior al corte de altas, o columna a NULL).
    """
    try:
        crudo = fila["altas_omitidas_json"]
    except (KeyError, IndexError, TypeError):
        return ()
    try:
        entradas = json.loads(crudo) if crudo else []
    except (TypeError, ValueError):  # pragma: no cover - fila corrupta
        return ()
    return tuple(
        {"entity_id": str(e["entity_id"]), "code": str(e.get("code") or "")}
        for e in (entradas if isinstance(entradas, list) else ())
        if isinstance(e, dict) and e.get("entity_id")
    )


def notas_con_omisiones(notas: list, sin_proyectar: tuple) -> list:
    """Las notas del apply, con `APPLY_RELATIONS_NOT_PROJECTED` si faltan relaciones."""
    notas = list(notas)
    if sin_proyectar and "APPLY_RELATIONS_NOT_PROJECTED" not in notas:
        notas.append("APPLY_RELATIONS_NOT_PROJECTED")
    return notas


def motivo_de_omision(codigo: str) -> str:
    """La frase del motivo, o la DECLARACION de que no se sabe traducirlo."""
    conocido = MOTIVOS_DE_ALTA_OMITIDA.get(str(codigo or ""))
    if conocido:
        return conocido
    return (
        "No se anadio al conocimiento, y este despliegue no sabe interpretar "
        "el motivo que quedo registrado. Avisa a quien administra el servicio."
    )

__all__ = [
    "AltaDeEntidad",
    "ApplyError",
    "EstadoDelPlan",
    "ReviewApplyService",
    "CODIGOS",
    "ENV_ALLOW_REAL_INGEST",
    "ENV_WRITER_WORKSPACE",
    "PermisoDeAplicar",
    "permiso_de_aplicar",
    "entorno_del_gate",
    "declaracion_de_escritura",
]

#: Las DOS declaraciones que el gate del writer exige para escribir de verdad.
#: Se nombran aquí para que el panel pueda decir «no está habilitado» sin
#: llamar al writer, y para que el invariante de despliegue sea enumerable.
ENV_ALLOW_REAL_INGEST = "S9K_ALLOW_REAL_INGEST"
ENV_WRITER_WORKSPACE = "S9K_WRITER_WORKSPACE"


# ---------------------------------------------------------------------------
# EL PERMISO DE APLICAR SE LEE DE LA CONFIGURACION DEL PRODUCTO (A29 / P6)
# ---------------------------------------------------------------------------
# Antes se leia de `os.environ` a pelo. `viewer/.env` NO se exporta al entorno
# del proceso (pydantic-settings lo lee para `Settings`, pero no lo publica), asi
# que escribir `S9K_ALLOW_REAL_INGEST=1` y `S9K_WRITER_WORKSPACE=<juego>` en el
# `.env` del servicio no habilitaba nada: la pantalla decia «no habilitado» y no
# habia forma de saber por que. Ahora se lee por la MISMA autoridad que el resto
# de ajustes gobernados por `.env` (entorno del proceso > `.env` > nada; con el
# nombre exacto, `app.config.effective_env_value_exacto`), y el gate del writer
# recibe EXACTAMENTE esos valores (`entorno_del_gate`): la pantalla y el gate no
# pueden discrepar.

#: Causas CERRADAS de «¿se puede anadir al conocimiento?». Se pintan por codigo.
PERMISO_HABILITADO = "habilitado"
PERMISO_DESACTIVADO = "desactivado"
PERMISO_SIN_JUEGO = "sin_juego"
PERMISO_OTRO_JUEGO = "otro_juego"
CAUSAS_DE_PERMISO = (
    PERMISO_HABILITADO, PERMISO_DESACTIVADO, PERMISO_SIN_JUEGO, PERMISO_OTRO_JUEGO,
)


def declaracion_de_escritura() -> dict:
    """Las DOS declaraciones del gate, con su valor EFECTIVO (o `None`).

    Con el nombre EXACTO (`effective_env_value_exacto`): el gate del writer
    las ha exigido siempre asi, y una clave en minusculas en `.env` no puede
    abrir la escritura por una lectura mas tolerante que la del gate.
    """
    from app.config import effective_env_value_exacto  # noqa: PLC0415

    return {
        ENV_ALLOW_REAL_INGEST: effective_env_value_exacto(ENV_ALLOW_REAL_INGEST),
        ENV_WRITER_WORKSPACE: effective_env_value_exacto(ENV_WRITER_WORKSPACE),
    }


#: M-6. Separador de la LISTA de juegos en `S9K_WRITER_WORKSPACE`. El
#: identificador de juego no puede contener comas
#: (`_common-v3.schema.json#/$defs/workspace`: `^[A-Za-z0-9][A-Za-z0-9._-]*$`),
#: asi que la lista no es ambigua, y un valor sin comas es EXACTAMENTE la
#: declaracion de un solo juego de siempre.
SEPARADOR_DE_JUEGOS = ","


def juegos_con_escritura(declarado: Optional[str]) -> tuple:
    """Los juegos en los que la configuracion permite escribir (M-6).

    Cada elemento se compara despues por IGUALDAD EXACTA con el juego de la
    ingesta: no se recortan espacios ni se pliegan mayusculas. Un elemento mal
    escrito (`" trudvang"`) no coincide con ningun juego y no habilita nada:
    falla cerrado, igual que la regla del gate con un solo valor.
    """
    if not isinstance(declarado, str) or not declarado:
        return ()
    return tuple(j for j in declarado.split(SEPARADOR_DE_JUEGOS) if j)


#: `S9K_WRITER_WORKSPACE=*`: se puede escribir en cualquier juego RECONOCIDO EN
#: LA BOVEDA. Solo si es el valor ENTERO: dentro de una lista es un nombre que no
#: coincide con ningun juego (el identificador no admite `*`).
TODA_LA_BOVEDA = "*"


def juegos_de_la_boveda() -> tuple:
    """Los juegos que la boveda reconoce AHORA, sin los repetidos (N-4).

    La regla es la unica del producto (`boveda_juegos`, docs/89 y docs/v3/66):
    carpeta de primer nivel valida, con el juego que declara su perfil o su
    nombre. Sin boveda declarada, o si no se puede mirar, ninguno: con `*` no
    poder mirar es no poder escribir.
    """
    from app import boveda_juegos, sources_catalog  # noqa: PLC0415

    raiz = sources_catalog.raiz_de_bovedas()
    if raiz is None:
        return ()
    declarados = [ws for _carpeta, ws in boveda_juegos.declaraciones(raiz)]
    return tuple(sorted(
        ws for ws in set(declarados)
        if declarados.count(ws) == 1 and boveda_juegos.es_identificador_de_juego(ws)))


def entorno_del_gate(workspace: Optional[str] = None) -> dict:
    """El entorno que se entrega al gate del writer.

    Es el del proceso con las dos declaraciones sustituidas por su valor
    efectivo. Sin esto, la pantalla (que lee `.env`) diria «habilitado» y el
    gate (que solo veria `os.environ`) rechazaria: el boton que nunca funciona.

    M-6 (permiso por juego). Con `workspace` —el juego del plan que se va a
    aplicar— y SOLO si ese juego esta entre los habilitados por la
    configuracion (`permiso_de_aplicar(workspace).habilitado`), el gate recibe
    `S9K_WRITER_WORKSPACE = <ese juego>`. El gate NO cambia: sigue exigiendo el
    permiso con valor exacto "1" y que `S9K_WRITER_WORKSPACE` coincida
    EXACTAMENTE con el juego del plan (docs/v3/09, filas 7-8). Si el juego no
    esta habilitado, el gate recibe la declaracion tal cual y la rechaza.
    """
    entorno = dict(os.environ)
    for clave, valor in declaracion_de_escritura().items():
        if valor is not None:
            entorno[clave] = valor
    if workspace is not None and permiso_de_aplicar(workspace).habilitado:
        entorno[ENV_WRITER_WORKSPACE] = workspace
    return entorno


class PermisoDeAplicar:
    """Si aplicar esta habilitado, para que juego, y por que no si no lo esta.

    `juego` es el juego DECLARADO en la configuracion (`S9K_WRITER_WORKSPACE`),
    o `None` si no se declaro. `pedido` es el juego de la ingesta por la que se
    pregunta, si se pregunta por una. `juegos` (M-6) es la LISTA de juegos
    habilitados para escribir; con un solo juego, `(juego,)`. `toda_la_boveda`:
    la declaracion es `*` y `juegos` son los que la boveda reconoce ahora.
    """

    __slots__ = ("causa", "juego", "pedido", "juegos", "toda_la_boveda")

    def __init__(self, causa: str, juego: Optional[str], pedido: Optional[str] = None,
                 juegos: Optional[tuple] = None, toda_la_boveda: bool = False):
        if causa not in CAUSAS_DE_PERMISO:
            raise ValueError(f"causa de permiso desconocida: {causa!r}")
        self.causa = causa
        self.juego = juego
        self.pedido = pedido
        self.juegos = tuple(juegos) if juegos is not None else juegos_con_escritura(juego)
        self.toda_la_boveda = bool(toda_la_boveda)

    @property
    def habilitado(self) -> bool:
        return self.causa == PERMISO_HABILITADO

    def _lista(self) -> str:
        return ", ".join(f"«{j}»" for j in self.juegos)

    @property
    def mensaje(self) -> str:
        """Lo que pasa, en lenguaje de producto."""
        if self.toda_la_boveda and self.causa != PERMISO_DESACTIVADO:
            return self._mensaje_de_toda_la_boveda()
        if self.causa == PERMISO_HABILITADO and len(self.juegos) > 1:
            if self.pedido:
                return f"Añadir al conocimiento está habilitado para el juego «{self.pedido}»."
            return f"Añadir al conocimiento está habilitado para los juegos {self._lista()}."
        if self.causa == PERMISO_HABILITADO:
            return f"Añadir al conocimiento está habilitado para el juego «{self.juego}»."
        if self.causa == PERMISO_DESACTIVADO:
            return ("Añadir al conocimiento está desactivado en la configuración "
                    "de este servicio, así que no se ofrece ni se aplica nada.")
        if self.causa == PERMISO_SIN_JUEGO:
            return ("Añadir al conocimiento está activado, pero la configuración no "
                    "dice en qué juego se puede escribir, así que no se ofrece ni se "
                    "aplica nada.")
        if len(self.juegos) > 1:
            return (f"Añadir al conocimiento está habilitado solo para los juegos "
                    f"{self._lista()}, y esta ingesta es del juego «{self.pedido}», "
                    "así que no se ofrece ni se aplica nada.")
        return (f"Añadir al conocimiento está habilitado solo para el juego "
                f"«{self.juego}», y esta ingesta es del juego «{self.pedido}», así "
                "que no se ofrece ni se aplica nada.")

    def _mensaje_de_toda_la_boveda(self) -> str:
        if self.causa == PERMISO_HABILITADO:
            if self.pedido:
                return f"Añadir al conocimiento está habilitado para el juego «{self.pedido}»."
            return ("Añadir al conocimiento está habilitado para todos los juegos de "
                    f"la bóveda: {self._lista()}.")
        if self.causa == PERMISO_SIN_JUEGO:
            return ("Añadir al conocimiento está habilitado para todos los juegos de la "
                    "bóveda, pero ahora mismo no se reconoce ninguno, así que no se "
                    "ofrece ni se aplica nada.")
        return ("Añadir al conocimiento está habilitado para todos los juegos de la "
                f"bóveda, y «{self.pedido}» no es uno de ellos: no tiene carpeta propia "
                "o la declaran varias. No se ofrece ni se aplica nada.")

    @property
    def que_hacer(self) -> Optional[str]:
        """Qué hacer para habilitarlo. `None` si ya lo está."""
        if self.causa == PERMISO_HABILITADO:
            return None
        if self.toda_la_boveda and self.causa != PERMISO_DESACTIVADO:
            return ("Comprueba que la bóveda está disponible y que el juego tiene una "
                    "sola carpeta de primer nivel en ella. No hace falta cambiar la "
                    "configuración ni reiniciar.")
        juego = f"el juego «{self.pedido}»" if self.pedido else "el juego en el que se va a escribir"
        if self.causa == PERMISO_DESACTIVADO:
            paso = f"activar «añadir al conocimiento» e indicar {juego}"
        elif self.causa == PERMISO_SIN_JUEGO:
            paso = f"indicar {juego}"
        else:
            # M-6: se AÑADE el juego a la lista; cambiar uno por otro quitaria
            # el permiso al juego que ya lo tenia.
            paso = (f"añadir {juego} a la lista de juegos en los que se puede "
                    "escribir (identificadores separados por comas, sin espacios)")
        # En PRODUCCION solo vale el fichero de entorno del servicio: el `.env`
        # del visor lo borra `deploy.sh` de cada release, y un permiso puesto
        # alli se perderia en silencio en el siguiente despliegue.
        return (f"Para habilitarlo, quien administra el servicio tiene que {paso} "
                "en el fichero de entorno del servicio (el de /etc, que se conserva "
                "entre despliegues) y reiniciar el servicio. El .env del visor solo "
                "sirve en desarrollo. La pantalla «Configuración» del menú de "
                "administración dice qué ajuste falta.")

    def para_pantalla(self) -> dict:
        return {
            "habilitado": self.habilitado,
            "causa": self.causa,
            "juego": self.juego,
            "juegos": list(self.juegos),
            "pedido": self.pedido,
            "mensaje": self.mensaje,
            "que_hacer": self.que_hacer,
        }


def permiso_de_aplicar(workspace: Optional[str] = None) -> PermisoDeAplicar:
    """El permiso de aplicar, leido de la configuracion del producto.

    Misma regla EXACTA que el gate del writer (`S9K_ALLOW_REAL_INGEST` vale
    exactamente "1" y `S9K_WRITER_WORKSPACE` coincide con el juego), para que
    lo que dice la pantalla sea lo que el gate hara. Sin `workspace` responde
    a «¿esta habilitado, y para que juegos?».

    M-6: `S9K_WRITER_WORKSPACE` admite una LISTA de juegos separados por comas
    (`juegos_con_escritura`). El juego de la ingesta tiene que ser
    EXACTAMENTE uno de ellos; un solo valor sin comas se comporta igual que
    siempre.

    `S9K_WRITER_WORKSPACE=*`: los juegos son los de la boveda
    (`juegos_de_la_boveda`). Anadir un mundo es crear su carpeta; no se toca la
    configuracion. El gate sigue recibiendo el juego del plan, uno y exacto.
    """
    declarado = declaracion_de_escritura()
    juego = declarado[ENV_WRITER_WORKSPACE] or None
    if declarado[ENV_ALLOW_REAL_INGEST] == "1" and juego == TODA_LA_BOVEDA:
        return _permiso_en_toda_la_boveda(workspace)
    juegos = juegos_con_escritura(juego)
    if declarado[ENV_ALLOW_REAL_INGEST] != "1":
        return PermisoDeAplicar(PERMISO_DESACTIVADO, juego, workspace, juegos)
    if not juegos:
        return PermisoDeAplicar(PERMISO_SIN_JUEGO, None, workspace, ())
    if workspace is not None and workspace not in juegos:
        return PermisoDeAplicar(PERMISO_OTRO_JUEGO, juego, workspace, juegos)
    if workspace is not None and len(juegos) > 1:
        # El juego para el que SI esta habilitado es el pedido, no la lista.
        return PermisoDeAplicar(PERMISO_HABILITADO, workspace, workspace, juegos)
    return PermisoDeAplicar(PERMISO_HABILITADO, juego, workspace, juegos)


def _permiso_en_toda_la_boveda(workspace: Optional[str]) -> PermisoDeAplicar:
    """`permiso_de_aplicar` con `S9K_WRITER_WORKSPACE=*`."""
    juegos = juegos_de_la_boveda()
    if not juegos:
        causa = PERMISO_SIN_JUEGO
    elif workspace is not None and workspace not in juegos:
        causa = PERMISO_OTRO_JUEGO
    else:
        causa = PERMISO_HABILITADO
    return PermisoDeAplicar(causa, workspace if causa == PERMISO_HABILITADO else None,
                            workspace, juegos, toda_la_boveda=True)


#: Códigos ESTABLES de esta capacidad. Son los que el panel convierte en frase;
#: ninguno lleva ruta, traza ni identidad interna.
CODIGOS = (
    "REVIEW_STORE_UNAVAILABLE",
    "NO_APPROVED_PROPOSALS",
    "NO_APPLICABLE_PROPOSALS",
    "SEAL_CONFLICT",
    "PLAN_NOT_SEALED",
    "PLAN_ALREADY_APPLIED",
    "PLAN_APPLY_IN_FLIGHT",
    "AUDIT_CHAIN_BROKEN",
    "PLAN_SUPERSEDED",
    #: EL MISMO ESTADO, PERO CON LA CAUSA MEDIDA. `superseded` se alcanza por
    #: tres caminos y solo uno es «una decision cambio». Cuando la fila lleva
    #: notas de apply --que SOLO escribe `finish_apply`-- el camino fue un
    #: APPLY FALLIDO, y eso se dice en vez de achacarlo a una decision.
    "PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO",
    "APPLY_NOT_ENABLED",
    "GRAPH_UNAVAILABLE",
    "APPLY_REJECTED",
    #: El rechazo del writer, DICHO. Los tres cambian la decision de quien lee
    #: --si reintentar sirve o no--, que es justo lo que el mensaje generico le
    #: negaba mientras el motivo se quedaba en `log.error`.
    "APPLY_REJECTED_ESQUEMA",
    "APPLY_REJECTED_SESION",
    "APPLY_REJECTED_GRAFO",
    "APPLY_FAILED",
    #: L2 ESCRITO y algo declarado SIN materializar. No es un fallo del apply
    #: --el conocimiento esta-- y no es un exito: es el estado PARCIAL dicho en
    #: voz alta. El operador puede reintentar; la reconciliacion es idempotente.
    "APPLY_INCOMPLETE",
    #: RC2-05 (N4). Algo de lo que el plan iba a CREAR ya existe en el
    #: conocimiento (p. ej. una entidad que anadio otra ingesta): el writer
    #: aborta el plan entero. Reintentar da el mismo resultado.
    "APPLY_REJECTED_YA_EXISTE",
    "PLAN_SUPERSEDED_YA_EXISTE",
    #: N8/N9. Las otras dos formas de «ya existe», cada una con su causa y su
    #: remedio: una AFIRMACION repetida (la anadio otra ingesta) y una relacion
    #: nueva apoyada en una entidad que ya creo un plan anterior.
    "APPLY_REJECTED_AFIRMACION_YA_EXISTE",
    "PLAN_SUPERSEDED_AFIRMACION_YA_EXISTE",
    "APPLY_REJECTED_ANCLA_YA_APLICADA",
    "PLAN_SUPERSEDED_ANCLA_YA_APLICADA",
    #: P4. La cuarta forma de «ya existe»: lo que se iba a crear YA esta, pero
    #: con OTRA visibilidad (lo normal: la misma fuente, reingerida desde otra
    #: carpeta, o anadida antes de que la carpeta declarase visibilidad). La
    #: visibilidad de lo escrito no se cambia desde aqui.
    "APPLY_REJECTED_OTRA_VISIBILIDAD",
    "PLAN_SUPERSEDED_OTRA_VISIBILIDAD",
    #: EL ALTA QUE SE PIDIO APROBAR NO ES UN ALTA DE ESTA CORRIDA. Cubre los
    #: tres casos de una vez, y a proposito: un id inventado, un id de otra
    #: corrida y un id de OTRO WORKSPACE son indistinguibles desde fuera y
    #: darles codigos distintos convertiria el formulario en un oraculo que
    #: dice si cierta entidad existe en otro ambito.
    "ALTA_DESCONOCIDA",
    #: Se pidio aprobar sin decir cual. No se aprueba "la primera".
    "ALTA_NO_SELECCIONADA",
    #: G-1 (H-14). DESHACER lo anadido. Cada codigo dice si se borro algo o
    #: no; ninguno lleva identidades internas.
    "ROLLBACK_UNKNOWN",
    "ROLLBACK_NOT_APPLIED",
    "ROLLBACK_ALREADY_DONE",
    "ROLLBACK_IN_FLIGHT",
    "ROLLBACK_DOCUMENT_MISSING",
    "ROLLBACK_NOT_CONFIRMED",
    "ROLLBACK_BLOCKED_DEPENDENTS",
    "ROLLBACK_NOT_AUTHORIZED",
    "ROLLBACK_AUDIT_UNAVAILABLE",
    "ROLLBACK_INCOMPLETE",
    "ROLLBACK_RESIDUE",
    "ROLLBACK_FAILED",
    #: Revision de #310: no se sabe cuanto se borro; las dos esperas por juego
    #: (solo con una reserva VIVA); el apply propio aun en marcha o huerfano; y
    #: el desenlace que llego cuando la reserva ya se habia liberado.
    "ROLLBACK_UNCERTAIN",
    "ROLLBACK_WAITS_APPLY",
    "PLAN_APPLY_WAITS_ROLLBACK",
    "ROLLBACK_PLAN_STILL_APPLYING",
    "ROLLBACK_PLAN_APPLY_ORPHANED",
    "ROLLBACK_RESULT_AFTER_RELEASE",
    #: El alta no trae tipo y quien aprueba tampoco lo declaro. El tipo no se
    #: inventa: sin el, el plan no puede crear la entidad.
    "ALTA_SIN_TIPO",
    #: RC2-05 (#301). Al preparar hay que COMPROBAR el conocimiento que ya
    #: existe (que altas estan ya, con que version) y el grafo no contesto:
    #: no se sella. Fallo cerrado: sin esa lectura el plan podria intentar
    #: crear lo que ya esta y abortar entero al aplicar.
    "SEAL_GRAPH_UNAVAILABLE",
    #: RC2-05 (#301) con varios juegos (M-1). Lo aprobado declara un juego
    #: distinto del de la corrida que se sella: la lectura del grafo seria la
    #: de OTRO juego. No se lee ni se sella.
    "SEAL_OTRO_JUEGO",
    #: El enlace con una entidad existente: sin decir cual, o una que el
    #: ultimo plan preparado no vio en el conocimiento (o que no esta al
    #: alcance de quien aprueba). Un solo codigo para los dos ultimos, por la
    #: misma razon que `ALTA_DESCONOCIDA`: no hacer de oraculo.
    "ENLACE_NO_SELECCIONADO",
    "ENLACE_DESCONOCIDO",
    #: Un alta choca con una entidad que preparar de nuevo NO veria (fuera del
    #: ambito del plan): repetir daria el mismo aborto. Ver `CAUSA_QUE_BLOQUEA`.
    "APPLY_REJECTED_YA_EXISTE_FUERA_DE_ALCANCE",
    "PLAN_SUPERSEDED_YA_EXISTE_FUERA_DE_ALCANCE",
)


#: Rechazo del writer -> codigo de operador. CERRADO: lo que no este aqui sale
#: como `APPLY_REJECTED`, que sigue siendo cierto (no se escribio nada) aunque
#: no diga la causa. Se traduce el CODIGO del rechazo, nunca su texto.
RECHAZOS_CON_CAUSA = {
    "EXEC_SCHEMA_CONSTRAINTS_MISSING": "APPLY_REJECTED_ESQUEMA",
    "EXEC_REVELACION_NO_DECLARADA": "APPLY_REJECTED_SESION",
    "EXEC_DRIVER_FAILURE": "APPLY_REJECTED_GRAFO",
    "EXEC_TARGET_ALREADY_EXISTS": "APPLY_REJECTED_YA_EXISTE",
    "EXEC_ANCHOR_NOT_CREATED_HERE": "APPLY_REJECTED_ANCLA_YA_APLICADA",
}

#: Rechazos que dicen «lo que iba a crear ya existe»: el apply fallido deja una
#: nota propia para que el plan `superseded` lo diga. Hay TRES causas, con
#: remedios distintos, y se distinguen por la OPERACION que choco:
#:   * un ALTA de entidad (`CREATE_ENTITY`) -> la entidad entro en el
#:     conocimiento DESPUES de preparar (otra ingesta, u otro APPLY a la vez).
#:     RC2-05 (#301): preparar de nuevo YA NO repite el choque, porque el
#:     sellado lee el grafo y no vuelve a crearla; la pantalla lo ofrece;
#:   * una AFIRMACION repetida (`CREATE_ASSERTION`) -> el revisor puede
#:     rechazar esa propuesta y volver a preparar: SI se ofrece;
#:   * una relacion apoyada en un alta que no se ejecuto aqui
#:     (`EXEC_ANCHOR_NOT_CREATED_HERE`), que solo puede venir de un plan
#:     sellado ANTES de este corte -> preparar de nuevo lo resuelve.
CONFLICTOS_DE_ENTIDAD = ("EXEC_TARGET_ALREADY_EXISTS", "EXEC_ANCHOR_NOT_CREATED_HERE")
NOTA_CONFLICTO_DE_ENTIDAD = "APPLY_ENTITY_CONFLICT"
NOTA_CONFLICTO_DE_AFIRMACION = "APPLY_ASSERTION_CONFLICT"
NOTA_CONFLICTO_DE_ANCLA = "APPLY_ANCHOR_CONFLICT"
#: RC2-05 (#301). El alta choco con una entidad que el SELLADO NO VERIA: existe
#: con ese `entity_id` en el workspace, pero fuera del ambito del plan (otra
#: partida). Preparar de nuevo produciria el mismo `CREATE_ENTITY` y el mismo
#: aborto: un bucle. Se distingue de `NOTA_CONFLICTO_DE_ENTIDAD` mirando, tras
#: el aborto, si el sellado la veria (`ReviewApplyService._visible_al_preparar`).
NOTA_CONFLICTO_DE_ENTIDAD_NO_VISIBLE = "APPLY_ENTITY_CONFLICT_NOT_VISIBLE"
#: P4. «Ya existe con otra visibilidad»: el writer lo marca en el DETALLE del
#: rechazo (`otra_visibilidad`), no en el texto.
NOTA_CONFLICTO_DE_VISIBILIDAD = "APPLY_VISIBILITY_CONFLICT"
#: Prefijo de la nota que dice CUAL propuesta provoco el conflicto.
PREFIJO_PROPUESTA_EN_CONFLICTO = "APPLY_CONFLICT_PROPOSAL:"
#: nota -> (codigo del acuse de rechazo, codigo del plan superseded)
CONFLICTOS_POR_NOTA = {
    NOTA_CONFLICTO_DE_ENTIDAD_NO_VISIBLE: (
        "APPLY_REJECTED_YA_EXISTE_FUERA_DE_ALCANCE", "PLAN_SUPERSEDED_YA_EXISTE_FUERA_DE_ALCANCE"),
    NOTA_CONFLICTO_DE_ENTIDAD: ("APPLY_REJECTED_YA_EXISTE", "PLAN_SUPERSEDED_YA_EXISTE"),
    NOTA_CONFLICTO_DE_AFIRMACION: (
        "APPLY_REJECTED_AFIRMACION_YA_EXISTE", "PLAN_SUPERSEDED_AFIRMACION_YA_EXISTE"),
    NOTA_CONFLICTO_DE_ANCLA: (
        "APPLY_REJECTED_ANCLA_YA_APLICADA", "PLAN_SUPERSEDED_ANCLA_YA_APLICADA"),
    NOTA_CONFLICTO_DE_VISIBILIDAD: (
        "APPLY_REJECTED_OTRA_VISIBILIDAD", "PLAN_SUPERSEDED_OTRA_VISIBILIDAD"),
}
#: Las causas de superseded que SON un conflicto de lo que ya existe.
CAUSAS_DE_CONFLICTO = frozenset(v[1] for v in CONFLICTOS_POR_NOTA.values())
#: RC2-05 (#301). Bloquea «preparar» un alta que choca con una entidad que el
#: sellado NO ve. Preparar de nuevo repetiria el aborto; el remedio es de quien
#: revisa (rechazar las propuestas que nombran esa entidad), y el bloqueo se
#: levanta en cuanto cambia una decision del plan. Un alta que choca con algo
#: que el sellado SI ve no bloquea: preparar de nuevo la ve y no la vuelve a
#: crear, que es justo el remedio.
CAUSA_QUE_BLOQUEA = "PLAN_SUPERSEDED_YA_EXISTE_FUERA_DE_ALCANCE"
#: P4. Tambien bloquea «ya existe con otra visibilidad»: volver a preparar lo
#: mismo aborta igual (nada cambia la visibilidad de lo escrito), asi que
#: ofrecerlo seria un bucle. Lo levanta lo mismo: cambiar una decision.
CAUSA_QUE_BLOQUEA_VISIBILIDAD = "PLAN_SUPERSEDED_OTRA_VISIBILIDAD"


def clasificar_conflicto(rejections, documento) -> Optional[dict]:
    """Que choco, segun la OPERACION del plan que el rechazo nombra.

    Devuelve `{nota, operador, decision_id}` o `None` si ningun rechazo es de
    esta familia. El tipo de la operacion sale del plan sellado, nunca del
    texto del rechazo.
    """
    tipos = {
        str(o.get("operation_id")): (str(o.get("operation_type")), o.get("decision_id"))
        for o in (documento or {}).get("mutation_operations") or ()
    }
    for r in rejections or ():
        codigo = getattr(r, "code", None)
        detalle = getattr(r, "detail", None)
        detalle = detalle if isinstance(detalle, dict) else {}
        tipo, decision = tipos.get(str(detalle.get("operation_id")), (None, None))
        if codigo == "EXEC_TARGET_ALREADY_EXISTS" and detalle.get("otra_visibilidad") is True:
            # P4: la misma identidad, ya escrita con otra visibilidad. Va
            # PRIMERO: decir solo «la anadio otra ingesta» ocultaria la causa.
            nota = NOTA_CONFLICTO_DE_VISIBILIDAD
        elif codigo == "EXEC_ANCHOR_NOT_CREATED_HERE":
            nota = NOTA_CONFLICTO_DE_ANCLA
        elif codigo == "EXEC_TARGET_ALREADY_EXISTS" and tipo == "CREATE_ENTITY":
            nota = NOTA_CONFLICTO_DE_ENTIDAD
        elif codigo == "EXEC_TARGET_ALREADY_EXISTS" and tipo == "CREATE_ASSERTION":
            nota = NOTA_CONFLICTO_DE_AFIRMACION
        else:
            continue
        return {"nota": nota, "operador": CONFLICTOS_POR_NOTA[nota][0],
                "decision_id": decision, "target_id": detalle.get("target_id")}
    return None


def insumos_del_sellado(decision_ids: dict, altas: list, enlaces) -> dict:
    """Lo APROBADO con lo que se sella un plan: decisiones, altas y enlaces.

    RC2-05 (#301). Se guarda con el plan para poder decir, despues de un
    APPLY, si hay algo aprobado que aquel plan no tenia en cuenta. Las
    decisiones son TODAS las aprobadas de la corrida, tambien las que el plan
    excluyo: si no, una propuesta aprobada que no se puede aplicar pareceria
    «nueva» para siempre.
    """
    return {
        "decisiones": sorted({str(d) for d in decision_ids.values() if d}),
        "altas": sorted({str(a) for a in altas if a}),
        "enlaces": sorted({str(e) for e in enlaces if e}),
    }


def _hay_novedades(fila, *, decisiones: set, altas: set, enlaces: set) -> bool:
    """¿Hay algo aprobado AHORA que no estaba entre los insumos del plan?

    Una fila anterior a este corte (sin `insumos_json`) NO dice nada: no se
    ofrece preparar de nuevo sobre una suposicion. Es el comportamiento de
    antes para esas filas.
    """
    try:
        crudo = fila["insumos_json"]
    except (KeyError, IndexError, TypeError):
        return False
    if not crudo:
        return False
    try:
        insumos = json.loads(crudo)
    except (TypeError, ValueError):
        return False
    if not isinstance(insumos, dict):
        return False
    return bool(
        {str(d) for d in decisiones if d} - set(insumos.get("decisiones") or ())
        or {str(a) for a in altas if a} - set(insumos.get("altas") or ())
        or {str(e) for e in enlaces if e} - set(insumos.get("enlaces") or ())
    )


def decisiones_cambiaron(fila, decision_ids_actuales: dict) -> bool:
    """¿Cambio alguna decision de las propuestas del plan DESPUES de sellarlo?

    Compara las decisiones con las que se sello (`decision_ids_json`) con las
    ACTIVAS ahora para las mismas propuestas (`proposal_ids_json`): una
    propuesta que ya no esta aprobada, o aprobada con otra decision, cuenta.
    Sin dato legible NO se bloquea: devuelve `True` (bloquear a ciegas es el
    estado danino).
    """
    try:
        propuestas = set(json.loads(fila["proposal_ids_json"] or "[]"))
        selladas = set(json.loads(fila["decision_ids_json"] or "[]"))
    except (KeyError, IndexError, TypeError, ValueError):
        return True
    if any(p not in decision_ids_actuales for p in propuestas):
        return True
    return {decision_ids_actuales[p] for p in propuestas} != selladas


def _proposal_id_en_conflicto(fila) -> Optional[str]:
    try:
        notas = json.loads(fila["apply_notes_json"] or "[]")
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    for nota in notas if isinstance(notas, list) else ():
        if isinstance(nota, str) and nota.startswith(PREFIJO_PROPUESTA_EN_CONFLICTO):
            return nota[len(PREFIJO_PROPUESTA_EN_CONFLICTO):] or None
    return None


#: RC2-02. Causas del rechazo del writer que se dejan en el LOG del visor.
#: Vocabulario CERRADO: sólo el `error_code` y la operación denegada que el
#: writer pone en `detail`, y sólo si ambos son de este catálogo. Nunca el
#: `message` del rechazo (puede llevar texto del servidor) ni otro campo.
_CAUSAS_ERROR_CODE = ("SCHEMA_PRIVILEGE_MISSING",)
_CAUSAS_OPERACION = ("SHOW CONSTRAINTS", "SHOW INDEXES", "CREATE CONSTRAINT",
                     "CREATE INDEX")


def _causas_de_rechazo(rejections) -> list:
    """`codigo/error_code/operacion` de cada rechazo con causa catalogada."""
    causas = []
    for r in rejections or ():
        detalle = getattr(r, "detail", None)
        if not isinstance(detalle, dict):
            continue
        error_code = detalle.get("error_code")
        operacion = detalle.get("operacion_denegada")
        if error_code in _CAUSAS_ERROR_CODE and operacion in _CAUSAS_OPERACION:
            causas.append(f"{getattr(r, 'code', '?')}/{error_code}/{operacion}")
        # RC2-05 (N4). «Lo que iba a crear ya existe»: se deja en el LOG, con el
        # MISMO mecanismo y vocabulario cerrado, QUE operacion del plan lo
        # provoco (el id de la operacion, nunca el texto del rechazo).
        codigo = getattr(r, "code", None)
        if codigo in CONFLICTOS_DE_ENTIDAD and isinstance(detalle.get("operation_id"), str):
            causas.append(f"{codigo}/{detalle['operation_id']}")
    return causas


def _codigo_de_rechazo(rechazos) -> str:
    """El codigo que se le publica al operador a partir de los del writer.

    ORDEN DECLARADO, no «el primero que venga»: un plan puede acumular varios
    rechazos y el que decide si reintentar sirve manda sobre el resto. Con dos
    causas traducibles gana la primera de `RECHAZOS_CON_CAUSA`, que es estable.
    """
    presentes = {str(c) for c in (rechazos or ())}
    for codigo, publico in RECHAZOS_CON_CAUSA.items():
        if codigo in presentes:
            return publico
    return "APPLY_REJECTED"


def causa_de_superseded(fila) -> str:
    """POR QUE quedo `superseded` esa fila de plan. UNA sola autoridad.

    AL ESTADO `superseded` SE LLEGA POR TRES CAMINOS
    ------------------------------------------------
    1. una decision de OTRA corrida del workspace lo invalido
       (`_supersede_sealed`),
    2. la misma corrida se volvio a sellar,
    3. un intento de APLICAR fallo y `record_apply_result(ok=False)` invalido
       el plan.

    El dato distingue el TERCERO de los otros dos, y solo ese: la columna
    `apply_notes_json` la escribe UNICAMENTE `finish_apply` /
    `record_apply_result`; ni el INSERT del sellado ni `_supersede_sealed` la
    tocan. O sea: columna presente <=> hubo un apply que termino mal.

    Entre el primero y el segundo NO HAY DATO QUE LOS SEPARE, y por eso los dos
    salen con el codigo generico. No se fabrica la causa que falta.

    POR QUE ESTA FUNCION EXISTE Y NO ES UNA LINEA REPETIDA
    -----------------------------------------------------
    Esta inferencia ya estaba resuelta —bien— en el POST del segundo intento, y
    SOLO ahi: el render GET del mismo estado no la tenia, asi que la pantalla
    seguia diciendo «una decision cambio... vuelve a prepararlo» tras un apply
    rechazado. El operador siguio ese consejo (Preparar -> Añadir) y volvio a
    fallar identicamente: el consejo era un BUCLE.

    Al reunirlas hay que mirar la columna CRUDA, no las notas ya parseadas.
    `record_apply_result` escribe `canonical(sorted(set(notes or ())))`, que
    para una lista vacia es la cadena `"[]"`: presente y VERDADERA como cadena,
    pero `()` una vez parseada. Decidir sobre la lista parseada haria que un
    apply fallido SIN notas se leyera como un cambio de decision — el mismo
    defecto de vuelta, en el caso mas dificil de ver.
    """
    if not fila:
        return "PLAN_SUPERSEDED"
    try:
        crudo = fila["apply_notes_json"]
    except (KeyError, IndexError, TypeError):
        crudo = None
    if crudo:
        try:
            notas = json.loads(crudo)
        except (TypeError, ValueError):
            notas = []
        for nota, (_operador, superseded) in CONFLICTOS_POR_NOTA.items():
            if isinstance(notas, list) and nota in notas:
                return superseded
        return "PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO"
    return "PLAN_SUPERSEDED"


class ApplyError(RuntimeError):
    """Fallo EXPRESADO PARA UN OPERADOR: un código estable y nada más.

    El detalle técnico no cabe aquí a propósito — no hay campo donde meterlo.
    Va al log del servidor, que es donde tiene que estar: el repositorio es
    público y una traza en pantalla es una ruta interna publicada.
    """

    def __init__(self, code: str, detail: str = ""):
        assert code in CODIGOS, f"código no declarado: {code}"
        self.code = code
        super().__init__(code)
        if detail:
            log.error("apply: %s | %s", code, detail)


class EstadoDelPlan:
    """Lo que la pantalla puede decir de la corrida. Sin conocimiento interno.

    NO lleva `plan_id`, ni `workspace`, ni `snapshot_id`, ni rutas, ni
    comandos: son identidades del servidor. Lleva lo que el operador necesita
    para decidir qué hacer y para entender qué pasó.

    SÍ LLEVA `apply_id`, Y NO CONTRADICE LO ANTERIOR. El `apply_id` no es una
    identidad del servidor que el operador no deba ver: es la identidad
    DURABLE de la ejecución (`apply:<32hex>`, `writer/apply_identity.py`) que
    el producto YA publica en la URL de `/panel/resultado/{apply_id}`. Sin él,
    el acuse de «aplicado» es un callejón sin salida: MEDIDO sobre el HTML
    real servido, el bloque `plan-revisado` en estado `applied` no contenía
    NI UN SOLO enlace, así que llegar a qué se escribió exigía salir a la
    línea de comandos o a Neo4j Browser. El dato ya estaba en la fila de
    `sealed_plans`; lo que faltaba era publicarlo.

    ES `Optional` A PROPÓSITO. `None` significa AUSENTE —no hay identidad
    durable registrada, o la que hay no tiene forma de `apply_id`—, y la
    pantalla lo dice como ausencia. No se inventa una atribución plausible:
    este corte va precisamente de procedencia, y un `apply_id` fabricado
    llevaría al operador al resultado de OTRA ejecución.
    """

    __slots__ = (
        "estado", "aprobadas", "pendientes", "en_el_plan", "excluidas",
        "afirmaciones_escritas", "habilitado", "avisos", "apply_id",
        "causa_superseded", "relaciones_no_proyectadas", "conflicto",
        "apply_id_reversion", "reversion",
        "ampliable", "pendientes_de_enlace",
    )

    def __init__(
        self,
        *,
        estado: str,
        aprobadas: int = 0,
        pendientes: int = 0,
        en_el_plan: int = 0,
        excluidas: tuple = (),
        afirmaciones_escritas: Optional[int] = None,
        habilitado: bool = False,
        avisos: tuple = (),
        apply_id: Optional[str] = None,
        causa_superseded: Optional[str] = None,
        relaciones_no_proyectadas: tuple = (),
        conflicto: Optional[dict] = None,
        apply_id_reversion: Optional[str] = None,
        reversion: Optional[dict] = None,
        ampliable: bool = False,
        pendientes_de_enlace: int = 0,
    ):
        #: G-1. La identidad del apply que se puede DESHACER desde la web, o
        #: `None`. Es la misma `apply_id` publica que la pantalla de resultado
        #: usa en su URL, pero se publica tambien en estados en los que esa
        #: pantalla ya no tiene que ensenar (`rollback_incomplete`).
        self.apply_id_reversion = apply_id_reversion
        #: G-1. El acta resumida del ULTIMO intento de deshacer (`None` si no
        #: hubo ninguno): desenlace y recuentos, sin identidades internas.
        self.reversion = reversion
        #: RC2-05 (#301). Tras un APPLY, hay decisiones, altas o enlaces
        #: APROBADOS que el plan aplicado no tenia en cuenta: se puede preparar
        #: de nuevo para anadir lo nuevo (lo ya anadido sale sin cambios). Sin
        #: esto, desde la misma ingesta no habia forma de anadir una relacion
        #: nueva sobre lo que ella misma creo (N1).
        self.ampliable = ampliable
        #: Entidades que el ultimo plan vio ya en el conocimiento, puestas por
        #: otra ingesta, con las que nadie ha aprobado enlazar todavia.
        self.pendientes_de_enlace = pendientes_de_enlace
        #: N8. CUAL relacion provoco el conflicto (`sujeto`, `predicado`,
        #: `objeto`), si el plan lo permite identificar; `None` si no consta.
        self.conflicto = conflicto
        #: RC2-05 (H7). Relaciones aprobadas que el plan sellado NO proyecta,
        #: con su codigo y su frase. `()` es AUSENCIA de constancia o de
        #: omision, no una afirmacion de que esten todas.
        self.relaciones_no_proyectadas = relaciones_no_proyectadas
        #: POR QUE quedo `superseded`, cuando el dato lo distingue. Es un
        #: CODIGO del catalogo (`PLAN_SUPERSEDED` o
        #: `PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO`), nunca una frase, y vale
        #: `None` en cualquier otro estado. La distincion NO se inventa aqui:
        #: la resuelve `causa_de_superseded`, que es la misma funcion que usa
        #: el POST del segundo intento.
        self.causa_superseded = causa_superseded
        self.apply_id = apply_id
        self.estado = estado
        self.aprobadas = aprobadas
        self.pendientes = pendientes
        self.en_el_plan = en_el_plan
        self.excluidas = excluidas
        self.afirmaciones_escritas = afirmaciones_escritas
        self.habilitado = habilitado
        self.avisos = avisos

    @property
    def sellable(self) -> bool:
        """¿Se puede ofrecer el botón de sellar? Sin aprobadas, NO.

        Requisito 8: sin plan aprobado no se habilita ni se finge la acción.

        RC2-05 (#301). Un plan APLICADO vuelve a ofrecerlo solo si hay algo
        aprobado que aquel plan no tenia en cuenta (`ampliable`): es la forma
        de anadir, desde la misma ingesta, relaciones nuevas sobre lo que ya
        creo. Sin novedades no se ofrece: preparar lo mismo no anadiria nada.
        """
        if self.estado == "applied":
            return self.ampliable and self.aprobadas > 0
        if self.causa_superseded == CAUSA_QUE_BLOQUEA_VISIBILIDAD:
            # P4: la visibilidad de lo ya escrito no cambia reintentando.
            return False
        if self.causa_superseded == CAUSA_QUE_BLOQUEA:
            # Un alta choco con algo que el sellado NO ve: preparar de nuevo
            # repetiria el aborto (bucle). `estado()` levanta el bloqueo en
            # cuanto cambia una decision del plan; la pantalla dice el remedio.
            return False
        if self.estado == "rolled_back":
            # G-1: lo DESHECHO limpio se puede volver a preparar (la reversion
            # retira las marcas de idempotencia del apply deshecho).
            return self.aprobadas > 0
        return self.estado in ("sin_plan", "superseded") and self.aprobadas > 0

    @property
    def aplicable(self) -> bool:
        """Se puede aplicar: sellado sin tocar, o PARCIAL por terminar.

        `partial` vuelve a ofrecer la accion a proposito. Es el unico estado
        desde el que reintentar es correcto: el plan es el mismo, la
        reejecucion es idempotente y lo que falta es justo lo que el reintento
        materializa. Dejarlo sin boton obligaria a volver a sellar, que
        abandonaria conocimiento ya escrito.
        """
        return self.estado in ("sealed", "partial") and self.en_el_plan > 0

    def to_dict(self) -> dict:
        return {
            "estado": self.estado,
            "aprobadas": self.aprobadas,
            "pendientes": self.pendientes,
            "en_el_plan": self.en_el_plan,
            "excluidas": [dict(e) for e in self.excluidas],
            "afirmaciones_escritas": self.afirmaciones_escritas,
            "habilitado": self.habilitado,
            "sellable": self.sellable,
            "aplicable": self.aplicable,
            "avisos": list(self.avisos),
            "apply_id": self.apply_id,
            "causa_superseded": self.causa_superseded,
            "relaciones_no_proyectadas": [dict(r) for r in self.relaciones_no_proyectadas],
            "conflicto": dict(self.conflicto) if self.conflicto else None,
            "apply_id_reversion": self.apply_id_reversion,
            "reversion": dict(self.reversion) if self.reversion else None,
            "ampliable": self.ampliable,
            "pendientes_de_enlace": self.pendientes_de_enlace,
        }


class AltaDeEntidad:
    """Un alta PENDIENTE o APROBADA, tal y como la pantalla la puede decir.

    LO QUE LLEVA Y POR QUE
    ----------------------
    `entity_id` SI viaja, y es la unica identidad interna que lo hace: es lo
    que el formulario devuelve para decir CUAL se aprueba, y aprobar por
    posicion --"la segunda de la lista"-- seria aprobar lo que la pantalla
    ordeno, no lo que la persona miro. Es el mismo criterio que el CLI, que
    tambien aprueba por id (`--aprobar-alta <ENTITY_ID>`).

    `evidencias` son los FRAGMENTOS SOPORTANTES de las propuestas de esta
    corrida que nombran a esta entidad, y nada mas. No se abre ninguna via
    nueva a la fuente: es el mismo `evidence.literal_text` que la pantalla de
    revision ya le enseño a esta misma persona para esas mismas propuestas, y
    se sirve despues del filtro de ambito, no antes.

    `aprobada_por` y `aprobada_en` son `None` mientras nadie la haya aprobado.
    `None` es AUSENCIA declarada: la pantalla dice "sin aprobar", no inventa un
    autor plausible.

    `entity_type` puede ser `None`. Tambien es ausencia: en un grafo nuevo el
    resolutor no tiene contra que inferir el tipo, y la pantalla tiene que
    pedirselo a quien aprueba en vez de elegir uno.
    """

    __slots__ = (
        "entity_id", "nombre", "entity_type", "aliases", "motivos",
        "evidencias", "aprobada", "aprobada_por", "aprobada_en", "omitida",
        "en_el_conocimiento", "enlace_aprobado",
    )

    def __init__(
        self,
        *,
        entity_id: str,
        nombre: Optional[str],
        entity_type: Optional[str],
        aliases: tuple = (),
        motivos: tuple = (),
        evidencias: tuple = (),
        aprobada: bool = False,
        aprobada_por: Optional[str] = None,
        aprobada_en: Optional[str] = None,
        omitida: Optional[str] = None,
        en_el_conocimiento: Optional[str] = None,
        enlace_aprobado: bool = False,
    ):
        #: RC2-05 (#301). Lo que el ULTIMO plan preparado vio en el grafo:
        #: `"esta_ingesta"` (la creo un APPLY anterior de esta misma ingesta),
        #: `"otra"` (ya estaba, puesta por otra ingesta u otro origen) o `None`
        #: (no consta que este: o no estaba, o todavia no se ha preparado).
        self.en_el_conocimiento = en_el_conocimiento
        #: Si alguien aprobo en esta ingesta usar la entidad que ya existe.
        self.enlace_aprobado = enlace_aprobado
        #: Frase del motivo por el que esta alta APROBADA no llego al ultimo
        #: plan preparado, o `None` si llego (o si todavia no hay plan).
        #: `None` NO significa "llego": significa que no consta omision, y la
        #: pantalla no afirma mas que eso.
        self.omitida = omitida
        self.entity_id = entity_id
        self.nombre = nombre
        self.entity_type = entity_type
        self.aliases = aliases
        self.motivos = motivos
        self.evidencias = evidencias
        self.aprobada = aprobada
        self.aprobada_por = aprobada_por
        self.aprobada_en = aprobada_en

    def to_dict(self) -> dict:
        return {
            "entity_id": self.entity_id,
            "nombre": self.nombre,
            "entity_type": self.entity_type,
            "aliases": list(self.aliases),
            "motivos": list(self.motivos),
            "evidencias": [dict(e) for e in self.evidencias],
            "aprobada": self.aprobada,
            "aprobada_por": self.aprobada_por,
            "aprobada_en": self.aprobada_en,
            "omitida": self.omitida,
            "en_el_conocimiento": self.en_el_conocimiento,
            "enlace_aprobado": self.enlace_aprobado,
        }


_PUENTE = threading.Lock()


def _motor():
    """El paquete del MOTOR, por el mismo puente que ya usa `jobs_client`.

    Visor -> motor es la única dirección posible (los dos publican un paquete
    `app` distinto) y ya está en uso para `jobs.job_store`. No se copia ni un
    símbolo: se importa la definición canónica.
    """
    with _PUENTE:
        raiz = Path(__file__).resolve().parents[3] / "data-engine" / "app"
        if raiz.is_dir() and str(raiz) not in sys.path:
            sys.path.insert(0, str(raiz))
    from knowledge_v3 import review_plan as review_plan_mod  # noqa: PLC0415
    from knowledge_v3.writer import cypher as cypher_mod  # noqa: PLC0415
    from knowledge_v3.writer.apply import ProvenanceBundle, apply_v3  # noqa: PLC0415
    from knowledge_v3.writer.effects import verify_effects  # noqa: PLC0415
    from knowledge_v3.writer.gate import OperatorRequest  # noqa: PLC0415
    from knowledge_v3.writer.writer import GraphWriter, MODE_APPLY  # noqa: PLC0415

    return _Motor(
        review_plan=review_plan_mod,
        cypher=cypher_mod,
        apply_v3=apply_v3,
        ProvenanceBundle=ProvenanceBundle,
        verify_effects=verify_effects,
        OperatorRequest=OperatorRequest,
        GraphWriter=GraphWriter,
        MODE_APPLY=MODE_APPLY,
    )


#: Modo de acceso de la sesion con la que el SELLADO lee el grafo. Es el valor
#: de `neo4j.READ_ACCESS`: en una transaccion de lectura el servidor rechaza
#: cualquier escritura, de modo que esta lectura no puede escribir aunque la
#: consulta lo intentara.
ACCESO_LECTURA = "READ"


def _driver_de_lectura():
    """El driver con el que el SELLADO observa el grafo (RC2-05, #301).

    Mismo camino de conexion que el APPLY (`_driver_factory`: la conexion que
    este despliegue declara para el visor), pero quien lo usa SOLO abre
    sesiones de LECTURA (`ACCESO_LECTURA`). El visor tiene hoy una unica
    identidad de Neo4j (deuda RC2-02-V, `deploy/README.md`); lo que impide la
    escritura en esta lectura es el modo de acceso de la sesion, que el
    servidor hace cumplir, no la cuenta. Se declara asi y no se presume mas.

    Es una funcion de modulo, y no un metodo, para que las pruebas que no
    traen grafo puedan poner un doble en su sitio (`grafo_doble.instalar`),
    igual que ya se hace con la observacion del worker.
    """
    from app.config import get_settings  # noqa: PLC0415
    import neo4j  # noqa: PLC0415

    ajustes = get_settings()
    limite = _limite_de_lectura()
    return neo4j.GraphDatabase.driver(
        ajustes.S9K_NEO4J_URI,
        auth=(ajustes.S9K_NEO4J_USER, ajustes.neo4j_password),
        # Ni la conexion ni la espera por una conexion libre pueden colgar el
        # sellado mas que la propia consulta.
        connection_timeout=limite,
        connection_acquisition_timeout=limite,
    )


def _limite_de_lectura() -> float:
    """Segundos que puede durar la lectura del sellado (#301).

    Es el limite de consulta que el visor YA declara para leer el grafo
    (`S9K_VIEWER_QUERY_TIMEOUT_SECONDS`, 10 s por defecto): no se inventa un
    segundo ajuste para la misma clase de lectura.
    """
    from app.config import get_settings  # noqa: PLC0415

    return float(get_settings().S9K_VIEWER_QUERY_TIMEOUT_SECONDS)


def _consulta_con_limite(texto: str, segundos: float):
    """La consulta con limite de TRANSACCION: si vence, el servidor la corta y
    el driver levanta, y el sellado falla cerrado (`SEAL_GRAPH_UNAVAILABLE`)."""
    from neo4j import Query  # noqa: PLC0415

    return Query(texto, timeout=segundos)


class _Motor:
    """Lo que el visor toma prestado del motor, con NOMBRE.

    Antes esto era una tupla y quien la consumia la desempaquetaba por
    posicion. Anadir un simbolo obligaba a tocar todos los llamantes y, peor,
    un desempaquetado mal alineado no falla: ata el nombre equivocado al
    objeto equivocado y el fallo aparece lejos.
    """

    __slots__ = (
        "review_plan", "cypher", "apply_v3", "ProvenanceBundle", "verify_effects",
        "OperatorRequest", "GraphWriter", "MODE_APPLY",
    )

    def __init__(self, **piezas):
        for nombre, valor in piezas.items():
            setattr(self, nombre, valor)


def _ahora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


#: Prefijo de la identidad con la que decide la politica de aceptacion
#: automatica (`knowledge_v3.aceptacion.SISTEMA`, `sistema/politica@<version>`).
#: Es una identidad RESERVADA: `ReviewService.record` rechaza que una persona
#: decida con ella (`RESERVED_REVIEWER`), asi que una aprobacion humana no
#: puede hacerse pasar por la politica ni al reves.
PREFIJO_IDENTIDAD_POLITICA = "sistema/politica@"


def es_identidad_de_politica(quien: Optional[str]) -> bool:
    return str(quien or "").startswith(PREFIJO_IDENTIDAD_POLITICA)


# ===========================================================================
# G-1 (H-14). DESHACER DESDE LA WEB LO QUE SE ANADIO DESDE LA WEB
# ---------------------------------------------------------------------------
# NO HAY UNA SEGUNDA REVERSION. La pieza que borra es la de la consola
# (`knowledge_v3.writer.cli_rollback.ejecutar_reversion`), con su MISMA
# autorizacion (`authorize`: las dos declaraciones del gate, operador con la
# forma del gate y registro de auditoria utilizable), su mismo filtro de ambito
# y su misma decision de desenlace por los hechos. El panel solo le da:
#
# * el documento que el writer emitio al aplicar, guardado con el plan;
# * el entorno del gate de ESTE juego (`entorno_del_gate`), como el apply;
# * un registro de auditoria: la cadena encadenada del almacen de revision;
# * la peticion de comprobar DEPENDIENTES antes de borrar (`dependientes`).
# ===========================================================================

#: Estados en los que hay algo escrito que se puede intentar deshacer.
ESTADOS_CON_ALGO_QUE_DESHACER = ("applied", "partial", "rollback_incomplete")

#: Desenlace de la reversion (`cli_rollback`) -> codigo de operador. CERRADO:
#: lo que no este aqui sale como `ROLLBACK_FAILED`, que no afirma de mas.
CODIGO_POR_DESENLACE = {
    "BLOCKED_DEPENDENTS": "ROLLBACK_BLOCKED_DEPENDENTS",
    "BLOCKED": "ROLLBACK_NOT_AUTHORIZED",
    "NO_OPERATOR": "ROLLBACK_NOT_AUTHORIZED",
    "NO_AUDIT": "ROLLBACK_AUDIT_UNAVAILABLE",
    "INCOMPLETE": "ROLLBACK_INCOMPLETE",
    "UNEXPECTED_RESIDUE": "ROLLBACK_RESIDUE",
    "ERROR": "ROLLBACK_FAILED",
}


def codigo_de_desenlace(acta: dict) -> str:
    """El codigo para la pantalla. Un fallo en el que NO se sabe cuanto se borro
    (`borrado_incierto`) no se puede llamar «no se pudo deshacer»: tiene el suyo."""
    if acta.get("ok"):
        return "PLAN_ROLLED_BACK"
    if acta.get("borrado_incierto"):
        return "ROLLBACK_UNCERTAIN"
    return CODIGO_POR_DESENLACE.get(str(acta.get("outcome") or ""), "ROLLBACK_FAILED")


def _modulo_de_reversion():
    """`knowledge_v3.writer.cli_rollback`, por el mismo puente que `_motor`."""
    with _PUENTE:
        raiz = Path(__file__).resolve().parents[3] / "data-engine" / "app"
        if raiz.is_dir() and str(raiz) not in sys.path:
            sys.path.insert(0, str(raiz))
    from knowledge_v3.writer import cli_rollback  # noqa: PLC0415

    return cli_rollback


def retirar_recortes_del_trabajo(workspace: str, job_id: Any) -> int:
    """G-1 + F-2: lo DESHECHO deja de necesitar los recortes de su trabajo.

    Por la pieza del motor (`knowledge_v3.recortes.retirar_recortes_del_trabajo`),
    sobre el MISMO almacen en el que la ingesta los dejo (`app.recortes.almacen`).
    Solo se llama tras una reversion LIMPIA. No cambia el desenlace: lo que ya se
    deshizo en el grafo esta deshecho; un recorte que no se pudo quitar se dice
    en el log y lo retira la purga de la siguiente ingesta del juego si ningun
    paquete lo cita.
    """
    if not job_id:
        return 0
    try:
        from app import recortes as recortes_del_visor  # noqa: PLC0415

        base = recortes_del_visor.almacen()
        if base is None:
            return 0
        with _PUENTE:
            raiz = Path(__file__).resolve().parents[3] / "data-engine" / "app"
            if raiz.is_dir() and str(raiz) not in sys.path:
                sys.path.insert(0, str(raiz))
        from knowledge_v3 import recortes as recortes_del_motor  # noqa: PLC0415

        return recortes_del_motor.retirar_recortes_del_trabajo(
            Path(base), workspace, str(job_id))
    except Exception as exc:  # noqa: BLE001 - lo deshecho ya esta deshecho
        log.warning("no se pudieron retirar los recortes del trabajo %s: %s",
                    job_id, type(exc).__name__)
        return 0


class _Latido:
    """Renueva el latido de una reserva (`applying` / `rolling_back`) desde un
    HILO APARTE mientras quien la tiene trabaja, tambien mientras espera a
    Neo4j (revision de #310). Es lo que distingue una operacion lenta pero viva
    de una huerfana: la liberacion mira el latido, no cuanto lleva.

    Se para al salir del `with`. Si la renovacion dice que la reserva ya no es
    suya (la liberaron), deja de latir: no resucita lo que otro tomo. Un almacen
    sin `renovar_latido` (dobles de prueba) no late.
    """

    def __init__(self, store, plan_id: str, *, token: Optional[str] = None,
                 cada_s: Optional[float] = None):
        self._renovar = getattr(store, "renovar_latido", None)
        self._plan_id = plan_id
        self._token = token
        self._cada = cada_s if cada_s is not None else float(
            getattr(store, "LATIDO_S", 10))
        self._parar = threading.Event()
        self._hilo: Optional[threading.Thread] = None

    def _bucle(self) -> None:
        while not self._parar.wait(self._cada):
            try:
                if not self._renovar(plan_id=self._plan_id, now=_ahora(),
                                     token=self._token):
                    log.warning("la reserva de %s ya no es de este proceso: deja "
                                "de latir", self._plan_id)
                    return
            except Exception:  # noqa: BLE001 - un latido perdido no tumba la operacion
                log.exception("no se pudo renovar el latido de %s", self._plan_id)

    def __enter__(self) -> "_Latido":
        if callable(self._renovar):
            self._hilo = threading.Thread(target=self._bucle, daemon=True,
                                          name=f"latido-{self._plan_id}")
            self._hilo.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._parar.set()
        if self._hilo is not None:
            self._hilo.join(5)


class _AuditoriaDelAlmacen:
    """Registro de auditoria del WRITER cuando revierte desde el panel.

    Cumple el contrato de sink que `cli_rollback.authorize` exige
    (`available()` y `append(record)`). Escribe en la cadena encadenada por
    hash del almacen de revision --la misma que lleva los eventos del plan--,
    no en un fichero aparte: la historia de un apply y de su reversion se lee
    en un solo sitio. Si el almacen no responde, `available()` es `False` y la
    reversion NO se ejecuta (`NO_AUDIT`).
    """

    def __init__(self, store, workspace: str):
        self.store = store
        self.workspace = workspace

    def available(self) -> bool:
        try:
            with self.store.connection() as conexion:
                conexion.execute("SELECT 1 FROM decision_audit LIMIT 1").fetchall()
            return True
        except Exception:  # noqa: BLE001 - sin almacen no hay rastro
            return False

    def append(self, record) -> None:
        self.store.append_audit_event(
            self.workspace, {"event": "WRITER_ROLLBACK", **record.to_dict()}
        )


def _documento_unico(cli_rollback, documentos: list):
    """Los documentos de un plan, como UN documento que se ejecuta de una vez.

    Un apply parcial reconciliado escribe dos veces; cada pasada documenta lo
    que escribio ella. Se deshace en orden INVERSO de escritura: lo ultimo
    escrito, primero. La identidad de la raiz (`apply_id`, `ownership_id`) es
    la misma en todos (el mismo plan), y se toma del ultimo.
    """
    piezas = [cli_rollback.document_from_dict(d) for d in documentos]
    unico = piezas[-1]
    for anterior in reversed(piezas[:-1]):
        unico.instructions.extend(anterior.instructions)
        unico.unrecoverable.extend(anterior.unrecoverable)
    return unico


def _nombres_del_plan(plan_json: str) -> tuple[dict, dict]:
    """Del plan sellado: `idempotency_key -> operacion` y `entity_id -> nombre`."""
    try:
        documento = json.loads(plan_json or "{}")
    except (TypeError, ValueError):
        return {}, {}
    por_clave: dict = {}
    nombres: dict = {}
    for op in documento.get("mutation_operations") or ():
        if not isinstance(op, dict):
            continue
        if op.get("idempotency_key"):
            por_clave[str(op["idempotency_key"])] = op
        if op.get("operation_type") == "CREATE_ENTITY" and op.get("target_entity_id"):
            nombre = (op.get("payload") or {}).get("name")
            nombres[str(op["target_entity_id"])] = str(nombre or op["target_entity_id"])
    return por_clave, nombres


def contenido_de_reversion(fila: dict) -> Optional[dict]:
    """QUE se deshara, en lenguaje de producto. `None` si no consta el documento.

    Se lee del documento guardado (lo que el writer DIJO haber escrito) y se
    nombra con el plan sellado (lo que se reviso). Sin identidades internas
    del servidor: entidades por su nombre, hechos y relaciones por sus
    extremos y su predicado.
    """
    from app.services.v3_review_store import SQLiteReviewStore  # noqa: PLC0415

    documentos = SQLiteReviewStore.documentos_de_reversion(fila)
    if not documentos:
        return None
    por_clave, nombres = _nombres_del_plan(fila.get("plan_json") or "")

    def _nombre(entity_id) -> str:
        return nombres.get(str(entity_id), str(entity_id or "?"))

    entidades, hechos, relaciones = [], [], []
    restauraciones = procedencias = no_reversibles = 0
    for documento in reversed(documentos):
        no_reversibles += len(documento.get("unrecoverable") or ())
        for ins in documento.get("instructions") or ():
            accion = ins.get("action")
            detalle = ins.get("detail") or {}
            op = por_clave.get(str(detalle.get("idempotency_key") or "")) or {}
            payload = op.get("payload") or {}
            if accion == "DELETE_NODE" and detalle.get("label") == "V3Entity":
                entidad = detalle.get("created_id") or ins.get("target_id")
                entidades.append({
                    "nombre": _nombre(entidad),
                    "tipo": payload.get("entity_type"),
                })
            elif accion == "DELETE_NODE":
                hechos.append({
                    "sujeto": _nombre(payload.get("subject_entity_id")),
                    "predicado": payload.get("predicate"),
                    "objeto": _nombre(payload.get("object_entity_id")),
                })
            elif accion == "DELETE_RELATIONSHIP":
                relaciones.append({
                    "sujeto": _nombre(detalle.get("subject")),
                    "predicado": detalle.get("predicate"),
                    "objeto": _nombre(detalle.get("object")),
                })
            elif accion == "RESTORE_PROPERTIES":
                restauraciones += 1
            elif accion == "PURGE_PROVENANCE":
                procedencias += 1
    return {
        "entidades": entidades,
        "hechos": hechos,
        "relaciones": relaciones,
        "restauraciones": restauraciones,
        "procedencias": procedencias,
        "no_reversibles": no_reversibles,
    }


def _dependiente_para_pantalla(d: dict, nombres: dict) -> dict:
    def _n(x):
        return nombres.get(str(x), str(x or "?"))
    if d.get("clase") == "afirmacion":
        return {"clase": "afirmacion", "entidad": _n(d.get("entidad")),
                "sujeto": _n(d.get("sujeto")), "predicado": d.get("predicado"),
                "objeto": _n(d.get("objeto"))}
    saliente = bool(d.get("saliente"))
    otro = d.get("nombre_otro") or _n(d.get("otro"))
    return {"clase": "relacion", "entidad": _n(d.get("entidad")),
            "sujeto": _n(d.get("entidad")) if saliente else otro,
            "predicado": d.get("predicado"),
            "objeto": otro if saliente else _n(d.get("entidad"))}


def resumen_de_reversion(fila) -> Optional[dict]:
    """El ULTIMO intento de deshacer, para la pantalla. `None` si no hubo."""
    try:
        crudo = fila["rollback_outcome_json"]
    except (KeyError, IndexError, TypeError):
        return None
    if not crudo:
        return None
    try:
        acta = json.loads(crudo)
    except (TypeError, ValueError):
        return None
    if not isinstance(acta, dict):
        return None
    hechos = acta.get("hechos") or {}
    ok = bool(acta.get("ok"))
    _, nombres = _nombres_del_plan(fila.get("plan_json") or "") if hasattr(fila, "get") else ({}, {})
    incierto = bool(acta.get("borrado_incierto"))
    return {
        "ok": ok,
        "code": codigo_de_desenlace(acta),
        # No se sabe cuanto se borro: la pantalla no puede decir «nada».
        "incierto": incierto,
        "borrados_nodos": int(hechos.get("deleted_nodes") or 0),
        "borradas_relaciones": int(hechos.get("deleted_relationships") or 0),
        "borradas_marcas": int(hechos.get("deleted_marks") or 0),
        "residuos": int(hechos.get("residues") or 0),
        "no_reconstruibles": int(hechos.get("not_reconstructible") or 0),
        "conservados": int(hechos.get("retained") or 0),
        "llego_a_borrar": acta.get("report") is not None,
        "dependientes": [
            _dependiente_para_pantalla(d, nombres)
            for d in (acta.get("dependents") or ()) if isinstance(d, dict)
        ],
    }


class ReviewApplyService:
    """Sella y aplica el plan de UNA corrida. Una instancia, un almacén."""

    def __init__(self, review: Optional[ReviewService] = None) -> None:
        self.review = review or ReviewService()

    @property
    def store(self):
        """El almacen de decisiones, o `ApplyError("REVIEW_STORE_UNAVAILABLE")`.

        C1 (D9 de la revision independiente): con la ruta declarada ausente,
        invalida o sin permisos, `ReviewService.store` levanta
        `DecisionStoreUnavailable` (una `ReviewError`). Sin traducirla aqui,
        sellar, aplicar y aprobar altas acababan en el `except Exception` del
        router como `APPLY_FAILED` --«no ha terminado correctamente»-- y el
        operador no sabia que lo que falta es el ALMACEN. El codigo estable
        nombra la causa; el detalle (sin ruta) va al log.
        """
        try:
            return self.review.store
        except ReviewError as exc:
            raise ApplyError("REVIEW_STORE_UNAVAILABLE", str(exc)) from exc

    # -- lectura -----------------------------------------------------------

    def _aprobadas(self, workspace: str, job_id: str,
                   autores: Optional[dict] = None) -> tuple[list, dict, int, list]:
        """Propuestas de ESTA corrida con decisión humana activa `APPROVE`.

        Devuelve ADEMÁS las `decision_id` activas del workspace DERIVADAS DE LA
        MISMA LECTURA (B1). No es un extra de comodidad: es lo único que hace
        cierta la garantía. Volver a leerlas después, en otra conexión, hacía
        que la guarda del sellado comparase la segunda lectura contra la
        tercera y NUNCA la primera contra la tercera — y un cambio de decisión
        en esa ventana quedaba invisible.

        `load_proposals` LEVANTA ante almacén ausente o ilegible (Corte 4). Se
        llama desde aquí, así que este consumidor lo cubre: la excepción se
        traduce a un código estable y NO se degrada a «no hay nada aprobado»,
        que es justo la confusión que aquel corte cerró.

        INCLUYE LO QUE EL MOTOR ACEPTO (`accepted_items`): solo entra en el plan
        si tiene una decision activa `APPROVE` --la de la politica de
        aceptacion automatica--, y mientras no la tiene NO cuenta como
        pendiente de revision, porque no lo es. `autores`, si se pasa, se
        rellena con `proposal_id -> reviewer` de las aprobadas: el sellado lo
        necesita para no llamar humana a una aprobacion de la politica.
        """
        try:
            todas = load_proposals(self.review.proposals_dir, incluir_aceptadas=True)
        except ReviewError as exc:
            raise ApplyError("REVIEW_STORE_UNAVAILABLE", str(exc)) from exc
        # UNA SOLA LECTURA. De aquí salen las dos cosas.
        registros = self.store.decisions()
        esperadas = active_decision_ids(registros, workspace)
        activas = _active_decisions(registros)
        de_la_corrida = [
            p for p in todas
            if p.get("workspace") == workspace and job_id in (p.get("package_runs") or ())
        ]
        aprobadas: list = []
        decision_ids: dict = {}
        pendientes = 0
        for propuesta in de_la_corrida:
            identificador = _proposal_id(propuesta)
            decision = activas.get(identificador)
            if decision is None:
                if (propuesta.get("engine_decision") or {}).get("decision") != "ACCEPT":
                    pendientes += 1
                continue
            if decision.get("human_decision") == "APPROVE":
                aprobadas.append(propuesta)
                decision_ids[identificador] = str(decision.get("decision_id") or "")
                if autores is not None:
                    autores[identificador] = str(decision.get("reviewer") or "")
        return aprobadas, decision_ids, pendientes, esperadas

    def _propuesta_con_contexto(self, workspace: str, job_id: str) -> Optional[dict]:
        """Una propuesta de la corrida que trae su contexto (C8), o `None`.

        El contexto (`plan_context`) es del SOBRE de la corrida y lo llevan
        todas sus propuestas: se toma el de la primera por `proposal_id`.
        """
        try:
            todas = load_proposals(self.review.proposals_dir, incluir_aceptadas=True)
        except ReviewError as exc:
            raise ApplyError("REVIEW_STORE_UNAVAILABLE", str(exc)) from exc
        for propuesta in sorted(todas, key=lambda p: str(p.get("proposal_id") or "")):
            if propuesta.get("workspace") != workspace:
                continue
            if job_id not in (propuesta.get("package_runs") or ()):
                continue
            bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id)
            if isinstance(bloque, dict) and bloque.get("snapshot_id"):
                return propuesta
        return None

    # -- altas de entidad --------------------------------------------------

    def altas(self, *, workspace: str, job_id: str, scope=None) -> tuple:
        """Las altas de entidad de ESTA corrida, con su estado de aprobacion.

        DE DONDE SALEN, Y POR QUE NO SE DEDUCEN AQUI
        --------------------------------------------
        Del bloque `entity_altas` del SOBRE del paquete, que la corrida
        escribio llamando a `entity_decisions.reconcile` -- la definicion
        canonica de "esto es un alta". Este servicio no vuelve a decidir si
        una entidad existe o no: no tiene grafo delante, y decidirlo aqui
        seria una segunda respuesta a una pregunta que ya se contesto con el
        snapshot en la mano.

        AUSENCIA != CERO. Una corrida ANTERIOR a este corte no publico el
        bloque; sus propuestas no aportan ninguna alta y la pantalla lo dice
        como "esta ingesta no dejo constancia", no como "no hay ninguna". Eso
        se distingue con `declarado`, que es `False` cuando ninguna propuesta
        de la corrida trae el bloque.

        EL AMBITO SE APLICA ANTES DE COMPONER NADA. Las propuestas se filtran
        con el mismo `VisibilityScope` que la cola de revision, asi que ni las
        altas ni sus fragmentos pueden salir de una propuesta que esta persona
        no puede ver. El backend no envia lo que la politica oculta: no hay un
        filtro de pantalla que se pueda saltar.
        """
        from app.authz.scope import UNRESTRICTED  # noqa: PLC0415

        try:
            # Con lo que el motor acepto: una corrida cuyo paquete solo trae
            # aceptadas tambien declara sus altas y lo que vio en el grafo.
            todas = load_proposals(self.review.proposals_dir, incluir_aceptadas=True)
        except ReviewError as exc:
            raise ApplyError("REVIEW_STORE_UNAVAILABLE", str(exc)) from exc
        permitido = (scope or UNRESTRICTED).partida_only()
        de_la_corrida = [
            p for p in todas
            if p.get("workspace") == workspace
            and job_id in (p.get("package_runs") or ())
            and permitido.allows(p)
        ]
        declaradas: dict = {}
        declarado = False
        for propuesta in de_la_corrida:
            bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id) or {}
            crudo = bloque.get(ALTAS_KEY)
            if not isinstance(crudo, dict):
                continue
            declarado = True
            for entity_id, cuerpo in crudo.items():
                if isinstance(cuerpo, dict):
                    declaradas.setdefault(str(entity_id), cuerpo)
        # LAS EVIDENCIAS, POR ENTIDAD. Solo el fragmento soportante de cada
        # propuesta que la nombra: ni el episodio entero ni la fuente.
        evidencias: dict = {}
        for propuesta in de_la_corrida:
            resolucion = propuesta.get("resolution") or {}
            cuerpo = propuesta.get("proposal") or {}
            literal = str((propuesta.get("evidence") or {}).get("literal_text") or "")
            if not literal:
                continue
            for campo in ("subject", "object"):
                entity_id = str(resolucion.get(campo) or cuerpo.get(campo) or "")
                if entity_id and entity_id in declaradas:
                    evidencias.setdefault(entity_id, []).append({
                        "texto": literal,
                        "predicado": str(cuerpo.get("predicate") or "UNKNOWN"),
                        "papel": campo,
                    })
        aprobadas = {
            fila["entity_id"]: fila
            for fila in self.store.entity_altas_aprobadas(
                workspace=workspace, job_id=job_id)
        }
        omitidas = self._omitidas_del_ultimo_plan(workspace, job_id)
        # RC2-05 (#301). Lo que el ultimo plan VIO ya en el conocimiento y los
        # enlaces con entidad existente aprobados en esta ingesta.
        vistas = {
            str(e["entity_id"]): e for e in self._existentes_del_ultimo_plan(
                workspace, job_id)
        }
        enlaces = self._enlaces_aprobados(workspace, job_id)
        salida = []
        for entity_id in sorted(declaradas):
            cuerpo = declaradas[entity_id]
            fila = aprobadas.get(entity_id)
            vista = vistas.get(entity_id)
            salida.append(AltaDeEntidad(
                entity_id=entity_id,
                nombre=cuerpo.get("name") or None,
                entity_type=(
                    (fila or {}).get("entity_type") or cuerpo.get("entity_type") or None
                ),
                aliases=tuple(cuerpo.get("aliases") or ()),
                motivos=tuple(str(m) for m in (cuerpo.get("reason_codes") or ())),
                evidencias=tuple(evidencias.get(entity_id) or ()),
                aprobada=fila is not None,
                aprobada_por=(fila or {}).get("approved_by"),
                aprobada_en=(fila or {}).get("approved_at"),
                omitida=omitidas.get(entity_id),
                en_el_conocimiento=(
                    None if vista is None
                    else "esta_ingesta" if vista.get("origin") == ORIGEN_ESTA_INGESTA
                    else "otra"
                ),
                enlace_aprobado=entity_id in enlaces,
            ))
        return tuple(salida), declarado

    def _existentes_del_ultimo_plan(self, workspace: str, job_id: str) -> list:
        """Lo que el ULTIMO plan preparado vio ya en el grafo. `[]` si no consta.

        Se lee de la fila del plan, como las omisiones, y no se vuelve a mirar
        el grafo al pintar: la pantalla dice lo que el sellado vio, que es lo
        que decidio el plan. Un almacen anterior a este corte no tiene la
        columna: AUSENCIA DE CONSTANCIA, no «no habia ninguna».
        """
        try:
            fila = self.store.last_plan(workspace=workspace, job_id=job_id)
        except Exception:  # noqa: BLE001 - la pantalla no se cae por esto
            return []
        if not fila:
            return []
        try:
            crudo = fila["existing_entities_json"]
        except (KeyError, IndexError):  # pragma: no cover - almacen antiguo
            return []
        try:
            entradas = json.loads(crudo) if crudo else []
        except (TypeError, ValueError):  # pragma: no cover - fila corrupta
            return []
        return [e for e in entradas if isinstance(e, dict) and e.get("entity_id")] \
            if isinstance(entradas, list) else []

    def _enlaces_aprobados(self, workspace: str, job_id: str) -> set:
        return {
            str(f["entity_id"]) for f in self.store.entity_enlaces_aprobados(
                workspace=workspace, job_id=job_id)
        }

    def existentes(self, *, workspace: str, job_id: str, scope=None) -> tuple:
        """Las entidades que esta ingesta nombra y que YA estan en el conocimiento.

        RC2-05 (#301). Salen de lo que el ULTIMO plan preparado vio al leer el
        grafo, y solo las que nombra alguna propuesta de esta ingesta que
        quien mira PUEDE ver (mismo `VisibilityScope` que la cola y las
        altas): la lista no revela entidades de propuestas ocultas. Cada una
        dice de donde viene (`esta_ingesta` / `otra`), si ya se aprobo usarla
        y si se puede aprobar ahora (`enlazable`: de otro origen y sin
        aprobar). Esa ultima es la condicion EXACTA que `aprobar_enlace`
        comprueba en el servidor.
        """
        from app.authz.scope import UNRESTRICTED  # noqa: PLC0415

        try:
            # Con lo que el motor acepto: una corrida cuyo paquete solo trae
            # aceptadas tambien declara sus altas y lo que vio en el grafo.
            todas = load_proposals(self.review.proposals_dir, incluir_aceptadas=True)
        except ReviewError as exc:
            raise ApplyError("REVIEW_STORE_UNAVAILABLE", str(exc)) from exc
        permitido = (scope or UNRESTRICTED).partida_only()
        nombres: dict = {}
        for propuesta in todas:
            if not (
                propuesta.get("workspace") == workspace
                and job_id in (propuesta.get("package_runs") or ())
                and permitido.allows(propuesta)
            ):
                continue
            bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id) or {}
            declaradas = bloque.get(ALTAS_KEY) if isinstance(bloque.get(ALTAS_KEY), dict) else {}
            for entity_id, cuerpo in declaradas.items():
                if isinstance(cuerpo, dict):
                    nombres.setdefault(str(entity_id), _nombre_de_extremo(entity_id, declaradas))
            resolucion = propuesta.get("resolution") or {}
            cuerpo = propuesta.get("proposal") or {}
            for campo in ("subject", "object"):
                entity_id = str(resolucion.get(campo) or cuerpo.get(campo) or "")
                if entity_id:
                    nombres.setdefault(entity_id, _nombre_de_extremo(entity_id, declaradas))
        enlaces = self._enlaces_aprobados(workspace, job_id)
        salida = []
        for vista in self._existentes_del_ultimo_plan(workspace, job_id):
            entity_id = str(vista["entity_id"])
            if entity_id not in nombres:
                continue
            otra = vista.get("origin") != ORIGEN_ESTA_INGESTA
            salida.append({
                "entity_id": entity_id,
                "nombre": nombres[entity_id],
                "origen": "otra" if otra else "esta_ingesta",
                "enlace_aprobado": entity_id in enlaces,
                "enlazable": otra and entity_id not in enlaces,
            })
        return tuple(sorted(salida, key=lambda e: e["entity_id"]))

    def aprobar_enlace(
        self, *, workspace: str, job_id: str, entity_id: str, quien: str, scope=None,
    ) -> dict:
        """Aprueba usar UNA entidad que ya existe, por su id (RC2-05, #301).

        LA DECISION DE CONSENTIMIENTO, explicita y aparte. Aprobar en esta
        ingesta el alta de una entidad nueva NO autoriza a colgar sus
        relaciones de un nodo que creo OTRA ingesta: eso se aprueba aqui, una
        entidad cada vez.

        LO QUE SE COMPRUEBA EN EL SERVIDOR: que se dijo cual
        (`ENLACE_NO_SELECCIONADO`) y que es una de las que `existentes`
        ofrece como enlazables a ESTE llamante (`ENLACE_DESCONOCIDO`): vista
        en el conocimiento por el ultimo plan preparado, de otro origen, y
        nombrada por una propuesta de esta ingesta que esta persona puede
        ver. Un id inventado, de otra ingesta o de otro ambito sale con el
        mismo codigo: la accion no dice si algo existe fuera de su alcance.
        """
        entity_id = (entity_id or "").strip()
        if not entity_id:
            raise ApplyError("ENLACE_NO_SELECCIONADO")
        candidatas = self.existentes(workspace=workspace, job_id=job_id, scope=scope)
        elegida = next(
            (e for e in candidatas if e["entity_id"] == entity_id
             and e["origen"] == "otra"),
            None,
        )
        if elegida is None:
            raise ApplyError("ENLACE_DESCONOCIDO")
        try:
            hecho = self.store.approve_entity_link(
                workspace=workspace, job_id=job_id, entity_id=entity_id,
                approved_by=quien, approved_at=_ahora(),
            )
        except AuditChainBroken as exc:
            raise ApplyError("AUDIT_CHAIN_BROKEN", str(exc)) from exc
        return {"nuevo": bool(hecho.get("nuevo")),
                "planes_invalidados": int(hecho.get("planes_invalidados") or 0)}

    def _omitidas_del_ultimo_plan(self, workspace: str, job_id: str) -> dict:
        """`entity_id -> frase` de lo que el ULTIMO plan de la corrida dejo fuera.

        Se lee de la fila del plan, donde el sellado lo guardo, y NO se
        recalcula: el motivo se decidio con las propuestas y las aprobaciones
        de aquel instante. Recalcularlo ahora podria dar otro motivo --o
        ninguno-- sobre un almacen que ha cambiado, y la pantalla estaria
        afirmando de un plan viejo algo que el plan viejo no dice.

        Un almacen anterior a este corte no tiene la columna, o la tiene a
        `NULL`: eso es AUSENCIA DE CONSTANCIA, no "no se omitio nada", y por
        eso el diccionario sale vacio y la pantalla no afirma nada sobre esas
        altas en vez de declararlas completas.
        """
        try:
            fila = self.store.last_plan(workspace=workspace, job_id=job_id)
        except Exception:  # noqa: BLE001 - la pantalla no se cae por esto
            return {}
        if not fila:
            return {}
        try:
            crudo = fila["altas_omitidas_json"]
        except (KeyError, IndexError):  # pragma: no cover - almacen antiguo
            return {}
        if not crudo:
            return {}
        try:
            filas = json.loads(crudo)
        except (TypeError, ValueError):  # pragma: no cover - fila corrupta
            return {}
        salida: dict = {}
        for entrada in filas if isinstance(filas, list) else ():
            if not isinstance(entrada, dict):
                continue
            entity_id = str(entrada.get("entity_id") or "")
            if entity_id:
                salida[entity_id] = motivo_de_omision(entrada.get("code"))
        return salida

    def aprobar_alta(
        self, *, workspace: str, job_id: str, entity_id: str,
        entity_type: str, quien: str, scope=None,
    ) -> dict:
        """Aprueba UNA alta, por su id. La frontera se cruza aqui y solo aqui.

        LO QUE SE COMPRUEBA EN EL SERVIDOR, EN ESTE ORDEN:

        * que se haya dicho CUAL (`ALTA_NO_SELECCIONADA`);
        * que ese id sea un alta DECLARADA POR ESTA CORRIDA y VISIBLE en este
          ambito (`ALTA_DESCONOCIDA`). Aqui mueren de golpe el id inventado,
          el de otra corrida y el de otro workspace: la lista contra la que se
          compara es la de la corrida, y la corrida ya vino acotada por el
          ambito del llamante.
        * que haya un tipo, declarado por la corrida o por quien aprueba
          (`ALTA_SIN_TIPO`). No se elige uno plausible.

        NO comprueba si ya estaba aprobada: eso lo resuelve la base, que es
        idempotente por clave primaria. Comprobarlo aqui seria una carrera.
        """
        entity_id = (entity_id or "").strip()
        if not entity_id:
            raise ApplyError("ALTA_NO_SELECCIONADA")
        pendientes, _ = self.altas(workspace=workspace, job_id=job_id, scope=scope)
        elegida = next((a for a in pendientes if a.entity_id == entity_id), None)
        if elegida is None:
            raise ApplyError("ALTA_DESCONOCIDA")
        tipo = (entity_type or "").strip() or elegida.entity_type
        if not tipo:
            raise ApplyError("ALTA_SIN_TIPO")
        try:
            hecho = self.store.approve_entity_alta(
                workspace=workspace, job_id=job_id, entity_id=entity_id,
                entity_type=tipo, approved_by=quien, approved_at=_ahora(),
            )
        except AuditChainBroken as exc:
            raise ApplyError("AUDIT_CHAIN_BROKEN", str(exc)) from exc
        return {"nuevo": bool(hecho.get("nuevo")),
                "planes_invalidados": int(hecho.get("planes_invalidados") or 0)}

    def estado(self, *, workspace: str, job_id: str, scope=None) -> EstadoDelPlan:
        """El estado de la corrida, para pintar la pantalla. Nunca sella nada."""
        habilitado = self._habilitado(workspace)
        try:
            aprobadas, decision_ids, pendientes, _ = self._aprobadas(workspace, job_id)
        except ApplyError as exc:
            return EstadoDelPlan(estado="no_disponible", habilitado=habilitado,
                                 avisos=(exc.code,))
        ultimo = self.store.last_plan(workspace=workspace, job_id=job_id)
        if ultimo is None:
            return EstadoDelPlan(
                estado="sin_plan", aprobadas=len(aprobadas), pendientes=pendientes,
                habilitado=habilitado,
            )
        try:
            documento = json.loads(ultimo["plan_json"])
            operaciones = len(documento.get("mutation_operations") or [])
        except (TypeError, ValueError):  # pragma: no cover - fila corrupta
            operaciones = 0
        estado = ultimo["state"]
        # LO ESCRITO SE LEE DE LO QUE EL WRITER DIJO, NO DEL PLAN (B2).
        # Derivarlo de `len(mutation_operations)` no distingue un apply hecho
        # de uno abortado: una fila marcada y un proceso muerto producían
        # «1 afirmación añadida» con el grafo vacío.
        escritas = (
            ultimo["applied_operations"] if estado in ("applied", "partial") else None
        )
        try:
            notas = tuple(json.loads(ultimo["apply_notes_json"] or "[]"))
        except (TypeError, ValueError):  # pragma: no cover - fila corrupta
            notas = ()
        # LA IDENTIDAD DURABLE DE LA EJECUCION, SI LA HAY (Corte 3).
        #
        # Se lee de la MISMA fila y en la MISMA lectura que el estado y el
        # recuento: pedirla aparte abriria una ventana en la que la pantalla
        # contara un desenlace y enlazara otro.
        #
        # La FORMA se comprueba, no se presume, con `es_apply_id` —la misma
        # definicion que la pantalla de resultado usa para decidir si mira
        # siquiera en la base—. Una fila con basura en esa columna produce
        # `None`, o sea AUSENCIA declarada, y nunca un enlace a un
        # identificador que no existe.
        #
        # Y SOLO EN LOS ESTADOS EN LOS QUE SE ESCRIBIO.
        #
        # RECTIFICACION MEDIDA, Y CON LA MEDICION DELANTE. Una version anterior
        # de este comentario decia que la guarda era redundante «porque
        # `claim_for_apply` no estampa la identidad, asi que en `applying` la
        # columna esta a NULL». ESE RAZONAMIENTO ERA FALSO, y era falso de la
        # manera peligrosa: habria justificado borrar la linea. `claim_for_apply`
        # toma desde `sealed` Y desde `partial` --la reconciliacion de un apply
        # incompleto-- y en `partial` la columna YA la estampo
        # `record_apply_result`. Medido contra el almacen real:
        #
        #   tras un apply PARCIAL     state='partial'   apply_id='apply:bbbb...'
        #   re-reserva                claimed=True
        #   EN VUELO tras re-reserva  state='applying'  apply_id='apply:bbbb...'
        #
        # O sea: hay DOS caminos hasta `applying` y solo uno deja la columna
        # vacia.
        #
        # QUE APORTA ENTONCES ESTA LINEA, medido por ablacion sobre el HTML
        # (`_camino_al_resultado` lleva la MISMA regla de estado):
        #
        #   guardas RETIRADAS   sealed->applying   partial->re-reserva
        #   -----------------   ----------------   -------------------
        #   ninguna             []                 []
        #   solo ESTA           []                 []
        #   solo la del router  sin_identidad      sin_identidad
        #   LAS DOS             sin_identidad      DISPONIBLE
        #
        # LEER EL ENCABEZADO DESPACIO: cada fila dice que se QUITA, no que se
        # pone. La primera fila es el codigo tal como esta hoy. Rotulado asi
        # porque el encabezado escueto («guardas fuera») ya se leyo del reves
        # una vez, y entonces la ultima fila parece una contradiccion.
        #
        # CONCLUSION HONESTA, que no es ninguna de las dos que se dijeron:
        #
        #   * Las dos bastan por separado PARA IMPEDIR «disponible», y solo
        #     para eso. La unica celda que produce ese falso es la de abajo a
        #     la derecha, y a ella se llega solo por el parcial reintentado.
        #   * NO SON INTERCAMBIABLES. Retirar la del ROUTER si es observable:
        #     `[]` -> `sin_identidad`, o sea la pantalla pasaria a afirmar «se
        #     escribio y no consta con que identidad» sobre un plan EN VUELO.
        #     Es falso para el operador aunque no sea la contradiccion gorda.
        #   * ESTA, la del motor, es la unica cuya retirada es plenamente
        #     inobservable hoy. Se conserva como defensa en profundidad
        #     DELIBERADA, no como codigo muerto.
        #
        # La suite cubre los dos caminos.
        # N8. LA CAUSA EFECTIVA. Un conflicto de «lo que ya existe» deja de ser la
        # causa en cuanto el revisor cambia una decision de las que sostenian ese
        # plan: preparar de nuevo ya no repite lo mismo. Hasta entonces se dice
        # CUAL relacion lo provoco (si consta).
        causa = (
            causa_de_superseded(ultimo)
            if estado == self.store.ESTADO_SUPERSEDIDO else None
        )
        conflicto = None
        if causa in CAUSAS_DE_CONFLICTO:
            if decisiones_cambiaron(ultimo, decision_ids):
                causa = "PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO"
            else:
                culpable = _proposal_id_en_conflicto(ultimo)
                for p in aprobadas:
                    if culpable and str(p.get("proposal_id")) == culpable:
                        conflicto = describir_propuesta(p, job_id)
                        break
        bruto = ultimo["apply_id"] if estado in ("applied", "partial") else None
        identidad = bruto if es_apply_id(bruto) else None
        # G-1. Lo que se puede DESHACER, y lo que paso la ultima vez que se
        # intento. La identidad sale de la misma fila y con la misma forma
        # comprobada; solo en los estados en los que hay algo escrito.
        reversible = ultimo["apply_id"] if estado in ESTADOS_CON_ALGO_QUE_DESHACER else None
        # RC2-05 (#301). ¿Hay algo APROBADO que el plan aplicado no tenia en
        # cuenta? Solo cuenta lo NUEVO (una decision, un alta o un enlace que
        # no estaba entre los insumos del sellado): rechazar despues algo ya
        # aplicado no se deshace preparando de nuevo y no se ofrece como si.
        enlaces = self._enlaces_aprobados(workspace, job_id)
        ampliable = estado == self.store.ESTADO_APLICADO and _hay_novedades(
            ultimo,
            decisiones=set(decision_ids.values()),
            altas={str(f["entity_id"]) for f in self.store.entity_altas_aprobadas(
                workspace=workspace, job_id=job_id)},
            enlaces=enlaces,
        )
        # ACOTADO POR AMBITO, con la MISMA lista que la pantalla de entidades
        # nuevas (`existentes`): el recuento no puede contar entidades que esa
        # pantalla no le ensena a quien mira.
        try:
            pendientes_de_enlace = sum(
                1 for e in self.existentes(workspace=workspace, job_id=job_id, scope=scope)
                if e["enlazable"]
            )
        except Exception:  # noqa: BLE001 - un recuento no tumba la pantalla
            log.warning("no se pudo contar las entidades pendientes de enlace")
            pendientes_de_enlace = 0
        return EstadoDelPlan(
            apply_id_reversion=reversible if es_apply_id(reversible) else None,
            reversion=resumen_de_reversion(ultimo),
            ampliable=ampliable,
            pendientes_de_enlace=pendientes_de_enlace,
            apply_id=identidad,
            estado=estado,
            aprobadas=len(aprobadas),
            pendientes=pendientes,
            en_el_plan=operaciones,
            afirmaciones_escritas=escritas,
            habilitado=habilitado,
            avisos=notas,
            # LA CAUSA DEL `superseded`, EN EL GET Y NO SOLO EN EL POST.
            # Se deriva de la MISMA fila que el estado --misma lectura-- y con
            # la MISMA funcion que el segundo intento. En cualquier otro estado
            # es `None`: no hay causa de algo que no ha pasado.
            causa_superseded=causa,
            conflicto=conflicto,
            relaciones_no_proyectadas=(
                _proyecciones_omitidas_de(ultimo)
                if estado in ("sealed", "applied", "partial") else ()
            ),
        )

    def _habilitado(self, workspace: str) -> bool:
        """¿Está este despliegue autorizado a escribir en el grafo?

        Se lee la MISMA declaración que el gate del writer exige, no una
        variable propia: una segunda declaración podría decir «sí» mientras el
        gate dice «no», y el operador vería un botón que nunca funciona.
        """
        return permiso_de_aplicar(workspace).habilitado

    # -- sellado -----------------------------------------------------------

    def sellar(self, *, workspace: str, job_id: str) -> dict:
        """Sella el plan de la corrida desde propuestas + decisiones persistidas.

        No se ejecuta ni un paso del pipeline. Lo único que entra es lo que ya
        está guardado.
        """
        motor = _motor()
        review_plan_mod = motor.review_plan
        autores: dict = {}
        aprobadas, decision_ids, _, esperadas = self._aprobadas(workspace, job_id, autores)
        # LAS QUE APROBO LA POLITICA, por su identidad de sistema. Se dicen en
        # el plan como tales (`POLICY_AUTO_APPROVED`), no como humanas.
        por_politica = sorted(
            pid for pid, quien in autores.items() if es_identidad_de_politica(quien))
        # C8. LAS ENTIDADES SIN RELACION que la politica aprobo: entran con su
        # propia decision aunque ninguna propuesta aprobada las nombre. El
        # contexto de la corrida lo aporta cualquiera de sus propuestas.
        sueltas = sorted(
            str(fila["entity_id"])
            for fila in self.store.entity_altas_aprobadas(workspace=workspace, job_id=job_id)
            if es_identidad_de_politica(fila.get("approved_by")))
        portadora = self._propuesta_con_contexto(workspace, job_id) if sueltas else None
        bloque_corrida = (
            (portadora.get("plan_context_by_run") or {}).get(job_id) if portadora else None)
        if not aprobadas and not (sueltas and bloque_corrida):
            raise ApplyError("NO_APPROVED_PROPOSALS")
        # RC2-05 (#301). EL BUCLE, CERRADO TAMBIEN EN EL SERVIDOR. Si el ultimo
        # intento choco con una entidad que el sellado no ve y ninguna decision
        # del plan ha cambiado, preparar de nuevo daria el mismo plan y el mismo
        # aborto: no se sella. No basta con no pintar el boton.
        anterior = self.store.last_plan(workspace=workspace, job_id=job_id)
        if (
            anterior
            and anterior["state"] == self.store.ESTADO_SUPERSEDIDO
            and causa_de_superseded(anterior) == CAUSA_QUE_BLOQUEA
            and not decisiones_cambiaron(anterior, decision_ids)
        ):
            raise ApplyError(CAUSA_QUE_BLOQUEA)
        ahora = _ahora()
        altas_aprobadas = [
            {"entity_id": fila["entity_id"], "entity_type": fila["entity_type"]}
            for fila in self.store.entity_altas_aprobadas(
                workspace=workspace, job_id=job_id)
        ]
        # RC2-05 (#301). LA TERCERA DECISION (enlaces con entidad existente) y
        # los planes de ESTA corrida, por los que se reconoce lo que ella misma
        # ya escribio en el grafo.
        enlaces = sorted(self._enlaces_aprobados(workspace, job_id))
        propios = self.store.plan_hashes(workspace=workspace, job_id=job_id)
        # UNA LECTURA DEL GRAFO POR SELLADO, de solo lectura y acotada al
        # ambito del plan. Si no contesta, NO se sella (`SEAL_GRAPH_UNAVAILABLE`).
        # M-1: el juego de la lectura es el de ESTA corrida (`workspace`, el
        # que `_accion` saco del trabajo y que N-4 acaba de admitir), nunca el
        # juego por defecto ni el activo de quien pulsa.
        observadas = self._observar(
            motor,
            review_plan_mod.observation_request(
                aprobadas, job_id, altas_aprobadas, run_context=bloque_corrida),
            juego=workspace,
        )
        try:
            construido = review_plan_mod.seal_review_plan(
                workspace=workspace,
                job_id=job_id,
                revision=self._siguiente_revision(workspace, job_id),
                approved=aprobadas,
                decision_ids=decision_ids,
                now=ahora,
                # LA SEGUNDA DECISION, DESDE SU AUTORIDAD. No se leen del
                # sobre las altas "que hubiera": se leen las que una persona
                # aprobo, en la misma base que sostiene las decisiones de
                # propuesta. El sobre solo declara candidatas.
                approved_entities=altas_aprobadas,
                observed_entities=observadas,
                own_plan_hashes=propios,
                linked_entities=enlaces,
                policy_approved=por_politica,
                standalone_entities=sueltas,
                run_context=bloque_corrida,
            )
        except review_plan_mod.ReviewPlanError as exc:
            raise ApplyError("NO_APPLICABLE_PROPOSALS", str(exc)) from exc

        documento = construido.plan_doc
        # LAS RELACIONES APROBADAS QUE EL PLAN NO PROYECTA, identificadas
        # (RC2-05 N3): el hecho negado no cuenta como relacion perdida.
        omisiones = entradas_de_omision(construido.projections_omitted, aprobadas, job_id)
        # EL PAQUETE DE PROCEDENCIA SE SELLA CON EL PLAN, no se busca al
        # aplicar. Sale de las MISMAS propuestas que acaban de componer el
        # plan, asi que es el material que sostiene exactamente estas
        # afirmaciones. Ir a buscarlo al almacen en el momento del apply seria
        # una SEGUNDA lectura: el almacen puede haber cambiado, y entonces la
        # evidencia persistida no seria la que el operador reviso.
        paquete = self._procedencia(
            review_plan_mod, aprobadas + ([portadora] if portadora else []), job_id)
        # LO QUE SE PASA AQUÍ ES, LITERALMENTE, LO QUE SE LEYÓ (B1).
        #
        # `esperadas` viene de la MISMA lectura con la que se construyó el plan.
        # El almacén la vuelve a derivar dentro de `BEGIN IMMEDIATE` y compara;
        # si alguien decidió, deshizo o corrigió en cualquier momento desde que
        # empezamos a componer este plan, no se sella nada.
        #
        # Antes había aquí una SEGUNDA lectura, en otra conexión, y era la que
        # se pasaba: la guarda comparaba esa segunda contra la tercera, así que
        # la ventana entre la primera y la segunda no la vigilaba nadie.
        try:
            fila = self.store.seal_plan(
                workspace=workspace,
                job_id=job_id,
                plan_id=documento["plan_id"],
                plan_json=json.dumps(documento, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")),
                plan_hash=documento["plan_hash"]["value"],
                decision_ids=list(construido.decision_ids),
                proposal_ids=list(construido.included_proposal_ids),
                sealed_at=ahora,
                expected_decision_ids=esperadas,
                expected_alta_ids=[a["entity_id"] for a in altas_aprobadas],
                provenance_json=(
                    json.dumps(paquete, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"))
                    if paquete else None
                ),
                # LO QUE EL OPERADOR APROBO Y EL PLAN NO TRAE, con su motivo,
                # guardado JUNTO al plan. Antes esto solo iba a `log.warning`
                # y a este `return`, que nadie consumia: el acuse decia
                # `PLAN_SEALED` y las altas desaparecidas no se mencionaban en
                # ninguna parte del producto.
                altas_omitidas_json=(
                    json.dumps([o.to_dict() for o in construido.altas_omitted],
                               ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"))
                    if construido.altas_omitted else None
                ),
                # RC2-05 (H7): las relaciones aprobadas que el plan no
                # proyecta, JUNTO al plan, para que el APPLY pueda decirlo.
                projections_omitted_json=(
                    json.dumps(omisiones, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"))
                    if omisiones else None
                ),
                # RC2-05 (#301). Lo que el sellado vio ya en el grafo y los
                # insumos aprobados con los que se sello, JUNTO al plan.
                existing_entities_json=json.dumps(
                    [dict(e) for e in construido.existing_entities],
                    ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                insumos_json=json.dumps(
                    insumos_del_sellado(
                        decision_ids, [a["entity_id"] for a in altas_aprobadas], enlaces),
                    ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                expected_link_ids=enlaces,
            )
        except SealConflict as exc:
            raise ApplyError("SEAL_CONFLICT", str(exc)) from exc
        except AuditChainBroken as exc:
            raise ApplyError("AUDIT_CHAIN_BROKEN", str(exc)) from exc
        if construido.excluded:
            # NINGUNA EXCLUSIÓN EN SILENCIO. El código se traduce con la tabla
            # cerrada del motor (`SEAL_CODES`), que es también quien impide que
            # se emita un motivo que nadie declaró.
            log.warning(
                "sellado con exclusiones (%s): %s",
                job_id,
                "; ".join(
                    f"{e.code}: {review_plan_mod.SEAL_CODES.get(e.code, '')}"
                    for e in construido.excluded
                ),
            )
        if construido.projections_omitted:
            # NI ESTA EN SILENCIO NI SE DISFRAZA DE EXCLUSION. La afirmacion
            # entra en el plan; lo que no entra es su arista, y el motivo esta
            # enumerado en `PROJECTION_CODES`.
            log.warning(
                "sellado sin proyeccion para %s operacion(es) (%s): %s",
                len(construido.projections_omitted), job_id,
                "; ".join(
                    f"{o.code}: {review_plan_mod.PROJECTION_CODES.get(o.code, '')}"
                    for o in construido.projections_omitted
                ),
            )
        if construido.altas_omitted:
            # NI EN SILENCIO NI CONFUNDIDA CON UNA EXCLUSION DE PROPUESTA.
            # Alguien aprobo el alta de una entidad y el plan no la trae: eso
            # se dice, con su motivo enumerado en `ALTA_CODES`.
            log.warning(
                "sellado sin %s alta(s) aprobada(s) (%s): %s",
                len(construido.altas_omitted), job_id,
                "; ".join(
                    f"{o.code}: {review_plan_mod.ALTA_CODES.get(o.code, '')}"
                    for o in construido.altas_omitted
                ),
            )
        return {
            "altas": tuple(construido.altas_included),
            "altas_omitidas": tuple(o.to_dict() for o in construido.altas_omitted),
            "en_el_plan": len(documento["mutation_operations"]),
            "excluidas": tuple(e.to_dict() for e in construido.excluded),
            "sin_proyeccion": tuple(omisiones),
            "revision": fila["revision"] if fila else None,
            # RC2-05 (#301). Lo que ya estaba en el conocimiento, con su origen.
            "existentes": tuple(dict(e) for e in construido.existing_entities),
        }

    def ya_en_el_conocimiento(self, *, workspace: str, job_id: str,
                              propuestas) -> tuple:
        """`(repetidas, contrarias)`: propuestas cuyo hecho YA esta escrito, y
        propuestas cuyo hecho CONTRARIO (mismo enunciado, signo opuesto) lo esta.

        El plan es CREATE-only: una sola afirmacion repetida aborta el de la
        corrida entera. En un documento largo el mismo hecho se cuenta en varios
        fragmentos y el motor no lo ve (su lectura del grafo trae entidades, no
        afirmaciones), asi que se pregunta aqui. Una lectura, de solo lectura,
        con el mismo limite y el mismo fallo cerrado que la del sellado.
        """
        motor = _motor()
        previstas = motor.review_plan.identidades_previstas(propuestas, job_id)
        if not previstas:
            return frozenset(), frozenset()
        consulta = motor.cypher.read_existing_assertion_ids(
            [i for par in previstas.values() for i in par], workspace)
        try:
            driver = _driver_de_lectura()
            try:
                texto = _consulta_con_limite(
                    consulta.cypher, _limite_de_lectura())
                with driver.session(default_access_mode=ACCESO_LECTURA) as sesion:
                    escritas = {str(dict(f).get("assertion_id") or "")
                                for f in sesion.run(texto, consulta.params)}
            finally:
                driver.close()
        except Exception as exc:  # noqa: BLE001 - se traduce, no se propaga
            raise ApplyError("SEAL_GRAPH_UNAVAILABLE", "repetidas: " + type(exc).__name__) from exc
        return (frozenset(p for p, (misma, _) in previstas.items() if misma in escritas),
                frozenset(p for p, (_, contraria) in previstas.items() if contraria in escritas))

    def _observar(self, motor, peticion, *, juego: Optional[str] = None) -> dict:
        """UNA lectura del grafo por sellado. De solo lectura. Fallo cerrado.

        RC2-05 (#301). Devuelve `{entity_id: {version, state_hash,
        written_by_plan_hash}}` de las entidades de `peticion` que estan en el
        grafo Y son visibles en el ambito del plan (workspace y partida). Lo
        que esta fuera de ese ambito no se devuelve: para el sellado es «no
        visible», nunca «existe».

        EL AMBITO SE COMPRUEBA DOS VECES. La consulta lo filtra en Cypher
        (`cypher.read_entities_for_seal`) y aqui se vuelve a mirar en cada fila
        (`workspace` y `partida_id`): una consulta que perdiera su predicado no
        haria de este sellado un oraculo de otro ambito.

        SI EL GRAFO NO CONTESTA, NO SE SELLA. `SEAL_GRAPH_UNAVAILABLE`: sin
        saber que existe ya, el plan podria intentar crear lo que esta y
        abortar entero al aplicar, o dar por nuevo lo que no lo es. Degradar a
        «no hay nada» seria exactamente la ruta de repuesto silenciosa que el
        Corte 5 cerro en la ingesta.

        VARIOS JUEGOS (M-1). En un Neo4j conviven varios juegos, y el de esta
        lectura es `juego`: el de la CORRIDA que se sella, sacado del trabajo
        en el servidor (nunca el juego por defecto ni el activo de quien
        pulsa). La pregunta del motor trae el juego del contexto de lo
        aprobado; si no es EXACTAMENTE ese, no se lee nada y no se sella
        (`SEAL_OTRO_JUEGO`): leer el grafo de otro juego haria que el plan
        anclase, o diese por existente, lo que es de otro juego.
        """
        if not peticion:
            return {}
        workspace = str(peticion.get("workspace") or "")
        if juego is not None and workspace != juego:
            raise ApplyError(
                "SEAL_OTRO_JUEGO",
                f"lo aprobado declara el juego {workspace!r} y la corrida es de {juego!r}",
            )
        if not peticion.get("entity_ids"):
            return {}
        ids = {str(i) for i in peticion["entity_ids"]}
        partida = peticion.get("partida_id")
        consulta = motor.cypher.read_entities_for_seal(sorted(ids), workspace, partida)
        try:
            driver = _driver_de_lectura()
        except Exception as exc:  # noqa: BLE001 - se traduce, no se propaga
            raise ApplyError("SEAL_GRAPH_UNAVAILABLE", "abrir: " + type(exc).__name__) from exc
        try:
            # CON LIMITE DE TIEMPO: un grafo que acepta la conexion y no
            # contesta no puede dejar colgado el sellado. Si vence, es el mismo
            # fallo cerrado que un grafo caido.
            limitada = _consulta_con_limite(consulta.cypher, _limite_de_lectura())
            with driver.session(default_access_mode=ACCESO_LECTURA) as sesion:
                filas = [dict(f) for f in sesion.run(limitada, consulta.params)]
        except Exception as exc:  # noqa: BLE001
            raise ApplyError("SEAL_GRAPH_UNAVAILABLE", "leer: " + type(exc).__name__) from exc
        finally:
            try:
                driver.close()
            except Exception:  # noqa: BLE001 - cerrar no tapa el desenlace
                log.warning("no se pudo cerrar la conexion de lectura del sellado")
        permitidas = {None, partida}
        salida: dict = {}
        for fila in filas:
            entity_id = str(fila.get("entity_id") or "")
            if entity_id not in ids:
                continue
            if fila.get("workspace") != workspace or fila.get("partida_id") not in permitidas:
                continue
            salida[entity_id] = {
                "version": fila.get("version"),
                "state_hash": fila.get("state_hash"),
                "written_by_plan_hash": fila.get("written_by_plan_hash"),
            }
        return salida

    def _visible_al_preparar(self, motor, workspace: str, partida_id, entity_id) -> bool:
        """¿Veria el SELLADO esta entidad? La misma lectura, el mismo ambito.

        RC2-05 (#301). Tras un aborto por «ya existe» de un `CREATE_ENTITY`,
        decide si «vuelve a preparar» es cierto: solo lo es si preparar de nuevo
        la veria. Si no la veria (esta fuera del ambito del plan) o el grafo no
        contesta, se responde `False`: no se promete un remedio que no se ha
        podido comprobar, y la pantalla da el que si funciona.
        """
        if not entity_id:
            return False
        try:
            vistas = self._observar(motor, {
                "workspace": workspace, "partida_id": partida_id,
                "entity_ids": [str(entity_id)],
            }, juego=workspace)
        except ApplyError:
            return False
        return str(entity_id) in vistas

    def _propuesta_de_decision(self, workspace: str, job_id: str, decision_id) -> Optional[str]:
        """El `proposal_id` de la propuesta aprobada cuya decision DEL MOTOR es `decision_id`.

        El `decision_id` de una operacion del plan es el de la decision que la
        corrida registro para esa propuesta (`decisions[proposal_id]` del sobre),
        NO el de la decision humana de revision: se compara contra aquel.
        """
        if not decision_id:
            return None
        try:
            aprobadas, _ids, _p, _e = self._aprobadas(workspace, job_id)
        except Exception:  # noqa: BLE001 - la identificacion es un extra, no un requisito
            return None
        for propuesta in aprobadas:
            bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id) or {}
            identificador = _proposal_id(propuesta)
            decision = (bloque.get("decisions") or {}).get(identificador)
            if isinstance(decision, dict) and decision.get("decision_id") == decision_id:
                return str(identificador)
        return None

    def _procedencia(self, review_plan_mod, aprobadas: list, job_id: str):
        """Los documentos de procedencia que el sobre de ESTA corrida publica.

        Se unen los de todas las propuestas aprobadas por su identidad durable
        --`source_asset_id`, `episode_id`, `fragment_id`-- y NO por posicion:
        varias propuestas comparten episodio y fuente, y concatenar listas
        dejaria duplicados que el volcado tendria que deshacer.

        Devuelve `None` cuando ninguna propuesta trae material. `None` no es
        "no hay procedencia": es "esta corrida no publico ninguna", y el apply
        lo DICE con `APPLY_PROVENANCE_NOT_PERSISTED` en vez de callarlo.
        """
        fuente = None
        episodios: dict = {}
        fragmentos: dict = {}
        for propuesta in aprobadas:
            bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id)
            material = review_plan_mod.provenance_from_context(bloque)
            if not material:
                continue
            if fuente is None:
                fuente = material.get("source_asset")
            for episodio in material.get("episodes") or ():
                clave = str(episodio.get("episode_id") or "")
                if clave:
                    episodios.setdefault(clave, episodio)
            for fragmento in material.get("fragments") or ():
                clave = str(fragmento.get("fragment_id") or "")
                if clave:
                    fragmentos.setdefault(clave, fragmento)
        if not (fuente or episodios or fragmentos):
            return None
        return {
            "source_asset": fuente,
            "episodes": [episodios[k] for k in sorted(episodios)],
            "fragments": [fragmentos[k] for k in sorted(fragmentos)],
        }

    def _siguiente_revision(self, workspace: str, job_id: str) -> int:
        ultimo = self.store.last_plan(workspace=workspace, job_id=job_id)
        return (int(ultimo["revision"]) if ultimo else 0) + 1

    # -- aplicación --------------------------------------------------------

    def aplicar(self, *, workspace: str, job_id: str, operator_id: str) -> dict:
        """Aplica el snapshot sellado vigente (ver `_aplicar`), con LATIDO.

        Desde que se toma el plan (`applying`) hasta que se escribe su
        desenlace, un hilo aparte renueva el latido de la reserva. Se para
        siempre al salir, pase lo que pase.
        """
        latidos: list = []
        try:
            return self._aplicar(workspace=workspace, job_id=job_id,
                                 operator_id=operator_id, _latidos=latidos)
        finally:
            for latido in latidos:
                latido.__exit__(None, None, None)

    def _aplicar(self, *, workspace: str, job_id: str, operator_id: str,
                 _latidos: list) -> dict:
        """Aplica el snapshot sellado vigente. NO regenera el plan.

        El desenlace se CONFIRMA antes de devolver nada: lo que decide si esto
        fue un éxito es `write_result.mode == APPLY` y `ok`, no que la llamada
        no reventara.
        """
        motor = _motor()

        vigente = self.store.sealed_plan(workspace=workspace, job_id=job_id)
        if vigente is None:
            ultimo = self.store.last_plan(workspace=workspace, job_id=job_id)
            if ultimo is None:
                raise ApplyError("PLAN_NOT_SEALED")
            if ultimo["state"] == self.store.ESTADO_PARCIAL:
                # RECONCILIACION. El plan escribio L2 y dejo algo sin
                # materializar. Se vuelve a aplicar EL MISMO snapshot: las
                # operaciones ya aplicadas salen NOOP por `idempotency_key` y
                # el volcado de procedencia comprueba la ausencia antes de
                # crear, asi que repetirlo no duplica nada. Es lo contrario de
                # fingir atomicidad: el estado se dijo, y se termina.
                vigente = ultimo
            elif ultimo["state"] == self.store.ESTADO_APLICADO:
                raise ApplyError("PLAN_ALREADY_APPLIED")
            elif ultimo["state"] == self.store.ESTADO_EN_VUELO:
                # NO SE REINTENTA A CIEGAS. Se tomó y no consta el desenlace:
                # puede haber escrito. Reaplicar sería arriesgar la duplicación
                # que esta capacidad existe para impedir.
                raise ApplyError("PLAN_APPLY_IN_FLIGHT")
            else:
                # CUAL DE LOS TRES CAMINOS FUE, MEDIDO EN EL DATO.
                #
                # `apply_notes_json` lo escribe UNICAMENTE `finish_apply`: el
                # INSERT del sellado no lo pone y `_supersede_sealed` solo toca
                # `state`. Una fila `superseded` con notas es, por tanto, un
                # APPLY QUE FALLO -- y decirle a ese operador «una decision
                # cambio» ocultaba que lo que fallo fue la escritura.
                #
                # Sin notas NO se afirma cual de los otros dos caminos fue: no
                # hay dato que lo distinga y la frase se limita a lo que se
                # sabe (el plan dejo de ser aplicable).
                # LA MISMA funcion que usa el render GET del estado. Tenerla
                # duplicada era justamente el defecto: aqui se distinguia el
                # apply fallido y la pantalla, no.
                raise ApplyError(causa_de_superseded(ultimo))

        if not self._habilitado(workspace):
            # NO ES CULPA DEL OPERADOR: el despliegue no declara permiso de
            # escritura. Se dice antes de tomar el plan, para no dejarlo
            # marcado por una condición que ya se conocía.
            raise ApplyError("APPLY_NOT_ENABLED")

        plan_id = vigente["plan_id"]
        tomado = self.store.claim_for_apply(plan_id=plan_id, now=_ahora())
        if not tomado["claimed"]:
            # Otro clic llegó primero y el plan ya está tomado. Desenlace
            # EXPLÍCITO: cero duplicación semántica, y se dice.
            if tomado.get("reversion_en_curso"):
                # G-1: en este juego se está deshaciendo otra cosa ahora mismo.
                raise ApplyError("PLAN_APPLY_WAITS_ROLLBACK")
            raise ApplyError("PLAN_ALREADY_APPLIED")
        # La reserva esta VIVA mientras este proceso trabaja en ella.
        _latidos.append(_Latido(self.store, plan_id).__enter__())

        # EL SNAPSHOT, TAL CUAL SE SELLÓ. Aquí es donde un recálculo del plan
        # sería el defecto: lo que se aplica es lo que se leyó de la fila.
        documento = json.loads(tomado["plan"]["plan_json"])

        # EL PAQUETE, TAL CUAL SE SELLO. Viene de la fila, no del almacen de
        # propuestas: es la evidencia que sostiene ESTAS afirmaciones, fijada
        # en el mismo acto que las fijo a ellas.
        paquete = None
        crudo = tomado["plan"]["provenance_json"] if (
            "provenance_json" in tomado["plan"].keys()
        ) else None
        if crudo:
            try:
                paquete = motor.ProvenanceBundle.from_dict(json.loads(crudo))
            except (TypeError, ValueError) as exc:
                # NO se aplica con un paquete que no se entiende: persistir
                # media procedencia es peor que decir que no hay.
                log.error("paquete de procedencia ilegible en %s: %s", plan_id, exc)
                paquete = None

        aplicado = False
        apply_id = None
        try:
            writer = motor.GraphWriter(
                workspace=workspace,
                driver_factory=self._driver_factory(),
                max_operations=len(documento["mutation_operations"]),
            )
            peticion = motor.OperatorRequest(
                apply=True,
                operator_id=operator_id,
                workspace=workspace,
                # El hash se toma del SNAPSHOT PERSISTIDO, que es el artefacto
                # que el operador autorizó al sellar. No se recalcula desde el
                # documento en memoria: entonces confirmaría lo que sea que
                # haya ahora, que es no confirmar nada.
                expected_plan_hash=tomado["plan"]["plan_hash"],
                max_operations=len(documento["mutation_operations"]),
                current_snapshot_id=documento["snapshot_id"],
                # LA MISMA DECLARACION QUE HA LEIDO `_habilitado`: entorno del
                # proceso > `.env`. Con `os.environ` a pelo, lo escrito en `.env`
                # habilitaba el boton y el gate lo rechazaba.
                # M-6: con el juego de ESTE plan, que es el que el gate compara
                # con valor exacto; solo se le entrega si esta habilitado.
                env=entorno_del_gate(workspace),
            )
            salida = motor.apply_v3(
                documento, peticion, writer=writer, provenance=paquete
            )
            resultado = salida.write_result
            aplicado = bool(
                getattr(resultado, "ok", False)
                and getattr(resultado, "mode", None) == motor.MODE_APPLY
            )
            apply_id = salida.apply_id
            escritas = int(getattr(resultado, "applied_operations", 0) or 0)
            noop = int(getattr(resultado, "noop_operations", 0) or 0)
            rechazos = [r.code for r in (getattr(resultado, "rejections", None) or [])]
            causas = _causas_de_rechazo(getattr(resultado, "rejections", None))
            # SE MIRA EL GRAFO. Hasta aqui todo lo que sabemos es lo que el
            # writer DIJO haber hecho, y eso no contesta a "¿esta escrito?".
            # Se usa el driver que el writer ya resolvio DESPUES del gate: no
            # se abre una segunda conexion ni se adelanta ninguna.
            informe = None
            if aplicado:
                conexion = getattr(writer, "resolved_driver", None)
                if conexion is not None:
                    informe = motor.verify_effects(
                        conexion, documento, workspace=workspace
                    )
        except Exception as exc:  # noqa: BLE001 - se traduce, no se propaga
            self.store.record_apply_result(
                plan_id=plan_id, apply_id=None, ok=False, now=_ahora(),
                notes=["APPLY_FAILED"],
            )
            log.exception("apply fallido para la corrida %s", job_id)
            raise ApplyError("APPLY_FAILED", type(exc).__name__) from exc

        # SÓLO AHORA se sabe qué pasó. El estado se corrige con el desenlace
        # REAL —recuento del writer y sus códigos incluidos— antes de contestar
        # nada al operador.
        notas = [n["code"] for n in salida.notes]
        # RC2-05 (H7). Lo que el operador aprobo y el plan NO proyecta, leido
        # del plan sellado que se acaba de aplicar. Un APPLY que escribe todo
        # lo que el plan declaraba pero el plan dejaba fuera una arista
        # aprobada NO es «aplicado entero»: se dice, con su codigo.
        sin_proyectar = _proyecciones_omitidas_de(tomado["plan"])
        # RC2-05 (#301). Y las ALTAS aprobadas que el plan no trae (p. ej.
        # porque la entidad ya estaba, puesta por otra ingesta): «aplicado»
        # no puede callarlas.
        altas_fuera = _altas_omitidas_de_fila(tomado["plan"])
        conflicto = None
        if aplicado:
            notas = notas_con_omisiones(notas, sin_proyectar)
            if altas_fuera and NOTA_ALTAS_NO_CREADAS not in notas:
                notas.append(NOTA_ALTAS_NO_CREADAS)
        else:
            # RC2-05 (N4/N8): lo que iba a crear YA existe. La nota dice QUE
            # choco (alta, afirmacion o relacion apoyada en un alta anterior) y
            # CUAL propuesta, para que el plan `superseded` lo diga.
            conflicto = clasificar_conflicto(
                getattr(resultado, "rejections", None), documento)
            if (
                conflicto is not None
                and conflicto["nota"] == NOTA_CONFLICTO_DE_ENTIDAD
                and not self._visible_al_preparar(
                    motor, workspace, documento.get("partida_id"), conflicto.get("target_id"))
            ):
                # RC2-05 (#301). Preparar de nuevo NO veria esa entidad (esta
                # fuera del ambito del plan): «vuelve a preparar» seria un
                # bucle. Se dice otra causa, con su remedio y con bloqueo.
                conflicto = {**conflicto, "nota": NOTA_CONFLICTO_DE_ENTIDAD_NO_VISIBLE,
                             "operador": CONFLICTOS_POR_NOTA[
                                 NOTA_CONFLICTO_DE_ENTIDAD_NO_VISIBLE][0]}
            if conflicto is not None:
                notas.append(conflicto["nota"])
                culpable = self._propuesta_de_decision(
                    workspace, job_id, conflicto["decision_id"])
                if culpable:
                    notas.append(PREFIJO_PROPUESTA_EN_CONFLICTO + culpable)
        # COMPLETO = se OBSERVO todo lo declarado. Sin informe no se afirma que
        # si: no haber podido mirar no es haber visto. `AUSENCIA != CERO`.
        completo = bool(informe is not None and informe.complete)
        if informe is None and aplicado:
            notas.append("APPLY_EFFECTS_UNVERIFIED")
        elif informe is not None:
            notas.extend(informe.codes)
        # G-1 (H-14). EL DOCUMENTO PARA DESHACERLO se guarda con el desenlace,
        # en la misma transaccion. Antes moria aqui: el writer lo emitia y el
        # panel no lo conservaba, asi que lo anadido desde la web no se podia
        # deshacer desde la web.
        reversion = getattr(salida, "rollback", None) if aplicado else None
        self.store.record_apply_result(
            plan_id=plan_id, apply_id=apply_id, ok=aplicado, now=_ahora(),
            applied_operations=escritas, notes=notas, complete=completo,
            rollback=reversion.to_dict() if reversion is not None else None,
        )
        if not aplicado:
            log.error("apply rechazado para %s: %s; causas: %s", job_id, rechazos,
                      ", ".join(causas) or "-")
            # EL MOTIVO LLEGA AL OPERADOR. Antes esta linea era la unica que lo
            # sabia: `log.error(...)` y acto seguido un `APPLY_REJECTED` que
            # decia «el motivo queda registrado en el servidor». Con
            # `EXEC_SCHEMA_CONSTRAINTS_MISSING` --que no se arregla solo-- el
            # operador solo podia reintentar en bucle hasta que alguien mirase
            # el log por SSH.
            raise ApplyError(
                conflicto["operador"] if conflicto else _codigo_de_rechazo(rechazos),
                ",".join(rechazos),
            )
        if not completo:
            # 200 «Aplicado correctamente» con la arista o la procedencia sin
            # materializar es FALSO EXITO desde la perspectiva del operador.
            # Aqui se dice, con su codigo, y la fila queda en `partial`.
            detalle = (
                "; ".join(
                    f"{m.operation_type}/{m.code}: {m.detail}"
                    for m in (
                        tuple(informe.missing) + tuple(informe.provenance_missing)
                    )
                )
                if informe is not None
                else "no se pudo observar el grafo tras aplicar"
            )
            log.error("apply PARCIAL para %s: %s", job_id, detalle)
            raise ApplyError("APPLY_INCOMPLETE", detalle)
        return {
            "afirmaciones_escritas": escritas,
            "sin_cambios": noop,
            "notas": notas,
            "relaciones_no_proyectadas": sin_proyectar,
            "altas_no_creadas": altas_fuera,
        }

    # -- deshacer (G-1, H-14) --------------------------------------------------

    def fila_por_apply_id(self, apply_id: str) -> Optional[dict]:
        """La fila del plan de ``apply_id``, o `None`. La forma se comprueba antes.

        El almacen se resuelve PRIMERO: sin almacen, la causa es esa
        (`REVIEW_STORE_UNAVAILABLE`), no «esa referencia no existe».
        """
        almacen = self.store
        if not es_apply_id(apply_id):
            return None
        fila = almacen.plan_por_apply_id(apply_id)
        if fila is not None and fila.get("state") == almacen.ESTADO_REVIRTIENDO:
            # Una reversion cuyo proceso murio no puede bloquear para siempre:
            # pasado el plazo se da por interrumpida (`rollback_incomplete`,
            # borrado incierto) y se puede reintentar.
            if almacen.liberar_reversiones_huerfanas(
                    now=_ahora(), workspace=str(fila.get("workspace") or "")):
                fila = almacen.plan_por_apply_id(apply_id)
        return fila

    def _motivo_para_no_deshacer(self, fila: dict) -> Optional[str]:
        """El codigo por el que esta fila NO se puede deshacer, o `None`."""
        estado = fila.get("state")
        if estado == self.store.ESTADO_REVERTIDO:
            return "ROLLBACK_ALREADY_DONE"
        if estado == self.store.ESTADO_REVIRTIENDO:
            return "ROLLBACK_IN_FLIGHT"
        if estado == self.store.ESTADO_EN_VUELO:
            # Solo «espera un momento» si de verdad hay alguien aplicando (su
            # latido es reciente). Si no, el apply se quedo HUERFANO y se dice.
            viva = getattr(self.store, "reserva_viva", None)
            if callable(viva) and not viva(fila, now=_ahora()):
                return "ROLLBACK_PLAN_APPLY_ORPHANED"
            return "ROLLBACK_PLAN_STILL_APPLYING"
        if estado not in ESTADOS_CON_ALGO_QUE_DESHACER:
            return "ROLLBACK_NOT_APPLIED"
        if not self.store.documentos_de_reversion(fila):
            return "ROLLBACK_DOCUMENT_MISSING"
        return None

    def reversion(self, fila: dict) -> dict:
        """Lo que la pantalla de confirmacion ensena. NO BORRA NADA.

        `motivo` es el codigo por el que no se ofrece deshacer (o `None`);
        `contenido`, lo que se desharia; `habilitado`, si este despliegue tiene
        permiso de escritura para el juego (deshacer tambien es escribir);
        `ultimo`, el acta resumida del ultimo intento.
        """
        workspace = str(fila.get("workspace") or "")
        motivo = self._motivo_para_no_deshacer(fila)
        return {
            "estado": fila.get("state"),
            "motivo": motivo,
            "contenido": contenido_de_reversion(fila),
            "habilitado": self._habilitado(workspace),
            "ultimo": resumen_de_reversion(fila),
            "job_id": fila.get("job_id"),
        }

    def revertir(self, fila: dict, *, operator_id: str) -> dict:
        """DESHACE el apply de ``fila`` con la pieza de la consola. Desenlace REAL.

        Exito solo si la reversion sale LIMPIA (`ROLLED_BACK`): sin residuos y
        sin partes no reconstruibles. Cualquier otra cosa es un `ApplyError` con
        su codigo, y el acta queda guardada con el plan.
        """
        motivo = self._motivo_para_no_deshacer(fila)
        if motivo is not None:
            raise ApplyError(motivo)
        workspace = str(fila["workspace"])
        if not self._habilitado(workspace):
            # Igual que el apply: se dice ANTES de tomar el plan.
            raise ApplyError("ROLLBACK_NOT_AUTHORIZED")
        cli_rollback = _modulo_de_reversion()
        documento = _documento_unico(
            cli_rollback, self.store.documentos_de_reversion(fila))
        tomado = self.store.claim_for_rollback(plan_id=fila["plan_id"], now=_ahora())
        if not tomado["claimed"]:
            # Otro clic llego primero, o el estado cambio entre leer y tomar,
            # o hay un apply en vuelo en este juego (G-1, docs/v3/58 §4).
            raise ApplyError(
                self._motivo_para_no_deshacer(tomado["plan"])
                or ("ROLLBACK_WAITS_APPLY" if tomado.get("apply_en_curso")
                    else "ROLLBACK_IN_FLIGHT"))
        token = tomado.get("token")
        try:
            # LATIDO mientras se deshace, tambien mientras se espera a Neo4j: una
            # reversion lenta pero viva no se da nunca por huerfana. La
            # transaccion de Neo4j tiene su propio tope
            # (`cli_rollback.plazo_de_transaccion`), asi que una colgada
            # termina y deja de latir.
            with _Latido(self.store, fila["plan_id"], token=token):
                acta = cli_rollback.ejecutar_reversion(
                    documento,
                    workspace=workspace,
                    operator=operator_id,
                    audit_sink=_AuditoriaDelAlmacen(self.store, workspace),
                    env=entorno_del_gate(workspace),
                    fabrica=self._driver_factory,
                    comprobar_dependientes=True,
                )
        except Exception as exc:  # noqa: BLE001 - se traduce, no se propaga
            log.exception("reversion fallida para %s", fila.get("job_id"))
            # No se sabe en que punto fallo: no se puede afirmar que no se borro.
            acta = {"ok": False, "outcome": "ERROR", "error": type(exc).__name__,
                    "borrado_incierto": True}
        acta.pop("_rc", None)
        # El texto libre del error (puede llevar rutas o el motivo del driver)
        # va al LOG, no al almacen ni a la pantalla.
        error = acta.pop("error", None)
        if error:
            log.error("reversion de %s: %s | %s", fila.get("job_id"),
                      acta.get("outcome"), error)
        ok = bool(acta.get("ok"))
        registrado = self.store.record_rollback_result(
            plan_id=fila["plan_id"], ok=ok, now=_ahora(),
            operator=operator_id, acta=acta, token=token,
        )
        if registrado is False:
            # Mientras esto corria, la reserva se dio por huerfana (y quiza la
            # tomo otro intento). El estado NO se ha pisado; el desenlace real
            # esta en la cadena de auditoria, y la pantalla lo dice.
            log.error("desenlace de una reversion ya liberada (%s): %s ok=%s",
                      fila["plan_id"], acta.get("outcome"), ok)
            raise ApplyError("ROLLBACK_RESULT_AFTER_RELEASE", str(acta.get("outcome")))
        if not ok:
            raise ApplyError(codigo_de_desenlace(acta), str(acta.get("outcome")))
        # F-2: lo deshecho se lleva los recortes de region que dejo su trabajo.
        retirar_recortes_del_trabajo(workspace, fila.get("job_id"))
        return {"aviso": "PLAN_ROLLED_BACK", "hechos": acta.get("hechos") or {}}

    def _driver_factory(self):
        """Fábrica de driver que el writer invoca DESPUÉS del gate.

        Pasarla en vez de un driver ya abierto es lo que impide gastar
        credenciales y una sesión en un APPLY que el gate todavía puede
        bloquear. Es el contrato del propio `GraphWriter`.
        """
        def abrir():
            from app.config import get_settings  # noqa: PLC0415

            try:
                import neo4j  # noqa: PLC0415
            except ImportError as exc:  # pragma: no cover - dependencia ausente
                raise ApplyError("GRAPH_UNAVAILABLE", "sin driver neo4j") from exc
            ajustes = get_settings()
            try:
                return neo4j.GraphDatabase.driver(
                    ajustes.S9K_NEO4J_URI,
                    auth=(ajustes.S9K_NEO4J_USER, ajustes.neo4j_password),
                )
            except Exception as exc:  # noqa: BLE001
                raise ApplyError("GRAPH_UNAVAILABLE", type(exc).__name__) from exc

        return abrir
