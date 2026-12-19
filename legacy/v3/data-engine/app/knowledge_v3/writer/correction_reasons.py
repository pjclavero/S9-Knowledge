# -*- coding: utf-8 -*-
"""Catalogo CERRADO de motivos de la correccion desde la web (carril E).

Una correccion de conocimiento ya aplicado no inventa motivos: los toma del
catalogo del ledger (`ledger/supersession.CANONICAL_REASONS`, docs/v3/06 §5.6)
y declara, por ACCION, cuales admite. El writer y el constructor de planes
leen ESTA tabla; no hay una segunda lista que pueda divergir.

    accion        operacion del plan                 motivos admitidos
    -----------   --------------------------------   --------------------------
    RETRACT       UPDATE_ENTITY / SUPERSEDE_ASSERT.  familia RETRACT del ledger
                  (status=RETRACTED)                  (defecto OPERATOR_RETRACTION)
    EDIT          UPDATE_ENTITY con nombre/tipo/      CORRECTED_EXTRACTION
                  alias
    MERGE         CREATE_ASSERTION + SUPERSEDE_       CORRECTED_EXTRACTION
                  ASSERTION + UPDATE_ENTITY
                  (superseded_by = superviviente)
    VISIBILITY    UPDATE_ENTITY / SUPERSEDE_ASSERT.  EXPLICIT_VISIBILITY_OVERRIDE
                  con `visibility_override`

`EXPLICIT_VISIBILITY_OVERRIDE` es el unico motivo que NO esta en el ledger: el
ledger modela la VIDA de una afirmacion (afirmar, confirmar, sustituir,
contradecir, retractar) y un cambio de visibilidad no es ninguna de esas. Lo
exige docs/89 §3 («ensanchar visibilidad exige un `EXPLICIT_VISIBILITY_OVERRIDE`
auditado») y aqui queda en el mismo catalogo cerrado, con nombre propio.
"""
from __future__ import annotations

from ..ledger.entries import LedgerOperation
from ..ledger.supersession import CANONICAL_REASONS

ACTION_RETRACT = "RETRACT"
ACTION_EDIT = "EDIT"
ACTION_MERGE = "MERGE"
ACTION_VISIBILITY = "VISIBILITY"

#: docs/89 §3. Motivo de un cambio explicito y auditado de visibilidad.
EXPLICIT_VISIBILITY_OVERRIDE = "EXPLICIT_VISIBILITY_OVERRIDE"
CORRECTED_EXTRACTION = "CORRECTED_EXTRACTION"
OPERATOR_RETRACTION = "OPERATOR_RETRACTION"

assert CORRECTED_EXTRACTION in CANONICAL_REASONS[LedgerOperation.SUPERSEDE]
assert OPERATOR_RETRACTION in CANONICAL_REASONS[LedgerOperation.RETRACT]

CORRECTION_REASONS: dict[str, frozenset] = {
    ACTION_RETRACT: frozenset(CANONICAL_REASONS[LedgerOperation.RETRACT]),
    ACTION_EDIT: frozenset({CORRECTED_EXTRACTION}),
    ACTION_MERGE: frozenset({CORRECTED_EXTRACTION}),
    ACTION_VISIBILITY: frozenset({EXPLICIT_VISIBILITY_OVERRIDE}),
}

DEFAULT_REASON: dict[str, str] = {
    ACTION_RETRACT: OPERATOR_RETRACTION,
    ACTION_EDIT: CORRECTED_EXTRACTION,
    ACTION_MERGE: CORRECTED_EXTRACTION,
    ACTION_VISIBILITY: EXPLICIT_VISIBILITY_OVERRIDE,
}

#: Lo que el writer exige para escribir campos de EDICION (nombre/tipo/alias).
EDIT_REASONS = CORRECTION_REASONS[ACTION_EDIT]
#: Lo que el writer exige para cambiar la visibilidad de algo ya escrito.
VISIBILITY_REASONS = CORRECTION_REASONS[ACTION_VISIBILITY]
#: Lo que el writer exige para un `status=RETRACTED`.
RETRACT_REASONS = CORRECTION_REASONS[ACTION_RETRACT]


def reason_for(action: str, requested: str | None = None) -> str:
    """El motivo de catalogo para `action`; `requested` solo si esta admitido."""
    admitidos = CORRECTION_REASONS.get(action)
    if admitidos is None:
        raise ValueError(f"accion de correccion desconocida: {action!r}")
    if requested is None or requested == "":
        return DEFAULT_REASON[action]
    if requested not in admitidos:
        raise ValueError(
            f"motivo {requested!r} no admitido para {action}: {sorted(admitidos)}"
        )
    return requested


__all__ = [
    "ACTION_RETRACT",
    "ACTION_EDIT",
    "ACTION_MERGE",
    "ACTION_VISIBILITY",
    "EXPLICIT_VISIBILITY_OVERRIDE",
    "CORRECTED_EXTRACTION",
    "OPERATOR_RETRACTION",
    "CORRECTION_REASONS",
    "DEFAULT_REASON",
    "EDIT_REASONS",
    "VISIBILITY_REASONS",
    "RETRACT_REASONS",
    "reason_for",
]
