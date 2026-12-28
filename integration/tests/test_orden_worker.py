"""Orden del worker (CLI): configuración por fichero, evaluación declarada, salida honesta y códigos."""
from __future__ import annotations

import json
import os
import time

import pytest

from s9k_integracion import orden_worker, recursos, vigilancia
from s9k_integracion.cola import Cola
from s9k_integracion.errores import DependenciaSistemaAusente
from s9k_integracion.escritor import EscritorCanonico
from s9k_integracion.escritor.neo4j_almacen import AlmacenNeo4j

from test_cola_worker import TEXTO, EscritorDoble, MotorDoble
from test_escritor_neo4j import PuertoGrabador

VIEJO = time.time() - 3600


class MotorParada(MotorDoble):
    def process(self, chunks, ctx):
        raise recursos.parada_definitiva("guarda_emergencia: prueba")


class EscritorSinConfirmar(EscritorDoble):
    def publish(self, batch, chunks=None):
        return super().publish(batch, chunks).model_copy(update={"confirmed_chunk_ids": []})


@pytest.fixture
def cfg(tmp_path):
    raiz = tmp_path / "montaje"
    (raiz / "Boveda").mkdir(parents=True)
    doc = raiz / "Boveda" / "a.txt"
    doc.write_text(TEXTO, encoding="utf-8")
    os.utime(doc, (VIEJO, VIEJO))
    c = {"raiz": str(raiz), "estado": str(tmp_path / "estado"), "evaluacion": "no-es-evaluacion",
         "motor": "test_cola_worker:MotorDoble",
         "estable_s": 60, "espera_s": 0, "latido_s": 3600, "max_caracteres": 60}
    yield c
    recursos.reiniciar_proceso()


def _main(tmp_path, c, *modo, capsys, escritor=None):
    f = tmp_path / "worker.json"
    f.write_text(json.dumps(c), encoding="utf-8")
    rc = orden_worker.main(["--config", str(f), *(modo or ["--una-pasada"])],
                           escritor=escritor if escritor is not None else EscritorDoble())
    return rc, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_dos_pasadas_procesan_el_documento_estable(cfg, tmp_path, capsys):
    rc, r = _main(tmp_path, cfg, capsys=capsys)
    assert rc == 0 and r["ciclos"][0]["trabajos"] == {}                        # primera vista: aún no es estable
    rc, r = _main(tmp_path, cfg, capsys=capsys)
    assert rc == 0 and r["ciclos"][0]["sucesos"] == {"alta": 1}
    assert r["ciclos"][0]["trabajos"] == {"completo_sin_hechos": 1} and r["evaluacion"] == "no-es-evaluacion"


def test_trabajos_incompletos_dan_salida_1_con_el_motivo(cfg, tmp_path, capsys):
    _main(tmp_path, cfg, capsys=capsys, escritor=EscritorSinConfirmar())
    rc, r = _main(tmp_path, cfg, capsys=capsys, escritor=EscritorSinConfirmar())
    assert rc == 1 and [x["motivo"] for x in r["ciclos"][0]["incompletos"]] == ["ningun_fragmento_confirmado"]


def test_parada_de_emergencia_sale_con_7_y_queda_pendiente_de_decision(cfg, tmp_path, capsys):
    cfg["motor"] = "test_orden_worker:MotorParada"
    _main(tmp_path, cfg, capsys=capsys)
    rc, r = _main(tmp_path, cfg, capsys=capsys)
    assert rc == 7 and r["pendientes_de_decision"]["trabajos"] == 1 and "guarda_emergencia" in r["parada"]


def test_con_la_parada_en_pie_cada_arranque_sale_sin_preguntar_a_la_guarda_ni_tocar_la_cola(cfg, tmp_path, capsys, monkeypatch):
    """systemd lo arranca cada minuto también tras un 7: no puede leer nada, añadir otra parada ni gastar intentos."""
    _main(tmp_path, {**cfg, "motor": "test_orden_worker:MotorParada"}, capsys=capsys)
    assert _main(tmp_path, {**cfg, "motor": "test_orden_worker:MotorParada"}, capsys=capsys)[0] == 7
    cola = Cola(tmp_path / "estado" / "cola.db")
    otro = cola.encolar("boveda-a", "Boveda", "otro.txt", "sha256:" + "0" * 64)     # y hay algo que podría reclamar
    antes, usos = (cola.paradas(), cola.trabajos()), []
    monkeypatch.setenv(vigilancia.VARIABLE_GUARDA, "true")
    monkeypatch.setattr(vigilancia, "consultar_guarda", lambda *a, **k: usos.append(1) or {"configurada": True, "permitido": True, "motivo": ""})
    for _ in range(2):
        recursos.reiniciar_proceso()
        assert _main(tmp_path, cfg, "--continuo", capsys=capsys)[0] == 7
    assert (cola.paradas(), cola.trabajos()) == antes and len(antes[0]) == 1 and usos == [] and cola.trabajo(otro)["iniciado"] is None


class PuertoDelWorker(PuertoGrabador):
    def __init__(self, esquema=True, falla=None):
        super().__init__(esquema)
        self.falla, self.cerrado = falla, False

    def leer(self, trabajo):
        if self.falla is not None:
            raise self.falla
        return trabajo(self._ejecutar)

    def cerrar(self):
        self.cerrado = True


@pytest.mark.parametrize("puerto, dice", [
    (PuertoDelWorker(esquema=False), "s9k_integracion.escritor.preparar_esquema"),
    (PuertoDelWorker(falla=PermissionError("bolt://direccion-privada")), "PermissionError")])
def test_sin_poder_publicar_no_se_empieza(cfg, tmp_path, capsys, puerto, dice):
    """Sale con 2 antes de leer documentos o de cargar el motor, y sin repetir lo que diga el controlador."""
    cfg["motor"] = "no_existe:motor"
    rc, r = _main(tmp_path, cfg, capsys=capsys, escritor=EscritorCanonico(AlmacenNeo4j(puerto)))
    assert rc == 2 and dice in r["error"] and "privada" not in r["error"]
    assert puerto.cerrado and not (tmp_path / "estado").exists() and all(q.startswith("SHOW") for q, _ in puerto.sentencias)


def test_con_el_esquema_completo_o_el_servidor_caido_si_se_empieza():
    """Caído, aún no se sabe: los trabajos esperan, como siempre, y se comprueba al publicar."""
    for puerto in (PuertoDelWorker(), PuertoDelWorker(falla=ConnectionError())):
        EscritorCanonico(AlmacenNeo4j(puerto)).exigir_esquema()


@pytest.mark.parametrize("cambio", [
    {"api_key": "sk-secreto-de-prueba"}, {"escritor_opciones": {"token": "sk-secreto-de-prueba"}},
    {"evaluacion": None}, {"evaluacion": "H9"}, {"desconocido": 1}, {"estado": "DENTRO"},
    {"proveedores": "DENTRO"}, {"escritor": "os:system"}])
def test_configuracion_invalida_sale_con_2_sin_hacer_nada_ni_mostrar_secretos(cfg, tmp_path, capsys, cambio):
    c = {**cfg, **cambio}
    if c.get("evaluacion") is None:
        del c["evaluacion"]
    for campo in ("estado", "proveedores"):
        if c.get(campo) == "DENTRO":
            c[campo] = str(tmp_path / "montaje" / "Boveda" / f".{campo}")
    rc, r = _main(tmp_path, c, capsys=capsys)
    assert rc == 2 and "sk-secreto-de-prueba" not in json.dumps(r) and not (tmp_path / "estado").exists()


def test_la_linea_de_ordenes_no_acepta_otra_cosa(tmp_path, capsys):
    assert orden_worker.main(["--config", "x.json", "--una-pasada", "--token", "sk-x"]) == 2
    assert orden_worker.main(["--config", "x.json"]) == 2                     # hay que elegir el modo
    capsys.readouterr()


def test_sin_pdftotext_sale_con_3(cfg, tmp_path, capsys, monkeypatch):
    from s9k_integracion import documentos

    def falta():
        raise DependenciaSistemaAusente("falta pdftotext (paquete poppler-utils)")
    monkeypatch.setattr(documentos, "exigir_pdftotext", falta)
    rc, r = _main(tmp_path, cfg, capsys=capsys)
    assert rc == 3 and "pdftotext" in r["error"]


def test_continuo_repite_ciclos_y_para_con_la_orden(cfg):
    import threading
    parar = threading.Event()
    cfg_ok = cfg
    rc, r = orden_worker.ejecutar_orden(cfg_ok, continuo=True, parar=parar, ciclos_max=3, escritor=EscritorDoble())
    assert rc == 0 and len(r["ciclos"]) == 3 and r["ciclos"][1]["trabajos"] == {"completo_sin_hechos": 1}
    # Con la orden de parar dada, no se empieza ningún trabajo más (el pendiente sigue en la cola).
    from pathlib import Path

    from s9k_integracion.cola import Cola
    from s9k_integracion.worker import hash_fichero
    cola = Cola(Path(cfg["estado"]) / "cola.db")
    doc = Path(cfg["raiz"]) / "Boveda" / "b.txt"
    doc.write_text(TEXTO, encoding="utf-8")
    job = cola.encolar("boveda", "Boveda", "b.txt", hash_fichero(doc))
    assert cola.trabajo(job)["estado"] == "pendiente"
    parar.set()
    rc, r = orden_worker.ejecutar_orden(cfg_ok, continuo=True, parar=parar, escritor=EscritorDoble())
    assert r["detenido_por_senal"] and len(r["ciclos"]) == 1 and r["ciclos"][0]["trabajos"] == {}
    assert cola.trabajo(job)["estado"] == "pendiente"


def test_sin_escritor_de_b06_integrado_no_se_empieza(cfg, tmp_path, capsys):
    f = tmp_path / "worker.json"
    f.write_text(json.dumps(cfg), encoding="utf-8")
    assert orden_worker.main(["--config", str(f), "--una-pasada"]) == 2
    assert "B06" in json.loads(capsys.readouterr().out)["error"]



# ------------------------------------------------------------------ revisión de ad2066d9 (tanda 2)
def test_el_escritor_se_cierra_siempre_y_su_busqueda_llega_al_motor(cfg, tmp_path, monkeypatch):
    """(A4, A2-2) `cerrar()` al terminar, también si algo falla; el motor recibe `crear_lookup` del escritor."""
    from s9k_integracion import worker as mod_worker
    vistos = []
    real = mod_worker.Worker.busqueda

    def espia(self):
        vistos.append(r := real(self))
        return r
    monkeypatch.setattr(mod_worker.Worker, "busqueda", espia)
    esc = EscritorDoble()
    for _ in range(2):
        assert orden_worker.ejecutar_orden(cfg, continuo=False, escritor=esc)[0] == 0
    assert esc.cerrado == 2 and len(esc.lookups) == 1 and vistos and all(v is esc.lookups[0] for v in vistos)

    def rompe(*a, **k):
        raise RuntimeError("fallo no previsto")
    monkeypatch.setattr(orden_worker, "ciclo", rompe)
    with pytest.raises(RuntimeError):
        orden_worker.ejecutar_orden(cfg, continuo=False, escritor=esc)
    assert esc.cerrado == 3


def test_un_escritor_sin_busqueda_sobre_lo_publicado_no_arranca(cfg, tmp_path, capsys):
    class SinBusqueda(EscritorDoble):
        crear_lookup = None
    esc = SinBusqueda()
    rc, r = _main(tmp_path, cfg, capsys=capsys, escritor=esc)
    assert rc == 2 and "crear_lookup" in r["error"] and esc.cerrado == 1
