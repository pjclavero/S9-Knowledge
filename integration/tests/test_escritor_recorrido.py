"""Recorrido completo de un documento: lector de bóvedas → cola → worker → escritor canónico, con un motor doble.

Tras cada paso, lo publicado es lo que hay en el disco (ids, rutas, hashes y revisiones) y lo que ve un jugador es
exactamente el texto de hoy de los documentos clasificados."""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone

from escritor_fabrica import CAMPANA, P1, RAIZ, V, Reloj, decision
from s9k_contrato.comun import NivelVisibilidad as N
from s9k_contrato.conocimiento import KnowledgeBatch
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import AlcanceConsulta
from s9k_contrato.version import CONTRACT_VERSION
from s9k_integracion.administracion_proveedores import NO_ES_EVALUACION
from s9k_integracion.cola import Cola
from s9k_integracion.decisiones import Decisiones
from s9k_integracion.escritor import EscritorCanonico, modelo as M
from s9k_integracion.escritor.lectura import estado_para, ver_afirmacion
from s9k_integracion.lector_bovedas import LectorBovedas
from s9k_integracion.worker import Worker, hash_fichero
from test_escritor import corregir, jugador, leer, nodo, nodos

A = ["Ana vive en Roma con su hermano.", "El hermano trabaja en el puerto."]
B = ["Ana vive en Nápoles y no escribe.", "Su hermano se quedó en Roma."]
MADRE = "Ana vive en Roma con su madre ahora."
TIA = ["La tía vive en el norte."]
OTRA_TIA = ["La tía se mudó a la costa."]
MAX_CARACTERES = 45                                          # un párrafo, un fragmento


class MotorPorParrafos:
    """Por fragmento, la entidad de su primera palabra y una afirmación con el texto entero."""

    name, version = "doble-recorrido", "0"

    def __init__(self) -> None:
        self.candidatas: list[str] = []

    def process(self, chunks, ctx):
        ents, evs, claims = {}, [], []
        for c in chunks:
            nombre = c.text.split()[0]
            self.candidatas += [x.preferred_label for x in ctx.lookup.find(
                ctx.vault_id, [nombre], alcance=AlcanceConsulta.de_ambito(ctx.ambito, ctx.nivel_lote))]
            e, i = derive_id("evd", V, c.chunk_id), derive_id("ent", V, c.document_id, nombre)
            evs.append({"evidence_id": e, "document_id": c.document_id, "source_hash": c.source_hash, "chunk_id": c.chunk_id,
                        "quote": c.text, "char_start": c.char_start, "char_end": c.char_end, "anchor_verified": True})
            ents[i] = {"entity_id": i, "preferred_label": nombre, "entity_type": {"code": "persona", "label_es": "persona"},
                       "aliases": [], "evidence_ids": [e], "identity_state": "provisional", "decision": decision()}
            claims.append({"claim_id": derive_id("clm", V, c.chunk_id), "subject_id": i, "predicate_original": "cuenta",
                           "predicate": {"code": "cuenta", "label_es": "cuenta"}, "evidence_ids": [e], "decision": decision(),
                           "object_value": {"kind": "texto", "original_text": c.text}})
        ids = [c.chunk_id for c in chunks]
        return KnowledgeBatch.model_validate({
            "schema_version": CONTRACT_VERSION, "batch_id": derive_id("bat", V, ctx.job_id, *ids), "vault_id": ctx.vault_id,
            "run_id": ctx.run_id, "job_id": ctx.job_id, "config_snapshot_id": ctx.config_snapshot_id, "ambito": ctx.ambito,
            "engine": {"name": self.name, "version": self.version, "instructions_version": "doble"},
            "created_at": datetime.now(timezone.utc), "chunk_ids_processed": ids, "referenced_entity_ids": [],
            "entities": list(ents.values()), "identity_operations": [], "claims": claims, "events": [], "evidences": evs,
            "contradictions": [], "revelaciones_propuestas": [], "outcome": "completo",
            "metrics": {"chunks_received": len(ids), "chunks_processed": len(ids), "chunks_pending": 0, "chunks_failed": 0,
                        "wall_seconds": 0, "mentions": len(ids), "entities_new": len(ents), "entities_linked": 0}})


def lo_que_ve_un_jugador(esc, ambito) -> list[str]:
    def mirar(b):
        ctx = jugador(b, ambito, None, 99)
        return sorted(r["contenido"].split('"original_text": "')[1].split('"')[0] for r in b.listar(M.AFIRMACION)
                      if ver_afirmacion(b, r["id"], ctx).visible and estado_para(b, r["id"], ctx) == "vigente")
    return leer(esc, mirar)


def test_del_disco_a_lo_que_ve_un_jugador(almacen, tmp_path):
    base, hace_una_hora = tmp_path / "montaje" / V, time.time() - 3600
    base.mkdir(parents=True)
    esc = EscritorCanonico(almacen, Reloj())
    esc.almacen = almacen
    cola, motor = Cola(tmp_path / "estado" / "cola.db"), MotorPorParrafos()
    lector = LectorBovedas(base.parent, tmp_path / "estado" / "inventario.db", cola, estable_s=60, escritor=esc)
    worker = Worker(cola=cola, raiz=base.parent, escritor=esc, evaluacion=NO_ES_EVALUACION, fabrica_motor=lambda: motor,
                    crear_lookup=esc.crear_lookup, latido_s=3600, max_caracteres=MAX_CARACTERES,
                    dir_reanudacion=tmp_path / "reanudacion")

    def escribir(nombre, parrafos, t):
        (base / nombre).write_text("\n\n".join(parrafos), encoding="utf-8")
        os.utime(base / nombre, (hace_una_hora + t, hace_una_hora + t))

    def paso(nombre, visto, ambito=P1):
        lector.pasada()
        lector.pasada()                                      # un documento se lee cuando lleva dos pasadas igual
        assert worker.ejecutar(espera_s=0) == 0, nombre
        assert {t["estado"] for t in cola.trabajos()} == {"completo"}, (nombre, cola.trabajos())
        disco = {str(p.relative_to(base)): hash_fichero(p) for p in base.rglob("*") if p.is_file()}
        inventario = {f["document_id"]: (ruta, f["source_hash"], f["revision"])
                      for ruta, f in lector.documentos(V).items() if f["estado"] == "vigente"}
        assert {ruta: h for ruta, h, _ in inventario.values()} == disco, nombre
        assert {d.document_id: (d.vault_path, d.source_hash, d.revision) for d in esc.documentos_publicados(V)
                if not d.retirado} == inventario, nombre
        assert lo_que_ve_un_jugador(esc, ambito) == sorted(visto), nombre

    escribir("uno.md", A, 0)
    escribir("dos.md", TIA, 0)
    paso("alta: sin clasificar, nadie que juegue lo ve", [], RAIZ)              # aún no hay ninguna partida registrada
    for ambito in (CAMPANA, P1):
        assert esc.registrar_ambito(ambito, "x", "dirección").state == "publicado"
    ids = {ruta: f["document_id"] for ruta, f in lector.documentos(V).items()}
    for ruta, ambito, nivel in (("uno.md", P1, N.partida), ("dos.md", RAIZ, N.general)):
        orden = (V, ids[ruta], ambito.ambito_id, "dirección", "se clasifica")
        simulada = esc.reclasificar_ambito(*orden, nivel=nivel)
        esc.reclasificar_ambito(*orden, nivel=nivel, simular=False, huella_simulada=simulada.huella)
    paso("clasificados", A + TIA)

    escribir("uno.md", B, 10)
    paso("cambio: el documento reclasificado recibe una versión nueva", B + TIA)
    assert "Ana" in motor.candidatas                         # el motor vio lo publicado en la partida del documento
    escribir("uno.md", A, 20)
    paso("vuelta atrás", A + TIA)
    (base / "uno.md").rename(base / "capítulo uno.md")
    paso("renombrado", A + TIA)

    guardado = (base / "dos.md").read_bytes()
    (base / "dos.md").unlink()
    lector.pasada()
    Decisiones(lector, cola, esc).confirmar_baja(V, ids["dos.md"], autor="dirección", motivo="ya no está")
    paso("baja", A)
    (base / "dos.md").write_bytes(guardado)
    os.utime(base / "dos.md", (hace_una_hora, hace_una_hora))
    lector.pasada(), lector.pasada()
    decisiones = Decisiones(lector, cola, esc)
    (r,) = decisiones.pendientes()["regresos"]
    assert r["mismo_contenido"] and lo_que_ve_un_jugador(esc, P1) == sorted(A)
    decisiones.readmitir(V, ids["dos.md"], autor="dirección", motivo="ha vuelto", huella=r["source_hash"])
    paso("regreso", A + TIA)

    (base / "dos.md").unlink()
    lector.pasada()
    decisiones.confirmar_baja(V, ids["dos.md"], autor="dirección", motivo="se rehace")
    escribir("dos.md", OTRA_TIA, 5)
    lector.pasada(), lector.pasada()
    (r,) = decisiones.pendientes()["regresos"]
    decisiones.readmitir(V, ids["dos.md"], autor="dirección", motivo="ha vuelto cambiado", huella=r["source_hash"])
    assert lo_que_ve_un_jugador(esc, P1) == sorted(A)        # lo viejo no se enseña mientras llega lo nuevo
    paso("regreso con otro contenido", A + OTRA_TIA)

    # Una persona oculta un párrafo. El worker publica cada fragmento por su lado, con el texto de toda la versión.
    publicado, = [r for r in nodos(esc, M.EVIDENCIA, cita=A[1]) if r["document_id"] == ids["uno.md"] and
                  nodo(esc, M.FRAGMENTO, r["chunk_id"])["revision_documento"] == 3]
    corregir(esc, "cambiar_visibilidad", [publicado["chunk_id"]], {"nivel": "secreto"})
    paso("ocultado", A[:1] + OTRA_TIA)
    escribir("capítulo uno.md", [MADRE, A[1]], 30)
    paso("editado otro párrafo", [MADRE] + OTRA_TIA)
    escribir("capítulo uno.md", [MADRE, "El hermano trabaja ya en el puerto."], 40)
    paso("retocado el que se ocultó", [MADRE] + OTRA_TIA)

    assert {ruta: (f["document_id"], f["revision"]) for ruta, f in lector.documentos(V).items()} == {
        "capítulo uno.md": (ids["uno.md"], 5), "dos.md": (ids["dos.md"], 3)}
    assert lector.pendientes_escritor() == []
