"""Control del worker para la web: procesar documento o bóveda sin duplicar, progreso real y pausa (≠ parada)."""
from __future__ import annotations

import os
import time

from s9k_contrato.ejecucion import JobState

from s9k_integracion.cola import Cola
from s9k_integracion.control_worker import ControlWorker
from s9k_integracion.lector_bovedas import LectorBovedas
from s9k_integracion.worker import hash_fichero

from test_cola_worker import TEXTO, EscritorDoble, MotorDoble, _worker

VIEJO = time.time() - 3600


def _escribir(p, texto):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(texto, encoding="utf-8")
    os.utime(p, (VIEJO, VIEJO))


def _montaje(tmp_path):
    raiz = tmp_path / "montaje"
    _escribir(raiz / "boveda-a" / "notas" / "uno.md", TEXTO)
    _escribir(raiz / "boveda-a" / "dos.txt", "La barca cruza el río al alba.\n\nEl barquero cobra una moneda.")
    _escribir(raiz / "boveda-b" / "tres.txt", "En la plaza hay un pozo antiguo.")
    cola = Cola(tmp_path / "estado" / "cola.db")
    lector = LectorBovedas(raiz, tmp_path / "estado" / "inventario.db", estable_s=60)   # sin cola: solo inventario
    lector.pasada(), lector.pasada()                                                  # dos pasadas: estables
    return raiz, cola, lector, ControlWorker(lector, cola)


def test_procesar_una_boveda_encola_solo_lo_nuevo_o_cambiado_y_el_progreso_es_el_real(tmp_path):
    raiz, cola, lector, control = _montaje(tmp_path)
    r = control.procesar_boveda("boveda-a")
    assert len(r["encolados"]) == 2 and (r["ya_en_cola"], r["ya_procesados"]) == (0, 0)
    uno = next(d for d in lector.documentos("boveda-a").values() if d["ruta"] == "notas/uno.md")["document_id"]
    assert control.procesar_documento("boveda-a", uno)["resultado"] == "ya_en_cola"         # sin duplicar
    assert control.procesar_boveda("boveda-a")["ya_en_cola"] == 2 and len(cola.trabajos()) == 2
    assert control.procesar_documento("boveda-a", "doc_inexistente")["resultado"] == "desconocido"
    antes = control.progreso_boveda("boveda-a")
    assert antes["por_estado"] == {"pendiente": 2} and antes["documentos_sin_fragmentar"] == 2

    motor = MotorDoble()
    assert _worker(raiz, cola, motor, EscritorDoble()).ejecutar(espera_s=0) == 0
    p = control.progreso_boveda("boveda-a")
    assert p["por_estado"] == {"completo_sin_hechos": 2} and p["documentos_sin_fragmentar"] == 0
    assert p["fragmentos_total"] == p["fragmentos_confirmados"] == len(motor.llamadas) >= 3
    assert p["fragmentos_pendientes"] == p["fragmentos_fallidos"] == 0
    assert control.procesar_documento("boveda-a", uno)["resultado"] == "ya_procesado"

    _escribir(raiz / "boveda-a" / "dos.txt", "La barca ya no cruza: el río va crecido.")          # cambia uno
    lector.pasada(), lector.pasada()
    r = control.procesar_boveda("boveda-a")
    assert len(r["encolados"]) == 1 and r["ya_procesados"] == 1
    d = control.progreso_documento("boveda-a", r["encolados"][0]["document_id"])
    assert (d["estado"], d["revision"], d["fragmentos_total"]) == ("pendiente", 2, None)   # aún no se sabe: None
    assert {t["vault_id"] for t in cola.trabajos()} == {"boveda-a"} and len(cola.trabajos()) == 3   # la otra, intacta


def test_la_pausa_cede_entre_fragmentos_conserva_lo_hecho_y_no_es_una_parada(tmp_path):
    raiz, cola, lector, control = _montaje(tmp_path)
    (doc_b,) = control.procesar_boveda("boveda-b")["encolados"]
    uno = next(d for d in lector.documentos("boveda-a").values() if d["ruta"] == "notas/uno.md")
    job = control.procesar_documento("boveda-a", uno["document_id"])["job_id"]
    assert cola.trabajo(job)["source_hash"] == hash_fichero(raiz / "boveda-a" / "notas" / "uno.md")

    def pausa_a_mitad(n):
        if n == 2:                                                     # el 1.º es el de boveda-b
            cola.pausar(autor="operador", motivo="revisar la bóveda", vault_id="boveda-a")
    motor = MotorDoble(pausa_a_mitad)
    w = _worker(raiz, cola, motor, EscritorDoble())
    assert w.una_vuelta() == "completo_sin_hechos"                    # boveda-b, la más antigua, sin pausa
    assert w.una_vuelta() == JobState.pendiente.value                 # boveda-a: cede tras el primer fragmento
    t = cola.trabajo(job)
    assert (t["estado"], t["intentos"], t["requiere_decision"], t["bloqueado_por"]) == ("pendiente", 0, 0, None)
    assert control.progreso_documento("boveda-a", uno["document_id"])["fragmentos_confirmados"] == 1
    assert cola.reclamar("otro") is None                              # en pausa, nadie lo reclama
    assert w.ejecutar(espera_s=0) == 0 and cola.trabajo(job)["estado"] == "pendiente"   # nadie lo reclama; no es parada

    cola.pausar(autor="operador", motivo="mantenimiento")             # global
    cola.detener(None, "w", "guarda_emergencia: prueba")
    assert cola.quitar_pausa(autor="operador", motivo="revisada", vault_id="boveda-a")
    assert cola.en_pausa("boveda-a") and cola.reclamar("w") is None   # sigue la global (y la parada)
    assert cola.quitar_pausa(autor="operador", motivo="fin del mantenimiento")
    assert cola.parada() is not None and cola.reclamar("w") is None   # quitar la pausa no levanta la parada
    cola.levantar_parada(autor="operador", motivo="revisada", vistas=[x["n"] for x in cola.paradas()])
    llamadas = len(motor.llamadas)
    assert w.ejecutar(espera_s=0) == 0
    p = cola.progreso(job)
    assert p.state == JobState.completo_sin_hechos
    assert len(motor.llamadas) - llamadas == p.chunks_total - 1        # lo confirmado antes de la pausa no se repite
    assert [d["accion"] for d in cola.registro_decisiones()] == ["pausar", "pausar", "quitar_pausa", "quitar_pausa",
                                                                 "levantar_parada"]
    assert doc_b["job_id"] != job


def test_un_documento_cancelado_se_puede_volver_a_procesar_sin_repetir_lo_confirmado(tmp_path):
    """Cancelar no es terminar: pedirlo otra vez lo encola (como continuación del cancelado); repetir la petición
    no duplica, y lo que ya estaba confirmado no se vuelve a mandar al motor."""
    raiz, cola, lector, control = _montaje(tmp_path)
    uno = next(d for d in lector.documentos("boveda-a").values() if d["ruta"] == "notas/uno.md")["document_id"]
    primero = control.procesar_documento("boveda-a", uno)["job_id"]
    motor = MotorDoble(lambda n: cola.pedir_cancelacion(primero) if n == 2 else None)
    _worker(raiz, cola, motor, EscritorDoble()).una_vuelta()
    assert cola.trabajo(primero)["estado"] == "cancelado" and len(motor.llamadas) == 2
    r = control.procesar_documento("boveda-a", uno)
    assert r["resultado"] == "encolado" and r["job_id"] != primero and r["estado"] == "pendiente"
    assert cola.trabajo(r["job_id"])["continuacion_de"] == primero
    assert control.procesar_documento("boveda-a", uno) == {**r, "resultado": "ya_en_cola"}       # sin duplicar
    motor2 = MotorDoble()
    _worker(raiz, cola, motor2, EscritorDoble()).ejecutar(espera_s=0)
    assert cola.trabajo(r["job_id"])["estado"] == "completo_sin_hechos"
    assert len(motor2.llamadas) == cola.progreso(r["job_id"]).chunks_total - 1     # el confirmado no se repite


def test_procesar_la_boveda_no_revive_lo_cancelado_salvo_que_se_pida(tmp_path):
    """Lo que una persona canceló no vuelve a la cola al procesar la bóveda: consta documento a documento en
    `omitidos_cancelados` (sin recuento, para enseñar solo lo que cada uno ve) y no cuenta como procesado. Con
    `incluir_cancelados=True`, sí se encola. A quien no ve el documento no le llega nada (ni el número)."""
    raiz, cola, lector, control = _montaje(tmp_path)
    uno = next(d for d in lector.documentos("boveda-a").values() if d["ruta"] == "notas/uno.md")["document_id"]
    primero = control.procesar_documento("boveda-a", uno)["job_id"]
    assert cola.pedir_cancelacion(primero) == "cancelado"
    r = control.procesar_boveda("boveda-a")
    assert uno not in {e["document_id"] for e in r["encolados"]}
    assert r["omitidos_cancelados"] == [{"document_id": uno, "job_id": primero}]
    assert (r["ya_en_cola"], r["ya_procesados"]) == (0, 0) and len(r["encolados"]) == 1
    assert cola.trabajo(primero)["estado"] == "cancelado" and len(cola.trabajos()) == 2
    otro = control.procesar_boveda("boveda-a", puede_ver=lambda d: d != uno)     # quien no lo ve: ni rastro
    assert otro["omitidos_cancelados"] == [] and (otro["ya_en_cola"], otro["ya_procesados"]) == (1, 0)
    r = control.procesar_boveda("boveda-a", incluir_cancelados=True)
    (nuevo,) = r["encolados"]
    assert nuevo["document_id"] == uno and cola.trabajo(nuevo["job_id"])["continuacion_de"] == primero
    assert r["omitidos_cancelados"] == [] and r["ya_en_cola"] == 1
