"""Qué tocaría deshacer una corrección, sin escribir nada: para que la web compruebe, antes de ordenarlo, que quien lo pide
ve todo lo afectado.

Se planifica de verdad, con las mismas reglas que al deshacer, y se lee el plan; a eso se suma lo que la corrección registró
al aplicarse, de modo que si no se puede deshacer también se sabe de qué trataba. Vale para la `revision` que declara.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Iterator

from s9k_contrato import CONTRACT_VERSION
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Correction, CorrectionOp

from . import modelo as M
from .contexto import Contexto, NoAplicable
from .correcciones import NO_APLICABLE, aplicar_correccion
from .estado import Borrador, Registro
from .reclasificacion import reproyectar

CLAVE_DUPLICADA = "CLAVE_DUPLICADA"
#: Lo que no es un elemento, pero cambia lo que se lee de los elementos a los que se refiere.
_DE_QUIEN = {M.APOYO: ("afirmacion_id", M.AFIRMACION), M.PARTICIPACION: ("evento_id", M.EVENTO),
             M.CLAVE_HISTORICA: ("registro_id", M.AFIRMACION), M.BLOQUEO_FUSION: ("entidades", M.ENTIDAD),
             M.CONTRADICCION: ("afirmaciones", M.AFIRMACION)}
#: Historial y contabilidad del escritor: no se lee nada de ahí.
_INTERNAS = frozenset({M.BOVEDA, M.CLASIFICACION, M.CORRECCION, M.MIGRACION, M.RECIBO, M.LOTE, M.TEXTO})


@dataclass(frozen=True)
class ElementoAfectado:
    etiqueta: str
    id: str
    ambitos: tuple[str, ...]
    #: Los que tiene hoy y los que tendría, sin orden: hay que verlos todos. Vacío: no se puede comprobar, luego no se ve.
    niveles: tuple[str, ...]


@dataclass(frozen=True)
class AlcanceDeshacer:
    correction_id: str
    revision: int
    elementos: list[ElementoAfectado]
    #: Si hoy no se puede deshacer: el código y el motivo que daría la orden, y las correcciones que hay que deshacer antes.
    codigo: str | None = None
    mensaje_es: str | None = None
    deshacer_antes: list[str] = field(default_factory=list)

    @property
    def ambitos(self) -> list[str]:
        return sorted({a for e in self.elementos for a in e.ambitos})

    @property
    def niveles(self) -> list[str]:
        return sorted({n for e in self.elementos for n in e.niveles})


def alcance_de_deshacer(cx: Contexto, hoy: Borrador, correccion_id: str) -> AlcanceDeshacer:
    """`cx` se gasta en planificarlo; `hoy`, otro borrador de la misma lectura, conserva lo publicado."""
    previa = hoy.nodo(M.CORRECCION, correccion_id)
    if previa is None:
        raise NoAplicable(NO_APLICABLE, "la corrección no consta", correccion_id)
    estados, motivo = [hoy], None
    registrado = json.loads(previa["cambios"])
    tocado = [(e, i, props.get("nivel") or []) for e, i, props in registrado["cambios"]] + [(e, i, []) for e, i in registrado["altas"]]
    try:
        aplicar_correccion(cx, Correction(
            schema_version=CONTRACT_VERSION, correction_id=derive_id("cor", cx.vault, "alcance", correccion_id), vault_id=cx.vault,
            op=CorrectionOp.deshacer, target_ids=previa["objetivos"], reason_es="consulta", author="consulta", undo_of=correccion_id,
            created_at=cx.ahora))
        reproyectar(cx, correccion_id)
        if (repetida := cx.b.unicidad_violada()) is not None:
            raise NoAplicable(CLAVE_DUPLICADA, "el resultado duplicaría algo publicado después", repetida)
        plan = cx.b.plan()
        tocado += [(e, r["id"], []) for e, rs in plan.crear.items() for r in rs] + [(e, i, []) for e, fs in plan.cambiar.items() for i, _ in fs]
        estados.append(cx.b)
    except NoAplicable as e:
        motivo = e
    ambitos: dict[tuple[str, str], set[str]] = {}
    niveles: dict[tuple[str, str], set[str]] = {}
    for etiqueta, ident, suyos in tocado:
        for b in estados if etiqueta not in _INTERNAS else ():
            for clave, r, mas in _elementos(b, etiqueta, ident):
                ambitos.setdefault(clave, set()).update(x for x in (r.get("ambito_id"), r.get("ambito_fuente")) if x)
                niveles.setdefault(clave, set()).update(
                    x for x in (*mas, *suyos, r.get("nivel"), r.get("nivel_publicado"), r.get("nivel_fuente")) if x)
    return AlcanceDeshacer(
        correccion_id, cx.revision, [ElementoAfectado(*k, tuple(sorted(ambitos[k])), tuple(sorted(niveles[k]))) for k in sorted(ambitos)],
        *((motivo.codigo, motivo.mensaje_es, list(motivo.deshacer_antes)) if motivo is not None else ()))


def _elementos(b: Borrador, etiqueta: str, ident: str) -> Iterator[tuple[tuple[str, str], Registro, list[str]]]:
    """El elemento, o aquellos a los que se refiere con el nivel de lo que se refiere a ellos."""
    r = b.nodo(etiqueta, ident)
    if r is None:                                            # aún no existe en este estado
        return
    campo, suya = _DE_QUIEN.get(etiqueta, (None, None))
    if campo is None or suya is None:
        yield (etiqueta, ident), r, []
        return
    ids = r.get(campo) or []
    for i in ids if isinstance(ids, list) else [ids]:
        if (x := b.nodo(suya, i)) is not None:
            yield (suya, i), x, [r["nivel"]] if r.get("nivel") else []


__all__ = ["AlcanceDeshacer", "ElementoAfectado", "alcance_de_deshacer"]
