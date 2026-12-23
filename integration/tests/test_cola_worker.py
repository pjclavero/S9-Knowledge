"""Cola y worker de ingesta con dobles de motor y escritor (sin modelos ni Neo4j), sobre árboles temporales."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from s9k_contrato.conocimiento import BatchMetrics, BatchOutcome, EngineInfo, KnowledgeBatch
from s9k_contrato.ejecucion import JobState
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import PublicationReceipt, PublicationState
from s9k_contrato.version import CONTRACT_VERSION

from s9k_integracion import recursos
from s9k_integracion.administracion_proveedores import NO_ES_EVALUACION
from s9k_integracion.errores import ConfiguracionInvalida
from s9k_integracion.cola import Cola
from s9k_integracion.errores import ParadaFinal
from s9k_integracion.worker import SALIDA_PARADA, Worker, hash_fichero

TEXTO = ("Ana vive en Roma con su hermano.\n\nEl hermano de Ana trabaja en el puerto.\n\n"
         "En invierno los dos viajan a Nápoles.\n\nAllí visitan a su tía cada año.")


class Muerte(BaseException):
    """El proceso muere (SIGKILL, OOM): nada lo captura."""


class MotorDoble:
    name, version = "doble-cola", "0"

    def __init__(self, al_llamar=None):
        self.llamadas, self.al_llamar = [], al_llamar

    def process(self, chunks, ctx):
        self.llamadas.append([c.chunk_id for c in chunks])
        if self.al_llamar:
            self.al_llamar(len(self.llamadas))
        ids = [c.chunk_id for c in chunks]
        return KnowledgeBatch(
            schema_version=CONTRACT_VERSION, batch_id=derive_id("bat", ctx.vault_id, ctx.job_id, *ids),
            vault_id=ctx.vault_id, run_id=ctx.run_id, job_id=ctx.job_id, config_snapshot_id=ctx.config_snapshot_id,
            engine=EngineInfo(name=self.name, version=self.version), created_at=datetime.now(timezone.utc),
            chunk_ids_processed=ids, ambito=ctx.ambito, outcome=BatchOutcome.completo_sin_hechos,
            metrics=BatchMetrics(chunks_received=len(ids), chunks_processed=len(ids), chunks_pending=0,
                                 chunks_failed=0, wall_seconds=0, mentions=0, entities_new=0, entities_linked=0))


class EscritorDoble:
    """Idempotente por fragmento, como exige el contrato. `morir`: (n.º de publicación, "antes"|"despues")."""

    def __init__(self, morir=None):
        self.publicados: dict[str, int] = {}
        self.llamadas, self.morir = 0, morir

    def publish(self, batch, chunks=None):
        self.llamadas += 1
        assert chunks is not None and set(chunks) == set(batch.chunk_ids_processed)
        if self.morir == (self.llamadas, "antes"):
            raise Muerte
        for c in batch.chunk_ids_processed:
            self.publicados[c] = self.publicados.get(c, 0) + 1
        if self.morir == (self.llamadas, "despues"):
            raise Muerte                              # escrito en el grafo, sin confirmar en la cola
        return PublicationReceipt(
            schema_version=CONTRACT_VERSION, receipt_id=derive_id("rcp", batch.vault_id, batch.batch_id),
            batch_id=batch.batch_id, vault_id=batch.vault_id, state=PublicationState.publicado, entities_created=0,
            entities_updated=0, claims_written=0, claims_unchanged=0, claims_superseded=0, objects_pending_review=0,
            objects_not_published=0, confirmed_chunk_ids=list(batch.chunk_ids_processed), graph_revision=self.llamadas,
            published_at=datetime.now(timezone.utc))


@pytest.fixture
def entorno(tmp_path):
    raiz = tmp_path / "montaje"
    (raiz / "BovedaA" / "notas").mkdir(parents=True)
    doc = raiz / "BovedaA" / "notas" / "a.txt"
    doc.write_text(TEXTO, encoding="utf-8")
    reloj = [1000.0]
    cola = Cola(tmp_path / "estado" / "cola.db", reloj=lambda: reloj[0])
    job = cola.encolar("boveda-a", "BovedaA", "notas/a.txt", hash_fichero(doc))
    return raiz, cola, job, reloj, doc


def _worker(raiz, cola, motor, escritor, **kw):
    kw.setdefault("evaluacion", NO_ES_EVALUACION)
    return Worker(cola=cola, raiz=raiz, escritor=escritor, fabrica_motor=lambda: motor, latido_s=3600,
                  max_caracteres=60, **kw)


def test_un_documento_se_procesa_por_fragmentos_y_termina_honesto(entorno):
    raiz, cola, job, _, _ = entorno
    assert cola.encolar("boveda-a", "BovedaA", "notas/a.txt", cola.trabajo(job)["source_hash"]) == job   # idempotente
    motor, escritor = MotorDoble(), EscritorDoble()
    assert _worker(raiz, cola, motor, escritor).ejecutar(espera_s=0) == 0
    p = cola.progreso(job)
    assert p.state == JobState.completo_sin_hechos and p.chunks_total == len(motor.llamadas) >= 3
    assert p.chunks_processed == p.chunks_total and p.percent == 100.0
    assert all(n == 1 for n in escritor.publicados.values()) and len(escritor.publicados) == p.chunks_total


@pytest.mark.parametrize("cuando", ["antes", "despues"])
def test_un_reinicio_en_cualquier_punto_no_duplica_ni_pierde(entorno, cuando):
    raiz, cola, job, reloj, _ = entorno
    escritor = EscritorDoble(morir=(2, cuando))
    with pytest.raises(Muerte):
        _worker(raiz, cola, MotorDoble(), escritor, worker_id="w1").una_vuelta()
    assert cola.trabajo(job)["estado"] == "ejecutando"          # el proceso murió con el trabajo en la mano
    reloj[0] += 10_000                                          # sin latido: huérfano
    escritor.morir = None
    motor2 = MotorDoble()
    w2 = _worker(raiz, cola, motor2, escritor, worker_id="w2")
    assert w2.ejecutar(espera_s=0) == 0
    p = cola.progreso(job)
    assert p.state == JobState.completo_sin_hechos and cola.trabajo(job)["intentos"] == 1
    assert len(escritor.publicados) == p.chunks_total                         # nada se pierde
    assert len(motor2.llamadas) == p.chunks_total - 1                         # lo confirmado no se repite
    repetidos = [c for c, n in escritor.publicados.items() if n > 1]
    assert repetidos == ([] if cuando == "antes" else [motor2.llamadas[0][0]])  # una vez, absorbida por idempotencia
    assert not cola.latido(job, "w1") and not cola.terminar(job, "w1", JobState.fallido)   # el viejo no lo toca


def test_parada_de_emergencia_deja_el_trabajo_reanudable_y_no_se_relanza_sola(entorno, tmp_path):
    raiz, cola, job, reloj, doc = entorno
    reloj[0] += 1                                               # encolado después: se reclama después
    otro = cola.encolar("boveda-a", "BovedaA", "notas/b.txt", "sha256:" + "0" * 64)

    def parar(n):
        if n == 2:
            raise recursos.parada_definitiva("guarda_emergencia: prueba")
    motor, escritor = MotorDoble(parar), EscritorDoble()
    assert _worker(raiz, cola, motor, escritor).ejecutar(espera_s=0) == SALIDA_PARADA
    t, p = cola.trabajo(job), cola.progreso(job)
    assert p.state == JobState.parcial and t["requiere_decision"] == 1 and p.chunks_processed == 1
    assert [i.code for i in p.issues] == ["parada_emergencia"]
    assert cola.trabajo(otro)["estado"] == "pendiente"         # el worker paró: no reclamó nada más
    # Revisión de ad2066d9 (3): la parada es GLOBAL y persistente. Ningún worker reclama nada, ni otro trabajo,
    # ni tras relanzar el proceso, hasta que una persona la levante con autor y motivo.
    assert cola.reclamar("w9") is None and cola.parada()["job_id"] == job
    recursos.reiniciar_proceso()                               # proceso relanzado SIN decisión
    motor_sin_decision = MotorDoble()
    assert _worker(raiz, cola, motor_sin_decision, escritor).ejecutar(espera_s=0) == SALIDA_PARADA
    assert motor_sin_decision.llamadas == [] and cola.trabajo(otro)["estado"] == "pendiente"
    with pytest.raises(ValueError, match="autor y motivo"):
        cola.levantar_parada(autor="", motivo="x")
    assert cola.levantar_parada(autor="operador", motivo="guarda revisada")["job_id"] == job
    cont = cola.reanudar(job)
    motor2 = MotorDoble()
    _worker(raiz, cola, motor2, escritor).ejecutar(max_vueltas=2, espera_s=0)
    assert cola.progreso(cont).state == JobState.completo_sin_hechos
    assert len(motor2.llamadas) == cola.progreso(cont).chunks_total - 1        # solo lo que faltaba
    assert cola.trabajo(otro)["estado"] != "pendiente"                          # la cola volvió a funcionar
    assert cola.progreso(cont).continuation_of == job


def test_cancelacion_plazo_huerfanos_sin_intentos_y_documento_cambiado(entorno):
    raiz, cola, job, reloj, doc = entorno
    motor = MotorDoble(lambda n: cola.pedir_cancelacion(job) if n == 1 else None)
    _worker(raiz, cola, motor, EscritorDoble()).una_vuelta()
    p = cola.progreso(job)
    assert p.state == JobState.cancelado and p.chunks_processed == 1 and p.chunks_pending == p.chunks_total - 1
    # Plazo agotado: lo pendiente queda en una continuación encolada sola (no es una parada de emergencia).
    j2 = cola.encolar("boveda-a", "BovedaA", "notas/a.txt", hash_fichero(doc), continuacion_de=job)
    _worker(raiz, cola, MotorDoble(), EscritorDoble(), plazo_s=0).una_vuelta()
    assert cola.progreso(j2).state == JobState.parcial and cola.progreso(j2).issues[0].code == "plazo_agotado"
    cont = cola.reclamar("w")
    assert cont["continuacion_de"] == j2
    # Huérfano sin intentos: fallido con su motivo, nunca perdido.
    j3 = cola.encolar("boveda-a", "BovedaA", "notas/c.txt", "sha256:" + "1" * 64, max_intentos=1)
    assert cola.reclamar("w")["job_id"] == j3
    reloj[0] += 10_000
    assert j3 in cola.liberar_huerfanos(300)
    assert cola.trabajo(j3)["estado"] == "fallido"
    assert cola.pedir_cancelacion(cont["job_id"]) == "cancelado"   # vuelta a la cola: se cancela antes de empezar
    # Documento cambiado desde que se encoló: no se procesa la versión equivocada.
    j4 = cola.encolar("boveda-a", "BovedaA", "notas/a.txt", "sha256:" + "2" * 64)
    _worker(raiz, cola, MotorDoble(), EscritorDoble()).una_vuelta()
    assert cola.progreso(j4).state == JobState.fallido and cola.progreso(j4).issues[0].code == "documento_cambiado"


def test_un_worker_viejo_no_toca_un_trabajo_reasignado(entorno):
    _, cola, job, reloj, _ = entorno
    assert cola.reclamar("viejo")["job_id"] == job
    reloj[0] += 10_000
    assert cola.liberar_huerfanos(300) == [job]
    assert cola.reclamar("nuevo")["job_id"] == job
    assert not cola.latido(job, "viejo") and not cola.terminar(job, "viejo", JobState.fallido)
    assert cola.latido(job, "nuevo") and cola.trabajo(job)["bloqueado_por"] == "nuevo"


def test_el_worker_declara_la_evaluacion_de_su_configuracion(entorno):
    raiz, cola, job, _, _ = entorno
    with pytest.raises(TypeError):
        Worker(cola=cola, raiz=raiz, escritor=EscritorDoble())             # sin valor por defecto
    with pytest.raises(ConfiguracionInvalida):
        _worker(raiz, cola, MotorDoble(), EscritorDoble(), evaluacion="")

    class Administracion:
        pedidas = []

        def construir(self, *, evaluacion):
            self.pedidas.append(evaluacion)
            return object()
    adm = Administracion()
    _worker(raiz, cola, MotorDoble(), EscritorDoble(), evaluacion="H1", administracion=adm).ejecutar(espera_s=0)
    assert adm.pedidas == ["H1"] and cola.progreso(job).state == JobState.completo_sin_hechos


def _leer_con_paginas_sin_leer(monkeypatch, sin_texto=(), ocr_fallidas=None, ilegibles=(), vaciar=False,
                               parada=False):
    """Sustituye la lectura: el texto del fichero con páginas que no se pudieron leer (sin OCR real)."""
    from s9k_integracion import documentos

    real = documentos.leer_fuente

    def leer(ruta, *, nombre, **kw):
        if parada:
            raise recursos.parada_definitiva("guarda_emergencia: durante el OCR")
        d = real(ruta, nombre=nombre, **kw)
        if vaciar:
            d.texto, d.tramos = "", []
        d.paginas = 5
        d.paginas_sin_texto, d.paginas_ilegibles = list(sin_texto), list(ilegibles)
        d.paginas_ocr_fallidas = dict(ocr_fallidas or {})
        return d
    monkeypatch.setattr(documentos, "leer_fuente", leer)


def test_paginas_sin_leer_dejan_el_trabajo_parcial_con_una_incidencia_por_pagina(entorno, monkeypatch):
    """Revisión de ad2066d9 (1): páginas sin texto, con OCR fallido o ilegibles nunca dan un trabajo completo."""
    raiz, cola, job, _, _ = entorno
    _leer_con_paginas_sin_leer(monkeypatch, sin_texto=[2, 4], ocr_fallidas={4: "OCR_FUERA_DE_PLAZO"}, ilegibles=[5])
    motor = MotorDoble()
    _worker(raiz, cola, motor, EscritorDoble()).una_vuelta()
    p = cola.progreso(job)
    assert p.state == JobState.parcial and p.chunks_failed == 3 and p.percent < 100
    paginas = [i for i in p.issues if i.code.startswith("pagina_")]
    assert [(i.code, i.message_es) for i in paginas] == [
        ("pagina_sin_texto", "página 2: sin texto leído"),
        ("pagina_ocr_fallido", "página 4: OCR fallido (OCR_FUERA_DE_PLAZO)"),
        ("pagina_ilegible", "página 5: ilegible")]
    assert motor.llamadas                                     # lo legible sí se procesó


def test_sin_ningun_texto_legible_el_trabajo_falla(entorno, monkeypatch):
    raiz, cola, job, _, _ = entorno
    _leer_con_paginas_sin_leer(monkeypatch, sin_texto=[1, 2, 3, 4, 5], vaciar=True)
    motor = MotorDoble()
    _worker(raiz, cola, motor, EscritorDoble()).una_vuelta()
    p = cola.progreso(job)
    assert p.state == JobState.fallido and p.issues[0].code == "sin_texto_legible" and motor.llamadas == []
    assert len([i for i in p.issues if i.code == "pagina_sin_texto"]) == 5


def test_parada_durante_la_lectura_cierra_el_trabajo_y_detiene_la_cola(entorno, monkeypatch):
    """Revisión de ad2066d9 (2): una ParadaFinal en la lectura o el OCR cierra el trabajo como la del motor."""
    raiz, cola, job, _, _ = entorno
    _leer_con_paginas_sin_leer(monkeypatch, parada=True)
    motor = MotorDoble()
    assert _worker(raiz, cola, motor, EscritorDoble()).ejecutar(espera_s=0) == SALIDA_PARADA
    t = cola.trabajo(job)
    assert t["estado"] == "parcial" and t["requiere_decision"] == 1 and t["bloqueado_por"] is None
    assert cola.progreso(job).issues[-1].code == "parada_emergencia" and cola.parada() is not None
    assert motor.llamadas == [] and cola.reclamar("otro") is None
