"""Material de prueba de una bóveda declarada y autorizada.

Sin bóveda declarada (`uso.con_uso`), ningún proveedor externo recibe nada: las pruebas que envían a un externo
simulado lo hacen, como el worker, con material de una bóveda para la que el proveedor está autorizado."""
from __future__ import annotations

import pytest

from s9k_integracion.uso import con_uso

BOVEDA = "boveda-prueba"


def autorizadas(*pids: str) -> dict[str, frozenset[str]]:
    return {p: frozenset({BOVEDA}) for p in pids}


@pytest.fixture
def en_boveda():
    with con_uso(quien="prueba", vault_id=BOVEDA):
        yield BOVEDA
