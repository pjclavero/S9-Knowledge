"""Punto único de carga pesada (`recursos.carga_pesada`): modelo generativo, Stanza (motor), OCR y embeddings.

Comprueba la parada definitiva, la exclusión Stanza/LLM dentro del proceso, la guarda (emergencia, ambigua y
denegación ordinaria, incluida la presión de la swap del hipervisor, con pausa acotada), la reserva del
coordinador y, por AST, que ningún sumidero de carga queda fuera de un `with carga_pesada(...)`."""
from __future__ import annotations

import ast
import os
import signal
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from s9k_integracion import ocr, recursos
from s9k_integracion.errores import ParadaFinal, RecursosInsuficientes
from s9k_integracion.recursos import Coordinador, carga_pesada

RAIZ = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _sin_pausas_reales(monkeypatch):
    """Una pausa no prevista falla al instante: un fallo inyectado debe ser rápido, no 20 min de espera."""
    monkeypatch.setattr(recursos, "time", SimpleNamespace(
        sleep=lambda s: pytest.fail(f"pausa real de {s} s no prevista"), time=time.time, monotonic=time.monotonic))


def _guarda(tmp_path, monkeypatch, salida, rc=1):
    """Guarda que deniega con `salida` mientras no exista el fichero `permiso`."""
    permiso = tmp_path / "permiso"
    g = tmp_path / "guarda.sh"
    g.write_text(f"#!/bin/sh\n[ -e '{permiso}' ] && exit 0\necho '{salida}'\nexit {rc}\n")
    g.chmod(0o700)
    monkeypatch.setenv("S9K_IA_GUARDA_CMD", str(g))
    monkeypatch.setenv("S9K_IA_GUARDA_EMERGENCIA", "motivos=[^ ]*bloqueo_manual")
    monkeypatch.setenv("S9K_IA_GUARDA_AMBIGUO", "motivos=sin_respuesta")
    return permiso


@pytest.mark.parametrize("salida,rc", [("DENEGADO motivos=swap_disco_63pct_umbral_50", 1),
                                       ("DENEGADO motivos=swap_in_80_pag_s_umbral_50", 3)])
def test_la_presion_de_la_swap_es_pausa_acotada_no_error(tmp_path, monkeypatch, salida, rc):
    permiso = _guarda(tmp_path, monkeypatch, salida, rc)
    pausas = []

    def dormir(s):                                   # durante la pausa la swap baja y la guarda permite
        pausas.append(s)
        permiso.write_text("")
    dentro = []
    with carga_pesada("ocr", "prueba", intervalo_s=60.0, dormir=dormir):
        dentro.append(True)
    assert dentro == [True] and pausas == [60.0] and recursos._PROCESO["parada"] is None
    permiso.unlink()                                 # ahora no cede: parada al superar 20 min en total
    pausas.clear()
    with pytest.raises(recursos.GuardaEnEspera, match="guarda_denegada_mas_de_20_min: guarda_denegada: salida"):
        with carga_pesada("llm", "prueba", intervalo_s=60.0, dormir=pausas.append):
            dentro.append(False)
    assert dentro == [True] and recursos._PROCESO["pausa_s"] == 20 * 60.0 and sum(pausas) == 19 * 60.0
    assert recursos._PROCESO["parada"] is None       # espera del entorno: no es parada definitiva del proceso


def test_emergencia_y_ambigua_persistente_paran_todo_el_proceso(tmp_path, monkeypatch):
    permiso = _guarda(tmp_path, monkeypatch, "DENEGADO motivos=prodguard,bloqueo_manual")
    with pytest.raises(ParadaFinal, match="guarda_emergencia"):
        with carga_pesada("stanza", "motor"):
            pytest.fail("no debe empezar")
    permiso.write_text("")                           # aunque la guarda vuelva a permitir, nada más empieza
    with pytest.raises(ParadaFinal, match="parada_definitiva_previa: guarda_emergencia"):
        with carga_pesada("embeddings", "modelo"):
            pytest.fail("no debe empezar")
    recursos.reiniciar_proceso()
    permiso.unlink()
    _guarda(tmp_path, monkeypatch, "DENEGADO motivos=sin_respuesta")
    pausas = []
    with pytest.raises(ParadaFinal, match="guarda_ambigua_persistente"):
        with carga_pesada("ocr", "pagina", intervalo_s=60.0, dormir=pausas.append):
            pytest.fail("no debe empezar")
    assert pausas == [60.0]                          # una sola espera


def test_ocr_no_ejecuta_tesseract_si_la_guarda_para(tmp_path, monkeypatch):
    _guarda(tmp_path, monkeypatch, "DENEGADO motivos=bloqueo_manual")
    llamadas = []
    monkeypatch.setattr(ocr, "_ejecutar", lambda argv, **k: llamadas.append(argv))
    motor = object.__new__(ocr.MotorOcr)
    motor.config, motor.tesseract = ocr.ConfigOcr(), "tesseract"
    with pytest.raises(ParadaFinal, match="guarda_emergencia"):
        motor._tsv(tmp_path / "x.png", 300)
    assert llamadas == []


@pytest.fixture
def coordinador(tmp_path, monkeypatch):
    for v in ("S9K_RESERVA_TIPO", "S9K_RESERVA_TICKET", "S9K_IA_GUARDA_CMD"):
        monkeypatch.delenv(v, raising=False)
    c = Coordinador(tmp_path / "cola", capacidad_mib=10**5, memoria=lambda: 10**6, rss=lambda pids: 0)
    recursos.usar_coordinador(c)
    return c


def _reservas(c):
    return sorted(r["tipo"] for r in c.estado()["reservas"])


def test_reserva_del_coordinador_y_exclusion_stanza_llm(coordinador, monkeypatch, tmp_path):
    with carga_pesada("ocr", "pagina"):              # el OCR reserva durante el bloque y suelta al salir
        with carga_pesada("ocr", "otra pagina"):     # otro hilo de OCR comparte la reserva
            assert _reservas(coordinador) == ["ocr"]
        assert _reservas(coordinador) == ["ocr"]
    assert _reservas(coordinador) == []
    with carga_pesada("stanza", "motor"):            # Stanza queda residente: la reserva dura lo que el proceso
        pass
    assert _reservas(coordinador) == ["stanza_coref"]
    with carga_pesada("ocr", "pagina"):              # la fase 1 ya cubre el OCR
        assert _reservas(coordinador) == ["stanza_coref"]
    with pytest.raises(ParadaFinal, match="exclusion_stanza_llm"):
        with carga_pesada("llm", "petición"):
            pytest.fail("no debe empezar")
    recursos.reiniciar_proceso()
    otro = Coordinador(tmp_path / "otra-cola", capacidad_mib=10**5, memoria=lambda: 10**6, rss=lambda pids: 0)
    t = otro.solicitar("fase_llm")                     # la reserva heredada es REAL y la sostiene este proceso
    otro.esperar(t, 5)
    recursos.usar_coordinador(otro)
    monkeypatch.setenv("S9K_RESERVA_TIPO", "fase_llm")
    monkeypatch.setenv("S9K_RESERVA_TICKET", str(t))
    with carga_pesada("llm", "petición"), carga_pesada("embeddings", "modelo"):
        pass                                         # cubiertos por la reserva del proceso: no se pide otra
    with pytest.raises(ParadaFinal, match="exclusion_stanza_llm"):
        with carga_pesada("stanza", "motor"):
            pytest.fail("no debe empezar")


def test_los_embeddings_cargados_antes_no_dejan_al_proceso_esperandose_a_si_mismo(coordinador):
    """Sin vigilancia solo cabe una reserva pesada: la de la fase LLM sustituye a la de los embeddings, que cubre."""
    coordinador.vigilancia = SimpleNamespace(evaluar=lambda estado, ahora: ([], {"vigilada": False}),
                                             enfriamiento_s=lambda vigilada: 0.0)
    with carga_pesada("embeddings", "modelo"):
        pass
    assert _reservas(coordinador) == ["sentence_transformers"]
    with carga_pesada("llm", "petición"), carga_pesada("embeddings", "búsqueda"):
        assert _reservas(coordinador) == ["fase_llm"]
    recursos.soltar_residente("embeddings")             # no es suya: la de la fase LLM sigue
    assert _reservas(coordinador) == ["fase_llm"]


def test_soltar_los_embeddings_deja_sitio_a_stanza(coordinador):
    with carga_pesada("embeddings", "modelo"):
        pass
    recursos.soltar_residente("embeddings")
    assert _reservas(coordinador) == []


def test_sin_coordinador_no_se_carga_nada(monkeypatch):
    for v in ("S9K_RESERVA_TIPO", "S9K_RESERVA_TICKET", "S9K_RECURSOS_DIR", "S9K_IA_GUARDA_CMD"):
        monkeypatch.delenv(v, raising=False)
    with pytest.raises(RecursosInsuficientes, match="sin coordinador de recursos"):
        with carga_pesada("embeddings", "modelo"):
            pytest.fail("no debe empezar")


# ------------------------------------------------------------------ ninguna ruta lo esquiva
def _nombre(f: ast.AST) -> str:
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""


def _en_carga(pila: list[ast.AST]) -> bool:
    return any(isinstance(n, ast.With) and any(isinstance(i.context_expr, ast.Call)
                                               and _nombre(i.context_expr.func) == "carga_pesada" for i in n.items)
               for n in pila)


def _sumidero(c: ast.Call, fichero: str, funcion: str) -> str | None:
    n = _nombre(c.func)
    a0 = c.args[0] if c.args else None
    if n in ("_post", "_pedir") and isinstance(a0, ast.Constant) and a0.value in ("/api/chat", "/api/generate"):
        cuerpo = c.args[1] if len(c.args) > 1 else None
        descarga = (isinstance(cuerpo, ast.Dict) and n == "_pedir"
                    and {getattr(k, "value", None): ast.unparse(v) for k, v in zip(cuerpo.keys, cuerpo.values)}
                    .items() >= {("keep_alive", "0")} and not {"prompt", "messages"}
                    & {getattr(k, "value", None) for k in cuerpo.keys})
        return None if descarga else "llm"
    if n in ("run", "Popen", "check_output", "call", "_ejecutar") and a0 is not None:
        t = ast.unparse(a0)
        pesado = "tesseract" in t or "pdftoppm" in t or (fichero == "ocr.py" and t.startswith("argv"))
        if pesado and "--version" not in t and "--list-langs" not in t:
            return "ocr"
    if fichero == "embeddings.py" and n in ("fabrica", "_fabrica_por_defecto"):
        return "embeddings"
    if n == "SentenceTransformer" and funcion != "_fabrica_por_defecto":
        return "embeddings fuera de la fábrica"
    if n == "import_module" or (fichero == "comprobacion.py" and funcion == "cargar_motor" and n == "obj"):
        return "motor (Stanza)"
    return None


def _recorrer(nodo, fichero, funcion, pila, out):
    if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
        funcion = nodo.name
    if isinstance(nodo, ast.Call):
        tipo = _sumidero(nodo, fichero, funcion)
        if tipo:
            out.append((tipo, f"{fichero}:{nodo.lineno}", _en_carga(pila)))
    if isinstance(nodo, (ast.Import, ast.ImportFrom)):
        mods = [a.name for a in nodo.names] + ([nodo.module] if isinstance(nodo, ast.ImportFrom) else [])
        if any((m or "").split(".")[0] == "stanza" for m in mods):
            out.append(("stanza importado fuera del motor", f"{fichero}:{nodo.lineno}", False))
        if any((m or "").split(".")[0] == "sentence_transformers" for m in mods) and funcion != "_fabrica_por_defecto":
            out.append(("embeddings (importa torch)", f"{fichero}:{nodo.lineno}", _en_carga(pila)))
    for hijo in ast.iter_child_nodes(nodo):
        _recorrer(hijo, fichero, funcion, pila + [nodo], out)


def test_ninguna_carga_pesada_esquiva_el_punto_unico():
    out: list[tuple[str, str, bool]] = []
    for ruta in sorted((RAIZ / "s9k_integracion").glob("*.py")) + sorted((RAIZ / "herramientas").glob("*.py")):
        _recorrer(ast.parse(ruta.read_text(encoding="utf-8")), ruta.name, "", [], out)
    sueltos = [(t, d) for t, d, dentro in out if not dentro]
    assert sueltos == []
    # El detector no es vacuo: encuentra los cuatro tipos de sumidero conocidos.
    assert {t for t, _, _ in out} >= {"llm", "ocr", "embeddings", "motor (Stanza)"}


def test_reserva_heredada_sin_respaldo_es_parada_grave(coordinador, monkeypatch, tmp_path):
    """Revisión de ad2066d9 (17): el entorno solo NOMBRA una reserva. Un ticket inventado, de otro tipo o de una
    reserva ya liberada (un nieto que sobrevive al hijo de `ejecutar`) no cubre nada: parada definitiva."""
    monkeypatch.setenv("S9K_RESERVA_TIPO", "evaluacion")
    monkeypatch.setenv("S9K_RESERVA_TICKET", "999")
    with pytest.raises(ParadaFinal, match="reserva_perdida"):
        with carga_pesada("ocr", "pagina"):
            pytest.fail("no debe empezar")
    recursos.reiniciar_proceso()
    t = coordinador.solicitar("evaluacion")
    coordinador.esperar(t, 5)
    monkeypatch.setenv("S9K_RESERVA_TICKET", str(t))
    with carga_pesada("ocr", "pagina"):              # viva y sostenida por este proceso: vale
        pass
    coordinador.liberar(t)                           # el hijo terminó: la reserva ya no existe
    with pytest.raises(ParadaFinal, match="reserva_perdida"):
        with carga_pesada("ocr", "otra pagina"):
            pytest.fail("no debe empezar")
    # Nieto real: `ejecutar` lanza un hijo que deja un proceso suelto; al terminar el hijo, la reserva se
    # libera y el nieto, con el entorno heredado, no puede cargar nada.
    recursos.reiniciar_proceso()
    nieto = tmp_path / "nieto.py"
    salida = tmp_path / "salida"
    nieto.write_text(
        "import os, sys, time\n"
        "if os.fork():\n    sys.exit(0)\n"
        "time.sleep(1.0)\n"
        "from s9k_integracion import recursos\n"
        "try:\n"
        "    with recursos.carga_pesada('ocr', 'nieto'):\n"
        "        r = 'CARGO'\n"
        "except recursos.ParadaFinal as e:\n"
        "    r = 'PARADA ' + str(e)\n"
        f"open({str(salida)!r}, 'w').write(r)\n")
    monkeypatch.delenv("S9K_RESERVA_TIPO")
    monkeypatch.delenv("S9K_RESERVA_TICKET")
    monkeypatch.setenv("S9K_RECURSOS_DIR", str(coordinador.directorio))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))
    previas = {x: signal.getsignal(x) for x in (signal.SIGTERM, signal.SIGINT)}
    try:
        assert recursos.ejecutar(coordinador, "evaluacion", [sys.executable, str(nieto)]) == 0
    finally:
        for x, h in previas.items():
            signal.signal(x, h)
    for _ in range(100):
        if salida.exists():
            break
        time.sleep(0.1)
    assert salida.read_text().startswith("PARADA reserva_perdida")
