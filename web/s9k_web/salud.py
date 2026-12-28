"""Preguntar a la vez a cada parte de la instalación, sin esperar más de un plazo por ninguna."""
from __future__ import annotations

import threading
from concurrent.futures import Future, wait
from typing import Any, Callable, Mapping

PLAZO_S = 5.0


class Sondas:
    """Una pregunta que se queda colgada sigue en su hilo hasta que acabe: mientras, no se repite. Así recargar la página no acumula hilos."""

    def __init__(self) -> None:
        self._en_curso: dict[str, Future[Any]] = {}
        self._cerrojo = threading.Lock()

    def preguntar(self, preguntas: Mapping[str, Callable[[], Any]], sin_respuesta: Any = None) -> dict[str, Any]:
        """Lo que contesta cada una, o `sin_respuesta` si no lo ha hecho a tiempo."""
        with self._cerrojo:
            suyas = {n: self._en_curso.get(n) or self._empezar(n, f) for n, f in preguntas.items()}
        hechas = wait(suyas.values(), timeout=PLAZO_S).done
        return {n: x.result() if x in hechas else sin_respuesta for n, x in suyas.items()}

    def _empezar(self, nombre: str, pregunta: Callable[[], Any]) -> Future[Any]:
        x: Future[Any] = Future()
        self._en_curso[nombre] = x

        def hacer() -> None:
            try:
                r, fallo = pregunta(), None
            except BaseException as e:
                r, fallo = None, e
            with self._cerrojo:
                del self._en_curso[nombre]
            if fallo is None:
                x.set_result(r)
            else:
                x.set_exception(fallo)
        threading.Thread(target=hacer, name="s9k-salud", daemon=True).start()
        return x
