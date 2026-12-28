"""Cola y worker de ingesta con dobles de motor y escritor (sin modelos ni Neo4j), sobre árboles temporales."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from s9k_contrato.conocimiento import BatchMetrics, BatchOutcome, EngineInfo, KnowledgeBatch
from s9k_contrato.ejecucion import JobState
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import PublicationReceipt, PublicationState, Rejection
from s9k_contrato.version import CONTRACT_VERSION

from s9k_integracion import recursos
from s9k_integracion.administracion_proveedores import NO_ES_EVALUACION
from s9k_integracion.errores import ConfiguracionInvalida
from s9k_integracion.cola import Cola, ParadasSinVer
from s9k_integracion.errores import EsquemaIncompleto, ParadaFinal
from s9k_integracion.worker import SALIDA_PARADA, Worker, hash_fichero

TEXTO = ("Ana vive en Roma con su hermano.\n\nEl hermano de Ana trabaja en el puerto.\n\n"
         "En invierno los dos viajan a Nápoles.\n\nAllí visitan a su tía cada año.")


class Muerte(BaseException):
    """El proceso muere (SIGKILL, OOM): nada lo captura."""


class MotorDoble:
    name, version = "doble-cola", "0"

    def __init__(self, al_llamar=None):
        self.llamadas, self.al_llamar, self.contextos = [], al_llamar, []

    def process(self, chunks, ctx):
        self.llamadas.append([c.chunk_id for c in chunks])
        self.contextos.append(ctx)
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
    """Idempotente por fragmento, como exige el contrato. `morir`: (n.º de publicación, "antes"|"despues").
    Ofrece la búsqueda sobre lo publicado (`crear_lookup`), el ámbito vigente (`ambitos`) y `cerrar`."""

    def __init__(self, morir=None, falla=None):
        self.publicados: dict[str, int] = {}
        self.llamadas, self.morir, self.falla = 0, morir, falla
        self.ambitos: dict[tuple[str, str], tuple] = {}
        self.lookups, self.cerrado, self.lotes = [], 0, []

    def crear_lookup(self, proveedores):
        self.lookups.append(lk := object())
        return lk

    def ambito_y_nivel(self, vault_id, document_id):
        return self.ambitos.get((vault_id, document_id), (None, None))

    def cerrar(self):
        self.cerrado += 1

    def publish(self, batch, chunks=None):
        self.llamadas += 1
        self.lotes.append(batch)
        if self.falla is not None:
            raise self.falla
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
    assert cola.trabajo(otro)["reintentos"] == 0 and cola.trabajo(otro)["iniciado"] is None   # nadie lo tocó
    with pytest.raises(ValueError, match="autor y motivo"):
        cola.levantar_parada(autor="", motivo="x", vistas=[1])
    (p,) = cola.paradas()
    assert [x["job_id"] for x in cola.levantar_parada(autor="operador", motivo="guarda revisada", vistas=[p["n"]])] == [job]
    cont = cola.reanudar(job, autor="operador", motivo="guarda revisada")
    motor2 = MotorDoble()
    _worker(raiz, cola, motor2, escritor).ejecutar(max_vueltas=2, espera_s=0)
    assert cola.progreso(cont).state == JobState.completo_sin_hechos
    assert len(motor2.llamadas) == cola.progreso(cont).chunks_total - 1        # solo lo que faltaba
    # La cola volvió a funcionar: `otro` se reclamó. Su fichero no existe, así que desde la tanda 2 es un fallo
    # PASAJERO (origen no disponible) y vuelve a la cola con espera: se comprueba que se reclamó, no su estado.
    assert cola.trabajo(otro)["iniciado"] is not None and cola.trabajo(otro)["reintentos"] == 1
    assert cola.progreso(otro).issues[-1].code == "origen_no_disponible"
    assert cola.progreso(cont).continuation_of == job


def test_cancelacion_plazo_huerfanos_sin_intentos_y_documento_cambiado(entorno):
    raiz, cola, job, reloj, doc = entorno
    motor = MotorDoble(lambda n: cola.pedir_cancelacion(job) if n == 2 else None)
    esc = EscritorDoble()
    _worker(raiz, cola, motor, esc).una_vuelta()
    p = cola.progreso(job)
    assert p.state == JobState.cancelado and p.chunks_processed == 1 and p.chunks_pending == p.chunks_total - 1
    # Pedida mientras trabajaba el motor: ese lote ya no se publica (una baja no se deshace por detrás).
    assert len(motor.llamadas) == 2 and esc.llamadas == 1
    # Plazo agotado: lo pendiente queda en una continuación encolada sola (no es una parada de emergencia).
    j2 = cola.encolar("boveda-a", "BovedaA", "notas/a.txt", hash_fichero(doc), continuacion_de=job)
    _worker(raiz, cola, MotorDoble(), EscritorDoble(), plazo_s=0, dir_reanudacion=raiz.parent / "reanudacion").una_vuelta()
    assert cola.progreso(j2).state == JobState.parcial and cola.progreso(j2).issues[0].code == "plazo_agotado"
    cont = cola.reclamar("w")
    assert cont["continuacion_de"] == j2
    # Huérfano sin intentos: fallido con su motivo, nunca perdido.
    j3 = cola.encolar("boveda-a", "BovedaA", "notas/c.txt", "sha256:" + "1" * 64, max_intentos=1)
    assert cola.reclamar("w")["job_id"] == j3
    reloj[0] += 10_000
    assert j3 in cola.liberar_huerfanos(300)
    assert cola.trabajo(j3)["estado"] == "fallido" and cola.trabajo(j3)["requiere_decision"] == 1
    assert cola.pedir_cancelacion(cont["job_id"]) == "cancelado"   # vuelta a la cola: se cancela antes de empezar
    # Documento cambiado desde que se encoló: no se procesa la versión equivocada.
    j4 = cola.encolar("boveda-a", "BovedaA", "notas/a.txt", "sha256:" + "2" * 64)
    _worker(raiz, cola, MotorDoble(), EscritorDoble()).una_vuelta()
    assert cola.progreso(j4).state == JobState.fallido and cola.progreso(j4).issues[0].code == "documento_cambiado"


def test_un_worker_viejo_no_toca_un_trabajo_reasignado(entorno):
    _, cola, job, reloj, _ = entorno
    viejo = cola.reclamar("w")["bloqueado_por"]
    reloj[0] += 10_000
    assert cola.liberar_huerfanos(300) == [job]
    nuevo = cola.reclamar("w")["bloqueado_por"]          # (9) el MISMO worker_id tras reiniciar: otra reclamación
    assert viejo != nuevo and viejo.startswith("w#") and nuevo.startswith("w#")
    assert not cola.latido(job, viejo) and not cola.terminar(job, viejo, JobState.fallido)
    assert not cola.latido(job, "w")
    assert cola.latido(job, nuevo) and cola.trabajo(job)["bloqueado_por"] == nuevo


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

        def huella_configuracion(self):             # como `AdministracionProveedores`: sin cambios en la web
            return "sin-cambios"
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


class _RechazoDeclarado(Exception):
    codigo = "FRAGMENTO_DISTINTO"


class EscritorQueNoConfirma(EscritorDoble):
    def __init__(self, estado):
        super().__init__()
        self.estado = estado

    def publish(self, batch, chunks=None):
        return super().publish(batch, chunks).model_copy(update={"state": self.estado, "confirmed_chunk_ids": [], "rejected": [
            Rejection(object_id=batch.batch_id, code="FRAGMENTO_DISTINTO", message_es="Ana vive en Roma")]})


@pytest.mark.parametrize("como, se_dice", [("recibo", True), ("excepción", True), ("en parte", False)])
def test_el_trabajo_dice_por_que_el_escritor_no_publico_un_lote(entorno, como, se_dice):
    """El código, sin el mensaje, que podría llevar algo del documento. De un lote publicado en parte, nada."""
    raiz, cola, job, _, _ = entorno
    esc = {"recibo": lambda: EscritorQueNoConfirma(PublicationState.rechazado),
           "excepción": lambda: EscritorDoble(falla=_RechazoDeclarado("Ana vive en Roma")),
           "en parte": lambda: EscritorQueNoConfirma(PublicationState.parcial)}[como]()
    motor = MotorDoble()
    _worker(raiz, cola, motor, esc).una_vuelta()
    p = cola.progreso(job)
    assert p.state == JobState.fallido and p.issues[0].code == "ningun_fragmento_confirmado"
    dicho = [i.message_es for i in p.issues if i.code == "lote_rechazado"]
    assert len(dicho) == (len(motor.llamadas) if se_dice else 0) and len(motor.llamadas) == esc.llamadas > 0      # uno por lote
    assert not se_dice or dicho[0] == "fragmento 0: el escritor no ha publicado el lote (FRAGMENTO_DISTINTO)"
    assert not any("Ana" in i.message_es or (not se_dice and "FRAGMENTO_DISTINTO" in i.message_es) for i in p.issues)


def test_sin_esquema_en_neo4j_se_detiene_la_cola_y_no_se_gasta_mas_inferencia(entorno):
    raiz, cola, job, reloj, doc = entorno
    reloj[0] += 1                                            # el segundo, después
    (doc.parent / "b.txt").write_text(TEXTO + "\n\nY vuelven.", encoding="utf-8")
    otro = cola.encolar("boveda-a", "BovedaA", "notas/b.txt", hash_fichero(doc.parent / "b.txt"))
    motor, esc = MotorDoble(), EscritorDoble(falla=EsquemaIncompleto("faltan en el servidor"))
    assert _worker(raiz, cola, motor, esc).ejecutar(espera_s=0) == SALIDA_PARADA
    assert (len(motor.llamadas), esc.llamadas) == (1, 1)
    t = cola.trabajo(job)
    assert t["estado"] == "parcial" and t["requiere_decision"] == 1 and cola.trabajo(otro)["estado"] == "pendiente"
    assert "preparar_esquema" in cola.parada()["motivo"] and cola.reclamar("otro") is None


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



# ------------------------------------------------------------------ revisión de ad2066d9 (tanda 2)
def test_un_fallo_pasajero_del_escritor_aplaza_sin_gastar_intentos_y_tiene_tope(entorno, monkeypatch):
    """(10) Escritor caído: el trabajo vuelve a la cola tras una espera creciente; agotado el tope, decisión."""
    from s9k_integracion import cola as mod_cola
    raiz, cola, job, reloj, _ = entorno
    monkeypatch.setattr(mod_cola, "MAX_REINTENTOS_PASAJEROS", 2)
    esc = EscritorDoble(falla=ConnectionError("grafo inaccesible"))
    w = _worker(raiz, cola, MotorDoble(), esc)
    esperas = []
    for _ in range(2):
        assert w.una_vuelta()
        t = cola.trabajo(job)
        assert (t["estado"], t["intentos"], t["requiere_decision"]) == ("pendiente", 0, 0)
        esperas.append(t["no_antes"] - reloj[0])
        assert cola.reclamar("otro") is None                   # aún no: respeta la espera
        reloj[0] = t["no_antes"]
    assert esperas[1] > esperas[0] > 0
    w.una_vuelta()
    t = cola.trabajo(job)
    assert (t["estado"], t["requiere_decision"]) == ("fallido", 1)
    assert cola.progreso(job).issues[-1].code == "reintentos_agotados"


def test_una_boveda_desmontada_aplaza_y_no_falla_el_trabajo(entorno):
    """(10, 16) Bóveda o documento ausentes: pasajero; no se marca fallido ni se gasta el trabajo."""
    raiz, cola, job, reloj, _ = entorno
    (raiz / "BovedaA").rename(raiz.parent / "fuera")
    _worker(raiz, cola, MotorDoble(), EscritorDoble()).una_vuelta()
    t = cola.trabajo(job)
    assert t["estado"] == "pendiente" and t["reintentos"] == 1
    assert cola.progreso(job).issues[-1].code == "origen_no_disponible"
    assert str(raiz) not in json.dumps([i.message_es for i in cola.progreso(job).issues])
    (raiz.parent / "fuera").rename(raiz / "BovedaA")
    reloj[0] = t["no_antes"]
    _worker(raiz, cola, MotorDoble(), EscritorDoble()).una_vuelta()
    assert cola.progreso(job).state == JobState.completo_sin_hechos


@pytest.mark.parametrize("caso", ["sin_progreso", "sin_reanudacion", "tope_de_continuaciones"])
def test_una_continuacion_sin_garantias_pide_decision_en_vez_de_encadenarse(entorno, monkeypatch, caso):
    """(11) Plazo agotado: solo se continúa si hubo progreso, queda tope y la lectura se conserva."""
    from s9k_integracion import worker as mod_worker
    raiz, cola, job, _, _ = entorno
    kw = {"plazo_s": 0, "dir_reanudacion": raiz.parent / "reanudacion"}
    if caso == "sin_reanudacion":
        kw.pop("dir_reanudacion")
    if caso == "tope_de_continuaciones":
        monkeypatch.setattr(mod_worker, "MAX_CONTINUACIONES", 0)
    escritor = EscritorDoble()
    if caso == "sin_progreso":
        escritor.publish = lambda batch, chunks=None: EscritorDoble.publish(escritor, batch, chunks).model_copy(
            update={"confirmed_chunk_ids": []})
    _worker(raiz, cola, MotorDoble(), escritor, **kw).una_vuelta()
    t = cola.trabajo(job)
    assert (t["estado"], t["requiere_decision"]) == ("parcial", 1)
    assert cola.progreso(job).issues[-1].code == caso
    assert len(cola.trabajos()) == 1                             # ninguna continuación encolada sola


def test_el_motor_recibe_el_ambito_publicado_y_la_busqueda_del_escritor(entorno):
    """(A2-1, A2-2) Ámbito y nivel vigentes = los publicados; nuevo = raíz y pendiente; lookup del escritor."""
    from s9k_contrato.comun import AmbitoRef
    from s9k_contrato.ids import ambito_raiz
    raiz, cola, job, _, doc = entorno
    esc, motor = EscritorDoble(), MotorDoble()
    w = _worker(raiz, cola, motor, esc, crear_lookup=esc.crear_lookup)
    w.una_vuelta()
    ctx = motor.contextos[0]
    assert ctx.ambito.ambito_id == ambito_raiz("boveda-a") and ctx.nivel_lote == "pendiente_clasificacion"
    assert ctx.lookup is esc.lookups[0] and len(esc.lookups) == 1
    document_id = cola.trabajo(job)["document_id"]
    partida = AmbitoRef(ambito_id=derive_id("amb", "boveda-a", "p"), nivel="partida",
                        cadena=[ambito_raiz("boveda-a"), derive_id("amb", "boveda-a", "c")])
    esc.ambitos[("boveda-a", document_id)] = (partida, "general")
    doc.write_text(TEXTO + "\n\nY vuelven en primavera.", encoding="utf-8")
    j2 = cola.encolar("boveda-a", "BovedaA", "notas/a.txt", hash_fichero(doc), document_id=document_id, revision=2)
    motor.contextos.clear()
    w.una_vuelta()
    assert cola.progreso(j2).state == JobState.completo_sin_hechos
    assert {(c.ambito.ambito_id, tuple(c.ambito.cadena), c.nivel_lote) for c in motor.contextos} == {
        (partida.ambito_id, tuple(partida.cadena), "general")}


def test_la_revision_entra_en_los_fragmentos_y_en_su_version(entorno):
    """(4) La misma versión del fichero en otra revisión no reutiliza lo hecho: se reprocesa entera."""
    raiz, cola, job, _, doc = entorno
    motor = MotorDoble()
    _worker(raiz, cola, motor, EscritorDoble()).una_vuelta()
    document_id, n = cola.trabajo(job)["document_id"], len(motor.llamadas)
    j3 = cola.encolar("boveda-a", "BovedaA", "notas/a.txt", hash_fichero(doc), document_id=document_id, revision=3)
    assert j3 != job
    esc = EscritorDoble()
    _worker(raiz, cola, motor, esc).una_vuelta()
    assert len(motor.llamadas) == 2 * n and cola.trabajo(j3)["chunking_version"].endswith("@r3")
    assert {c for lote in esc.lotes for c in lote.chunk_ids_processed}.isdisjoint(
        {c for lote in motor.llamadas[:n] for c in lote})


def test_un_latido_que_falla_suelta_el_trabajo_sin_cerrarlo(entorno, monkeypatch):
    """(12) Si el latido no puede escribirse, el worker deja de tratar el trabajo como suyo."""
    _, cola, job, _, _ = entorno
    from s9k_integracion import worker as mod_worker
    llamadas = []

    def latido(job_id, reclamacion):
        llamadas.append(job_id)
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(cola, "latido", latido)
    lt = mod_worker._Latido(cola, job, "w#x", 0.01)
    lt.start()
    lt.join(1)
    assert lt.perdido and llamadas and not lt.is_alive()


def test_un_huerfano_con_cancelacion_pedida_queda_cancelado(entorno):
    """(13) La cancelación pedida no se pierde cuando su worker muere."""
    _, cola, job, reloj, _ = entorno
    assert cola.reclamar("w")["job_id"] == job
    assert cola.pedir_cancelacion(job) == "ejecutando"
    reloj[0] += 10_000
    cola.liberar_huerfanos(300)
    assert cola.trabajo(job)["estado"] == "cancelado" and cola.reclamar("w") is None


def test_las_regiones_de_imagen_sin_leer_se_avisan(entorno, monkeypatch):
    """(menor) Las regiones por encima del tope por página no se callan: aviso con su página."""
    from s9k_integracion import documentos
    raiz, cola, job, _, _ = entorno
    real = documentos.leer_fuente

    def leer(ruta, *, nombre, **kw):
        d = real(ruta, nombre=nombre, **kw)
        d.informe_paginas = {3: {"regiones_sin_leer": 2}}
        return d
    monkeypatch.setattr(documentos, "leer_fuente", leer)
    _worker(raiz, cola, MotorDoble(), EscritorDoble()).una_vuelta()
    p = cola.progreso(job)
    (i,) = [x for x in p.issues if x.code == "regiones_sin_leer"]
    assert p.state == JobState.completo_sin_hechos and i.severity == "aviso" and "página 3" in i.message_es


def test_los_avisos_de_lectura_van_al_trabajo_una_sola_vez_aunque_se_reanude(entorno, monkeypatch):
    """Los avisos por página de la lectura (OCR) llegan a las incidencias del trabajo del documento, como avisos y una
    sola vez en toda la cadena: la continuación vuelve a leer el documento y no los repite. Lo mal formado no entra."""
    from s9k_integracion import documentos
    raiz, cola, job, _, _ = entorno
    real = documentos.leer_fuente
    avisos = [{"code": "pagina_confianza_baja", "message_es": "página 2: confianza baja", "pagina": 2},
              {"code": "casillas_no_buscadas", "message_es": "página 2: casillas sin buscar", "pagina": 2},
              {"code": None, "message_es": "sin código"}]

    def leer(ruta, *, nombre, **kw):
        d = real(ruta, nombre=nombre, **kw)
        d.avisos_paginas = avisos
        return d
    monkeypatch.setattr(documentos, "leer_fuente", leer)
    tic = iter(range(10**6))
    _worker(raiz, cola, MotorDoble(), EscritorDoble(), plazo_s=0.5, reloj=lambda: float(next(tic))).una_vuelta()
    t = cola.trabajo(job)
    assert (t["estado"], t["requiere_decision"]) == ("parcial", 1)          # plazo agotado, sin reanudación
    codigos = [x["code"] for x in json.loads(t["incidencias_json"])]
    assert codigos.count("pagina_confianza_baja") == codigos.count("casillas_no_buscadas") == 1 and None not in codigos
    (i,) = [x for x in cola.progreso(job).issues if x.code == "pagina_confianza_baja"]
    assert i.severity == "aviso" and "página 2" in i.message_es
    cont = cola.reanudar(job, autor="operador", motivo="seguir")
    _worker(raiz, cola, MotorDoble(), EscritorDoble()).ejecutar(espera_s=0)
    assert cola.trabajo(cont)["estado"] == "completo_sin_hechos"
    cadena = [x["code"] for j in (job, cont) for x in json.loads(cola.trabajo(j)["incidencias_json"])]
    assert cadena.count("pagina_confianza_baja") == cadena.count("casillas_no_buscadas") == 1


def test_el_fragmento_con_texto_dudoso_lo_dice_con_su_id(entorno, monkeypatch):
    """Texto OCR dudoso: cada fragmento que lo lleva tiene su aviso con su `chunk_id` (campo del contrato)."""
    import dataclasses

    from s9k_integracion import documentos
    raiz, cola, job, _, _ = entorno
    real = documentos.leer_fuente

    def leer(ruta, *, nombre, **kw):
        d = real(ruta, nombre=nombre, **kw)
        d.tramos = [dataclasses.replace(t, dudoso=True, pagina=t.pagina or 1) for t in d.tramos]
        return d
    monkeypatch.setattr(documentos, "leer_fuente", leer)
    _worker(raiz, cola, MotorDoble(), EscritorDoble()).ejecutar(espera_s=0)
    t = cola.trabajo(job)
    dudosos = [x for x in cola.progreso(job).issues if x.code == "fragmento_texto_dudoso"]
    assert len(dudosos) == t["fragmentos_total"] > 1 and all(x.severity == "aviso" for x in dudosos)
    assert len({x.chunk_id for x in dudosos} - {None}) == len(dudosos)


def test_cancelar_a_mitad_no_vuelve_a_llamar_al_motor(entorno):
    """La cancelación se mira antes de cada lote: lo ya publicado se queda y el motor no trabaja para nada más."""
    raiz, cola, job, _, _ = entorno

    class CancelaAlPublicar(EscritorDoble):
        def publish(self, batch, chunks=None):
            r = super().publish(batch, chunks)
            cola.pedir_cancelacion(job)                 # una persona cancela mientras se publica el primer lote
            return r
    motor = MotorDoble()
    _worker(raiz, cola, motor, CancelaAlPublicar()).una_vuelta()
    assert cola.trabajo(job)["estado"] == "cancelado" and len(motor.llamadas) == 1
    assert cola.progreso(job).chunks_processed == 1 and cola.progreso(job).chunks_total >= 3


def test_un_error_interno_del_escritor_se_dice_como_tal_y_pide_decision(entorno, caplog):
    """Un fallo del código (aquí un AttributeError del escritor) no se disfraza de fallo de contenido: código
    `error_interno`, la clase y el punto (módulo:línea), nunca el mensaje ni texto del documento; el detalle va al
    registro del operador; y el trabajo queda pendiente de decisión. Un rechazo DECLARADO sigue siendo un lote
    fallido sin decisión."""
    raiz, cola, job, _, _ = entorno

    class Roto(EscritorDoble):
        def publish(self, batch, chunks=None):
            return getattr(object(), "ATRIBUTO-INEXISTENTE " + next(iter(chunks.values())).text)
    with caplog.at_level("ERROR", logger="s9k_integracion.worker"):
        _worker(raiz, cola, MotorDoble(), Roto()).una_vuelta()
    t = cola.trabajo(job)
    (inc,) = [x for x in json.loads(t["incidencias_json"]) if x["code"] == "error_interno"]
    assert (t["estado"], t["requiere_decision"], inc["clase"]) == ("fallido", 1, "AttributeError")
    assert inc["punto"].startswith("test_cola_worker:") and "/" not in inc["punto"]
    assert "ATRIBUTO" not in t["incidencias_json"] and "Ana vive" not in t["incidencias_json"]
    assert "AttributeError" in caplog.text and "ATRIBUTO-INEXISTENTE" in caplog.text     # el detalle, al registro

    class Rechaza(EscritorDoble):
        def publish(self, batch, chunks=None):
            e = RuntimeError("rechazado")
            e.codigo = "fuente_retirada"
            raise e
    j2 = cola.encolar("boveda-a", "BovedaA", "notas/a.txt", t["source_hash"], document_id=t["document_id"],
                      revision=2)
    _worker(raiz, cola, MotorDoble(), Rechaza()).una_vuelta()
    t2 = cola.trabajo(j2)
    assert (t2["estado"], t2["requiere_decision"]) == ("fallido", 0)
    assert {i.code for i in cola.progreso(j2).issues} == {"ningun_fragmento_confirmado", "lote_rechazado"}


# ------------------------------------------------------------------ tercera revisión del escritor
class EscritorConVigente(EscritorDoble):
    """Como el de verdad: comprueba al publicar que el ámbito y el nivel del lote son los de ese momento."""

    admite_vigente = True

    def publish(self, batch, chunks=None, *, vigente=None):
        hoy = self.ambito_y_nivel(batch.vault_id, next(iter(chunks.values())).document_id)
        if vigente is not None and vigente != hoy:
            return EscritorDoble().publish(batch, chunks).model_copy(update={
                "state": PublicationState.rechazado, "confirmed_chunk_ids": [], "rejected": [
                    Rejection(object_id=batch.batch_id, code="CLASIFICACION_CAMBIADA", message_es="rehaz el lote")]})
        return super().publish(batch, chunks)


@pytest.mark.parametrize("sin_parar", [False, True])
def test_reclasificar_a_mitad_rehace_el_lote_con_lo_vigente(entorno, sin_parar):
    """(H2) Una persona cambia el nivel mientras el motor trabaja: lo de después no nace con el de antes. Si cambia cada
    vez, el trabajo no gira sin fin: lo decide alguien."""
    from s9k_contrato.comun import AmbitoRef
    from s9k_contrato.ids import ambito_raiz
    raiz, cola, previo, _, doc = entorno
    cola.pedir_cancelacion(previo)
    esc, ident = EscritorConVigente(), ("boveda-a", derive_id("doc", "boveda-a", "x"))
    raiz_a = AmbitoRef(ambito_id=ambito_raiz("boveda-a"), nivel="boveda")
    esc.ambitos[ident] = (raiz_a, "general")

    def cambiar(n):
        if n == 2 or (sin_parar and n > 2):
            esc.ambitos[ident] = (raiz_a, "secreto" if n % 2 == 0 else "general")
    motor = MotorDoble(cambiar)
    job = cola.encolar("boveda-a", "BovedaA", "notas/a.txt", hash_fichero(doc), document_id=ident[1], revision=2)
    _worker(raiz, cola, motor, esc).una_vuelta()
    t, p = cola.trabajo(job), cola.progreso(job)
    if sin_parar:
        assert (t["estado"], t["requiere_decision"], p.issues[0].code) == ("parcial", 1, "clasificacion_cambiada")
        return
    niveles = [c.nivel_lote for c in motor.contextos if c.job_id == job]
    assert p.state == JobState.completo_sin_hechos and p.chunks_processed == p.chunks_total
    assert niveles == ["general"] * 2 + ["secreto"] * (p.chunks_total - 1) and len(esc.publicados) == p.chunks_total


@pytest.mark.parametrize("roto", ["_ambito", "conjunto", "busqueda"])
def test_un_fallo_del_codigo_al_preparar_es_un_error_interno(entorno, monkeypatch, roto):
    """(H4) Ni «documento ilegible» ni un trabajo que se queda en ejecución."""
    raiz, cola, job, _, _ = entorno
    motor = MotorDoble()
    w = _worker(raiz, cola, motor, EscritorDoble())

    def falla(*a):
        raise KeyError("Ana vive")
    monkeypatch.setattr(w, roto, falla)
    w.una_vuelta()
    t = cola.trabajo(job)
    assert (t["estado"], t["requiere_decision"]) == ("fallido", 1) and motor.llamadas == []
    assert [i["code"] for i in json.loads(t["incidencias_json"])] == ["error_interno"] and "Ana vive" not in t["incidencias_json"]


def test_el_escritor_que_no_responde_al_preguntar_el_ambito_aplaza(entorno, monkeypatch):
    raiz, cola, job, _, _ = entorno
    w = _worker(raiz, cola, MotorDoble(), EscritorDoble())

    def caido(*a):
        raise ConnectionError("grafo inaccesible")
    monkeypatch.setattr(w, "_ambito", caido)
    w.una_vuelta()
    assert cola.trabajo(job)["estado"] == "pendiente" and cola.progreso(job).issues[-1].code == "escritor_no_disponible"


def test_la_parada_de_otro_worker_frena_al_que_esta_en_marcha(entorno):
    """(H5) Entre fragmentos: vuelve a la cola donde iba, sin gastar intento ni pedir otra decisión."""
    raiz, cola, job, reloj, _ = entorno
    reloj[0] += 1
    cola.encolar("boveda-a", "BovedaA", "notas/b.txt", "sha256:" + "0" * 64)

    def otro_para(n):
        if n == 1:
            t = cola.reclamar("w2")
            cola.detener(t["job_id"], t["bloqueado_por"], "guarda_emergencia: prueba")
    motor = MotorDoble(otro_para)
    w = _worker(raiz, cola, motor, EscritorDoble())
    assert w.ejecutar(espera_s=0) == SALIDA_PARADA
    t = cola.trabajo(job)
    assert len(motor.llamadas) == 1 and len(cola.paradas()) == 1
    assert (t["estado"], t["intentos"], t["requiere_decision"], t["bloqueado_por"]) == ("pendiente", 0, 0, None)
    cola.levantar_parada(autor="operador", motivo="revisada", vistas=[p["n"] for p in cola.paradas()])
    w.una_vuelta()
    p = cola.progreso(job)
    assert p.state == JobState.completo_sin_hechos and len(motor.llamadas) == p.chunks_total    # lo hecho no se repite


def test_todas_las_paradas_se_guardan_y_solo_se_levantan_las_vistas(entorno, tmp_path):
    _, cola, _, reloj, _ = entorno
    cola.encolar("boveda-a", "BovedaA", "notas/b.txt", "sha256:" + "0" * 64)
    a, b = cola.reclamar("w1"), cola.reclamar("w2")
    cola.detener(a["job_id"], a["bloqueado_por"], "la primera")
    vistas = [p["n"] for p in cola.paradas()]
    cola.detener(b["job_id"], b["bloqueado_por"], "la segunda")
    with pytest.raises(ParadasSinVer) as e:
        cola.levantar_parada(autor="operador", motivo="revisada", vistas=vistas)
    assert [p["motivo"] for p in e.value.paradas] == [p["motivo"] for p in cola.paradas()] == ["la primera", "la segunda"]
    assert cola.registro_decisiones() == [] and cola.reclamar("w3") is None
    todas = [p["n"] for p in cola.paradas()]
    assert len(cola.levantar_parada(autor="operador", motivo="revisadas", vistas=todas)) == 2
    assert cola.paradas() == [] and cola.levantar_parada(autor="operador", motivo="otra vez", vistas=todas) == []
    # Sin autor se niega antes de mirar nada, también con la cola en marcha (no «no había nada que levantar»).
    with pytest.raises(ValueError, match="levantar la parada exige autor y motivo"):
        cola.levantar_parada(autor=" ", motivo="revisadas", vistas=todas)
    # Una cola de antes, que solo guardaba una: sigue detenida.
    with sqlite3.connect(tmp_path / "vieja.db") as c:
        c.execute("CREATE TABLE parada (id INTEGER PRIMARY KEY CHECK (id = 1), motivo TEXT NOT NULL, job_id TEXT, momento REAL NOT NULL)")
        c.execute("INSERT INTO parada VALUES (1, 'la de antes', 'job:x', 5.0)")
    c.close()
    for _ in range(2):
        assert [p["motivo"] for p in Cola(tmp_path / "vieja.db").paradas()] == ["la de antes"]


@pytest.mark.parametrize("cuando", ["en marcha", "terminado"])
def test_un_cancelado_no_revive(entorno, cuando):
    """(H7) `actualizar_ruta` devuelve a la cola lo que falló porque otro documento ocupó su ruta, no lo cancelado. Cancelar
    lo ya terminado no hace nada: si después vuelve a la cola, alguien puede reclamarlo."""
    _, cola, _, _, _ = entorno
    doc, h = derive_id("doc", "boveda-a", "y"), "sha256:" + "4" * 64
    assert cola.reclamar("w0")
    job = cola.encolar("boveda-a", "BovedaA", "notas/y.txt", h, document_id=doc, revision=1)
    t = cola.reclamar("w")
    if cuando == "en marcha":
        cola.pedir_cancelacion(job)
    cola.terminar(job, t["bloqueado_por"], JobState.fallido, incidencias=[{"code": "documento_cambiado", "message_es": "x"}])
    if cuando == "terminado":
        assert cola.pedir_cancelacion(job) == "fallido"
    cola.actualizar_ruta("boveda-a", doc, "notas/z.txt", h, 1)
    revive = cola.reclamar("w")
    assert (revive["job_id"] == job) if cuando == "terminado" else (revive is None and cola.trabajo(job)["estado"] == "fallido")
