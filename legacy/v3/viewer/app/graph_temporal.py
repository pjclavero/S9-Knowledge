"""Navegación temporal del árbol de conocimiento (`/api/graph`), carril D.

QUÉ SE PUEDE PREGUNTAR, CON LO QUE EL GRAFO GUARDA HOY
------------------------------------------------------
El modelo temporal (docs/v3/06) tiene tres ejes. Lo que el writer V3 deja
REALMENTE en el grafo, y por tanto lo único que este módulo usa, es:

* `created_at` — cuándo ENTRÓ el conocimiento (tiempo de transacción). Lo
  estampa el writer al crear la entidad o la arista.
* `status` + `valid_to` / `updated_at` — el CIERRE. `UPDATE_ENTITY` y
  `SUPERSEDE_ASSERTION` (writer/executor.py) cierran la vigencia fijando
  `status` (`SUPERSEDED`, `RETRACTED`), `valid_to` y `updated_at`.
* `valid_from` / `valid_to` del mundo, cuando alguien los declaró. El sellado
  desde la revisión los deja en `None` a propósito («una fecha plausible aquí
  sería una vigencia que nadie declaró», review_plan.py): no se inventan.
* `session_index` — a qué episodio/sesión pertenece (material de partida).

Con eso, dos preguntas:

* **«a fecha de» T**: lo que ya había entrado en T y no estaba cerrado en T.
* **«hasta la sesión» N**: lo que pertenece a la sesión N o anteriores; lo
  que no declara sesión (capa de juego) se conserva.

Sin ninguna de las dos, la vista es la VIGENTE: lo cerrado (retractado o
sustituido) no se dibuja.

POR QUÉ NO ES AUTORIZACIÓN
--------------------------
Se aplica DESPUÉS de `PolicyFilteredProvider`: sólo QUITA elementos de un
conjunto ya autorizado. No puede enseñar nada que la política haya ocultado,
y los totales que publica `vista_truncada` siguen siendo de lo autorizado.
Una fecha o un campo ilegible no se interpreta: el elemento se conserva si es
el `created_at` (no se sabe que no existiera) y se oculta si es un cierre sin
fecha (se sabe que está cerrado).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

__all__ = [
    "ESTADOS_CERRADOS", "InstanteInvalido", "filtrar", "instante_de", "vigente",
]

#: Estados de cierre que escribe el writer (`status` del ledger, docs/v3/06 §6).
ESTADOS_CERRADOS = frozenset({"SUPERSEDED", "RETRACTED"})


class InstanteInvalido(ValueError):
    """La fecha pedida no se entiende. La ruta responde 400 con código."""


def _a_utc(valor: Any) -> Optional[datetime]:
    if not isinstance(valor, str) or not valor.strip():
        return None
    texto = valor.strip().replace("Z", "+00:00")
    try:
        momento = datetime.fromisoformat(texto)
    except ValueError:
        return None
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(timezone.utc)


def instante_de(texto: Optional[str]) -> Optional[datetime]:
    """`YYYY-MM-DD` (fin de ese día, UTC) o ISO completo. `None` si no se pide."""
    if texto is None or not str(texto).strip():
        return None
    crudo = str(texto).strip()
    if len(crudo) == 10:
        crudo += "T23:59:59.999999+00:00"
    momento = _a_utc(crudo)
    if momento is None:
        raise InstanteInvalido(texto)
    return momento


def _cierre(item: dict) -> tuple[bool, Optional[datetime]]:
    """`(cerrado, cuándo)`. Cerrado sin fecha conocida -> `(True, None)`."""
    fin = _a_utc(item.get("valid_to"))
    if fin is not None:
        return True, fin
    if str(item.get("status") or "") in ESTADOS_CERRADOS:
        return True, _a_utc(item.get("updated_at"))
    return False, None


def vigente(item: dict, instante: Optional[datetime]) -> bool:
    """¿Se dibuja este nodo o arista en el instante pedido (`None` = ahora)?"""
    if instante is not None:
        alta = _a_utc(item.get("created_at")) or _a_utc(item.get("recorded_at"))
        if alta is not None and alta > instante:
            return False
        desde = _a_utc(item.get("valid_from"))
        if desde is not None and desde > instante:
            return False
    cerrado, cuando = _cierre(item)
    if not cerrado:
        return True
    if cuando is None:
        return False
    momento = instante if instante is not None else datetime.now(timezone.utc)
    return momento < cuando


def _dentro_de_sesion(item: dict, hasta_sesion: Optional[int]) -> bool:
    if hasta_sesion is None:
        return True
    sesion = item.get("session_index")
    if isinstance(sesion, bool) or sesion is None:
        return True
    try:
        return int(sesion) <= hasta_sesion
    except (TypeError, ValueError):
        return True


def filtrar(nodes: list, edges: list, *, instante: Optional[datetime] = None,
            hasta_sesion: Optional[int] = None) -> tuple[list, list]:
    """Nodos y aristas vigentes en ese corte. Una arista exige sus dos extremos."""
    vivos = [n for n in nodes
             if vigente(n, instante) and _dentro_de_sesion(n, hasta_sesion)]
    ids = {n["id"] for n in vivos if "id" in n}
    aristas = [e for e in edges
               if e.get("from") in ids and e.get("to") in ids
               and vigente(e, instante) and _dentro_de_sesion(e, hasta_sesion)]
    return vivos, aristas
