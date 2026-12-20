#!/usr/bin/env python3
"""Genera los ejemplos sintéticos y neutrales del contrato (v1 §5.3).

Material ficticio, sin relación con ninguna obra. Sirve para integración y
pruebas de contrato; NO es una plantilla de vocabulario ni mide calidad.

Uso (desde contracts/): python -m herramientas.generar_ejemplos [--comprobar]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]

from s9k_contrato.ids import config_id, derive_id, sha256_de
from s9k_contrato.version import CONTRACT_VERSION

V = "boveda-ejemplo"
T0 = "2026-12-19T10:00:00Z"
TEXTO_DOC = "En 1643, Clara dejó el consejo para instalarse en Bruma. Según Tomás, ella nunca fue consejera."
DOC = derive_id("doc", V, "cronicas/clara.txt")
HASH = sha256_de(TEXTO_DOC.encode("utf-8"))
RUN = derive_id("run", V, "ejemplo")
JOB = derive_id("job", V, "ejemplo")
CFG = config_id("ejemplo")
CHK = derive_id("chk", V, DOC, HASH, "parrafos-1", "0")


def pos(fragmento: str) -> tuple[int, int]:
    i = TEXTO_DOC.index(fragmento)
    return i, i + len(fragmento)


def decision(status: str, motivo: str, texto: str, verdict: str, auto: bool = False) -> dict:
    return {
        "status": status, "reason_code": motivo, "reason_es": texto, "decided_by": "motor",
        "auto_accepted": auto,
        "support": {"method": "modelo" if verdict != "no_comprobado" else "no_comprobado", "verdict": verdict,
                    **({"model": "ollama/qwen2.5:7b"} if verdict != "no_comprobado" else {})},
    }


def evidencia(clave: str, cita: str) -> dict:
    a, b = pos(cita)
    return {"evidence_id": derive_id("evd", V, clave), "document_id": DOC, "source_hash": HASH, "chunk_id": CHK,
            "quote": cita, "char_start": a, "char_end": b, "anchor_verified": True}


def chunk_texto() -> dict:
    return {
        "schema_version": CONTRACT_VERSION, "vault_id": V, "document_id": DOC, "source_hash": HASH,
        "document_revision": 1,
        "source_ref": {"vault_path": "cronicas/clara.txt", "mime_type": "text/plain"},
        "privacy": "privado", "chunk_id": CHK, "sequence": 0, "chunk_count": 1, "chunking_version": "parrafos-1",
        "text": TEXTO_DOC, "language": "es", "char_start": 0, "char_end": len(TEXTO_DOC),
        "offset_map": [{"chunk_start": 0, "chunk_end": len(TEXTO_DOC), "source_start": 0, "source_end": len(TEXTO_DOC)}],
        "source_kind": "text", "run_id": RUN, "job_id": JOB, "config_snapshot_id": CFG, "created_at": T0,
    }


def chunk_ocr() -> dict:
    texto = "Registro del puerto de Bruma, año 1650."
    doc = derive_id("doc", V, "archivo/registro.pdf")
    h = sha256_de(b"pdf-escaneado-ficticio")
    return {
        "schema_version": CONTRACT_VERSION, "vault_id": V, "document_id": doc, "source_hash": h, "document_revision": 1,
        "source_ref": {"vault_path": "archivo/registro.pdf", "mime_type": "application/pdf", "pages": [3]},
        "privacy": "reservado", "chunk_id": derive_id("chk", V, doc, h, "paginas-1", "0"), "sequence": 0,
        "chunk_count": 1, "chunking_version": "paginas-1", "text": texto, "language": "es",
        "char_start": 0, "char_end": len(texto),
        "offset_map": [{"chunk_start": 0, "chunk_end": len(texto), "page": 3}],
        "source_kind": "ocr", "ocr": {"engine": "tesseract", "languages": ["spa"], "mean_confidence": 0.91},
        "run_id": RUN, "job_id": JOB, "config_snapshot_id": CFG, "created_at": T0,
    }


def chunk_imagen() -> dict:
    doc = derive_id("doc", V, "mapas/bruma.png")
    h = sha256_de(b"imagen-ficticia")
    region = derive_id("reg", V, doc, h, "0")
    return {
        "schema_version": CONTRACT_VERSION, "vault_id": V, "document_id": doc, "source_hash": h, "document_revision": 1,
        "source_ref": {"vault_path": "mapas/bruma.png", "mime_type": "image/png"},
        "privacy": "privado", "chunk_id": derive_id("chk", V, doc, h, "imagen-1", "0"), "sequence": 0, "chunk_count": 1,
        "chunking_version": "imagen-1", "text": "", "language": "und", "char_start": 0, "char_end": 0,
        "offset_map": [],
        "source_kind": "diagram",
        "visual_regions": [
            {"region_id": region, "bbox": {"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.2}, "extracted_text": "Bruma",
             "origin": "ocr"},
        ],
        "run_id": RUN, "job_id": JOB, "config_snapshot_id": CFG, "created_at": T0,
    }


def lote() -> dict:
    e_clara, e_consejo, e_bruma, e_tomas, e_evento = (derive_id("ent", V, x) for x in ("clara", "consejo", "bruma", "tomas", "abandono"))
    m = {k: derive_id("men", V, k) for k in ("clara", "consejo", "bruma", "tomas", "ella")}
    ev = {
        "abandono": evidencia("abandono", "En 1643, Clara dejó el consejo"),
        "traslado": evidencia("traslado", "Clara dejó el consejo para instalarse en Bruma"),
        "negacion": evidencia("negacion", "Según Tomás, ella nunca fue consejera."),
    }
    sustentado = decision("sustentado", "evidencia_directa", "La cita sostiene sujeto, predicado, objeto y fecha.", "sustenta", auto=True)

    def mencion(k: str, texto: str, kind: str, ent: str) -> dict:
        a, b = pos(texto) if k != "ella" else pos("ella")
        return {"mention_id": m[k], "chunk_id": CHK, "text": texto, "char_start": a, "char_end": b, "kind": kind,
                "resolution": "resuelta", "entity_id": ent}

    def entidad(eid: str, nombre: str, code: str, label: str, mids: list[str], evs: list[str], **extra) -> dict:
        return {"entity_id": eid, "preferred_label": nombre, "entity_type": {"code": code, "label_es": label},
                "mention_ids": mids, "evidence_ids": evs, "identity_state": "provisional", "decision": sustentado, **extra}

    t1643 = {"precision": "exacta", "calendar": "desconocido", "start": "1643", "original_text": "En 1643"}
    c_abandona = derive_id("clm", V, "abandona")
    c_participa = derive_id("clm", V, "participa")
    c_traslada = derive_id("clm", V, "traslada")
    c_miembro = derive_id("clm", V, "miembro")
    claims = [
        {"claim_id": c_abandona, "subject_id": e_clara, "predicate": {"code": "abandona", "label_es": "abandona"},
         "predicate_original": "dejó", "object_entity_id": e_consejo, "valid_time": t1643,
         "evidence_ids": [ev["abandono"]["evidence_id"]], "decision": sustentado},
        {"claim_id": c_participa, "subject_id": e_clara, "predicate": {"code": "protagoniza", "label_es": "protagoniza"},
         "predicate_original": "dejó", "object_entity_id": e_evento, "valid_time": t1643,
         "evidence_ids": [ev["abandono"]["evidence_id"]], "decision": sustentado},
        {"claim_id": c_traslada, "subject_id": e_clara, "predicate": {"code": "se_traslada_a", "label_es": "se traslada a"},
         "predicate_original": "instalarse en", "object_entity_id": e_bruma, "valid_time": t1643,
         "evidence_ids": [ev["traslado"]["evidence_id"]], "decision": sustentado},
        # Negación atribuida a un personaje: se conserva, pero no es un hecho establecido.
        {"claim_id": c_miembro, "subject_id": e_clara, "predicate": {"code": "es_miembro_de", "label_es": "es miembro de"},
         "predicate_original": "fue consejera", "object_entity_id": e_consejo, "polarity": "negativa",
         "attribution": {"kind": "personaje", "speaker_entity_id": e_tomas, "verb_es": "según"},
         "evidence_ids": [ev["negacion"]["evidence_id"]],
         "decision": decision("incierto", "afirmacion_atribuida", "Lo afirma un personaje; no queda establecido.", "parcial")},
    ]
    entidades = [
        entidad(e_clara, "Clara", "persona", "persona", [m["clara"], m["ella"]], [ev["abandono"]["evidence_id"]]),
        entidad(e_consejo, "consejo", "organizacion", "organización", [m["consejo"]], [ev["abandono"]["evidence_id"]]),
        entidad(e_bruma, "Bruma", "lugar", "lugar", [m["bruma"]], [ev["traslado"]["evidence_id"]]),
        entidad(e_tomas, "Tomás", "persona", "persona", [m["tomas"]], [ev["negacion"]["evidence_id"]]),
        entidad(e_evento, "Abandono del consejo por Clara", "abandono", "abandono", [], [ev["abandono"]["evidence_id"]],
                is_event=True),
    ]
    entidades[-1]["entity_type"]["is_new"] = True  # tipo descubierto: se admite sin forzarlo a una categoría previa
    menciones = [
        mencion("clara", "Clara", "nombre", e_clara), mencion("consejo", "consejo", "descripcion", e_consejo),
        mencion("bruma", "Bruma", "nombre", e_bruma), mencion("tomas", "Tomás", "nombre", e_tomas),
        mencion("ella", "ella", "pronombre", e_clara),
    ]
    return {
        "schema_version": CONTRACT_VERSION, "batch_id": derive_id("bat", V, "ejemplo"), "vault_id": V, "run_id": RUN,
        "job_id": JOB, "config_snapshot_id": CFG,
        "engine": {"name": "motor-ejemplo", "version": "0.0.0",
                   "models": [{"provider_id": "ollama-local", "capability": "generacion", "model": "qwen2.5:7b"}]},
        "created_at": T0, "chunk_ids_processed": [CHK],
        "mentions": menciones, "entities": entidades,
        "identity_operations": [
            {"op_id": derive_id("idn", V, "ella"), "op": "vincular_mencion", "entity_ids": [e_clara], "mention_ids": [m["ella"]],
             "evidence_ids": [ev["negacion"]["evidence_id"]], "reason_es": "El pronombre se refiere a Clara por el contexto inmediato.",
             "decision": decision("sustentado", "correferencia_contextual", "Único antecedente femenino compatible.", "sustenta", auto=True)},
        ],
        "claims": claims,
        "events": [{"event_id": e_evento,
                    "participants": [{"entity_id": e_clara, "role": {"code": "protagonista", "label_es": "protagonista"}, "claim_id": c_participa}],
                    "time": t1643, "claim_ids": [c_abandona, c_participa], "evidence_ids": [ev["abandono"]["evidence_id"]],
                    "decision": sustentado}],
        "evidences": list(ev.values()),
        "metrics": {"chunks_received": 1, "chunks_processed": 1, "chunks_pending": 0, "chunks_failed": 0,
                    "wall_seconds": 12.5, "mentions": 5, "entities_new": 5, "entities_linked": 0,
                    "usage_generation": {"calls": 3, "prompt_tokens": 1800, "completion_tokens": 420, "inference_seconds": 11.0},
                    "claims_by_status": {"sustentado": 3, "incierto": 1}, "discarded_by_reason": {}},
        "outcome": "completo",
    }


def progreso_parcial() -> dict:
    return {
        "schema_version": CONTRACT_VERSION, "job_id": JOB, "vault_id": V, "operation": "procesar", "state": "parcial", "stage": "terminado",
        "documents_detected": 3, "documents_completed": 2, "chunks_total": 40, "chunks_processed": 31,
        "chunks_pending": 9, "chunks_failed": 0, "usage": {"calls": 62, "prompt_tokens": 90000, "completion_tokens": 21000,
                                                            "inference_seconds": 7050, "cold_load_seconds": 95},
        "wall_seconds": 7200, "deadline_seconds": 7200, "entities_extracted": 120, "entities_written": 88,
        "claims_extracted": 210, "claims_written": 140, "discarded_by_reason": {"sin_evidencia": 30, "soporte_insuficiente": 40},
        "issues": [{"issue_id": derive_id("iss", V, "plazo"), "code": "plazo_agotado", "severity": "aviso",
                    "message_es": "Se alcanzó el plazo de 2 h; quedan 9 fragmentos para la continuación.", "retryable": True}],
        "started_at": "2026-12-19T08:00:00Z", "updated_at": "2026-12-19T10:00:00Z", "finished_at": "2026-12-19T10:00:00Z",
    }


def lote_diagrama() -> dict:
    """Hecho que solo aparece en un dibujo: anclado a la región visual (texto leído por OCR)."""
    ch = chunk_imagen()
    region = ch["visual_regions"][0]["region_id"]
    e_bruma = derive_id("ent", V, "bruma")
    m = derive_id("men", V, "bruma-mapa")
    ev = {"evidence_id": derive_id("evd", V, "bruma-mapa"), "document_id": ch["document_id"],
          "source_hash": ch["source_hash"], "chunk_id": ch["chunk_id"], "quote": "Bruma",
          "region_id": region, "bbox": {"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.2}, "anchor_verified": True}
    d = decision("sustentado", "rotulo_en_mapa", "El mapa rotula el lugar con su nombre.", "sustenta", auto=True)
    return {
        "schema_version": CONTRACT_VERSION, "batch_id": derive_id("bat", V, "diagrama"), "vault_id": V, "run_id": RUN,
        "job_id": JOB, "config_snapshot_id": CFG, "engine": {"name": "motor-ejemplo", "version": "0.0.0"},
        "created_at": T0, "chunk_ids_processed": [ch["chunk_id"]],
        "mentions": [{"mention_id": m, "chunk_id": ch["chunk_id"], "text": "Bruma", "region_id": region,
                      "kind": "nombre", "resolution": "resuelta", "entity_id": e_bruma}],
        "entities": [{"entity_id": e_bruma, "preferred_label": "Bruma", "entity_type": {"code": "lugar", "label_es": "lugar"},
                      "mention_ids": [m], "evidence_ids": [ev["evidence_id"]], "identity_state": "provisional", "decision": d}],
        "evidences": [ev],
        "metrics": {"chunks_received": 1, "chunks_processed": 1, "chunks_pending": 0, "chunks_failed": 0,
                    "wall_seconds": 3.0, "mentions": 1, "entities_new": 1, "entities_linked": 0},
        "outcome": "completo_sin_hechos",
    }


# --------------------------------------------------------------- 1.2.0 (B): partida, sesión y revelación grupal
RAIZ_AMB = derive_id("amb", V, "raiz")
CAMPANA = derive_id("amb", V, "campana-ejemplo")
PARTIDA = derive_id("amb", V, "partida-ejemplo")


def chunk_partida() -> dict:
    """Fragmento de una partida, de la sesión 3, clasificado para la partida (sintético)."""
    from s9k_contrato.ids import sesion_id
    ch = chunk_texto()
    ch.update(ambito={"ambito_id": PARTIDA, "nivel": "partida", "cadena": [RAIZ_AMB, CAMPANA]},
              session_id=sesion_id(V, PARTIDA, 3), session_order=3, visibilidad_documental="partida")
    return ch


def revelacion_grupal() -> dict:
    """El grupo conoce una afirmación desde la sesión 3, por decisión de la dirección (sintético)."""
    from s9k_contrato.comun import ElementoRef
    from s9k_contrato.ids import sesion_id
    from s9k_contrato.publicacion import Destinatario, grupo_id, revelacion_id
    elementos = [ElementoRef(tipo="afirmacion", id=derive_id("clm", V, "c-consejo"))]
    dest = Destinatario(tipo="grupo", id=grupo_id(V, PARTIDA, "La compañía"))
    ses = sesion_id(V, PARTIDA, 3)
    return {
        "schema_version": CONTRACT_VERSION,
        "revelacion_id": revelacion_id(V, PARTIDA, elementos, dest, ses),
        "vault_id": V, "ambito_id": PARTIDA,
        "elementos": [e.model_dump(mode="json") for e in elementos],
        "destinatario": dest.model_dump(mode="json"),
        "session_id": ses, "session_order": 3,
        "concedida_por": "direccion-ejemplo", "fuente": {"evidence_ids": [], "document_id": DOC,
                                                         "nota_es": "La dirección lo cuenta al grupo."},
        "procedencia": "manual", "registrada_en": T0, "estado": "vigente", "miembros_materializados": [],
    }


EJEMPLOS = {
    "source_chunk_texto": chunk_texto, "source_chunk_ocr": chunk_ocr, "source_chunk_diagrama": chunk_imagen,
    "knowledge_batch_basico": lote, "knowledge_batch_diagrama": lote_diagrama,
    "job_progress_parcial": progreso_parcial,
    "source_chunk_partida": chunk_partida, "revelacion_grupal": revelacion_grupal,
}
DESTINO = RAIZ / "ejemplos" / "v1"


def main() -> int:
    comprobar = "--comprobar" in sys.argv
    distintos = []
    for nombre, f in EJEMPLOS.items():
        texto = json.dumps(f(), ensure_ascii=False, indent=2) + "\n"
        ruta = DESTINO / f"{nombre}.json"
        if comprobar:
            if not ruta.exists() or ruta.read_text(encoding="utf-8") != texto:
                distintos.append(ruta.name)
        else:
            DESTINO.mkdir(parents=True, exist_ok=True)
            ruta.write_text(texto, encoding="utf-8")
    if distintos:
        print("Ejemplos desincronizados:", ", ".join(distintos))
        return 1
    print("ejemplos:", "sincronizados" if comprobar else f"escritos en {DESTINO}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
