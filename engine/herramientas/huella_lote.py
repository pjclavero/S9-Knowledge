"""Huella de lotes de un solo nivel (B02.4, audiencias 24-12-2026): sin inferencia ni red.

Corre el motor real con textos inventados y proveedores simulados en escenarios donde todo es del mismo nivel (o
sin clasificar entero, o candidatas publicadas `general` con fragmentos sin clasificar) e imprime, por escenario, la
huella (sha256) de las peticiones al generador, de las peticiones al verificador y del lote entero (sin la hora ni
las métricas de tiempo). Correrla sobre dos árboles (la versión anterior y la nueva) dice si las respuestas
grabadas siguen sirviendo: mismas huellas = mismas peticiones y mismo lote.

Uso (desde la raíz del repositorio):
    python engine/herramientas/huella_lote.py [--raiz ÁRBOL] [--contra OTRO_ÁRBOL]
Con `--contra`, cada árbol corre en su propio proceso y se imprime, por escenario, si coinciden las peticiones y
el lote, qué campos de primer nivel del lote difieren y sus rutas distintas (las 40 primeras).
`--raiz`: árbol del repositorio a medir (por defecto, este). Solo usa `fabricas` y la API pública del motor, que
existen igual en la versión anterior.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import sys
from pathlib import Path


def _h(x) -> str:
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


FRASES = [("Aldo Ferro llegó a Nava Larga.", [("Aldo Ferro", "PER"), ("Nava Larga", "LOC")], {"llegó"}, "T1"),
          ("Aldo Ferro llegó a Pozo Hondo.", [("Aldo Ferro", "PER"), ("Pozo Hondo", "LOC")], {"llegó"}, "T3"),
          ("Ayer el Zorro Gris atacó Torre Alta.", [("Zorro Gris", "PER"), ("Torre Alta", "LOC")], {"atacó"}, "T1"),
          ("Aldo Ferro, a quien llaman el Zorro Gris, defendió Villa Roca.",
           [("Aldo Ferro", "PER"), ("Zorro Gris", "PER"), ("Villa Roca", "LOC")], {"defendió", "llaman"}, "T1"),
          ("Bruno Lasa llegó a Golfo Azul.", [("Bruno Lasa", "PER"), ("Golfo Azul", "LOC")], {"llegó"}, "T2")]
MUCHOS = [(f"Aldo Ferro llegó a {lugar}.", [("Aldo Ferro", "PER"), (lugar, "LOC")], {"llegó"}, "T1")
          for lugar in ["Duna Blanca", "Ermita Vieja", "Fuente Mora", "Isla Plata", "Jara Verde", "Kiosco Real",
                        "Mina Seca", "Ojos Negros"]]


def _e(filas):
    out = []
    for texto, ner, _, _ in filas:
        for nombre, tipo in ner:
            nombre = f"el {nombre}" if f"el {nombre}" in texto else nombre
            out.append(("entidad", nombre, {"tipo_es": "persona" if tipo == "PER" else "ciudad"}))
    out.append(("alias", "Aldo Ferro, a quien llaman el Zorro Gris",
                {"nombre": "Aldo Ferro", "alias": "el Zorro Gris", "tipo_alias": "apodo"}))
    return list(dict.fromkeys((c, t, json.dumps(a, sort_keys=True)) for c, t, a in out))


def escenario(filas, nivel, publicadas=False) -> dict:
    from fabricas import AnalizadorFalso, BusquedaFalsa, GeneradorFalso, VerificadorFalso, VAULT, contexto, \
        documento_stanza, fragmento
    from s9k_contrato.comun import AmbitoRef, Etiqueta
    from s9k_contrato.conocimiento import Evidence
    from s9k_contrato.ids import ambito_raiz, derive_id, sha256_de
    from s9k_contrato.motor import EntityCandidate
    from s9k_engine import MotorIntegrado

    amb = AmbitoRef(ambito_id=derive_id("amb", VAULT, "p1"), nivel="partida", cadena=[ambito_raiz(VAULT)])
    chunks, docs, verdad = [], {}, {}
    for texto, ner, verbos, t in filas:
        base = fragmento(texto).model_dump()
        ch = type(fragmento(texto)).model_validate({
            **base, "visibilidad_documental": nivel, "document_id": derive_id("doc", VAULT, texto),
            "chunk_id": derive_id("chk", VAULT, texto, "0"), "source_hash": sha256_de(texto.encode()),
            "ambito": amb.model_dump()})
        chunks.append(ch)
        docs[ch.chunk_id] = documento_stanza(texto, entidades=ner, verbos=verbos)
        verdad[texto] = t
    cands = []
    if publicadas:
        cita = "Aldo Ferro gobernó Isla Plata."
        verdad[cita] = "T1"
        ev = Evidence(evidence_id=derive_id("evd", VAULT, cita), document_id=derive_id("doc", VAULT, "otro"),
                      source_hash="sha256:" + "1" * 64, chunk_id=derive_id("chk", VAULT, "otro", cita), quote=cita,
                      char_start=0, char_end=len(cita), anchor_verified=True)
        cands = [EntityCandidate(entity_id=derive_id("ent", VAULT, "publicada", cita), preferred_label="Aldo Ferro",
                                 entity_type=Etiqueta(code="persona", label_es="persona"), evidences=[ev],
                                 retrieved_by=["nombre_exacto"], similarity=0.99, nivel_visibilidad="general",
                                 ambito_id=ambito_raiz(VAULT))]

    def identidad(el):
        ids = {verdad.get(c) for c in list(el["citas"]) + list(el.get("citas_candidata", []))}
        if None in ids:
            return "insuficiente"
        return "misma" if len(ids) == 1 else ("distinta" if el.get("citas_candidata") else "insuficiente")
    gen, ver = GeneradorFalso([(c, t, json.loads(a)) for c, t, a in _e(filas)], []), VerificadorFalso(identidad=identidad)
    lote = MotorIntegrado(analizador=AnalizadorFalso(docs)).process(
        chunks, dataclasses.replace(contexto(gen, ver, BusquedaFalsa(cands)), ambito=amb))
    volcado = lote.model_dump(mode="json", exclude={"created_at", "metrics"})
    return {"generador": _h([(r.system, r.prompt) for r in gen.peticiones]),
            "verificador": _h([(r.system, r.prompt) for r in ver.peticiones]),
            "peticiones_verificador": len(ver.peticiones),
            "lote": _h(volcado),
            "campos": {k: _h(v) for k, v in sorted(volcado.items())},
            "_volcado": volcado,
            "_peticiones": {"generador": [[r.system, r.prompt] for r in gen.peticiones],
                            "verificador": [[r.system, r.prompt] for r in ver.peticiones]}}


def primera_distinta(a: list, b: list) -> dict | None:
    """La primera petición distinta entre dos listas [system, prompt] (textos inventados): su índice y, de cada
    lado, desde un poco antes del primer carácter distinto."""
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else None
        y = b[i] if i < len(b) else None
        if x == y:
            continue
        if x is None or y is None:
            return {"indice": i, "este": x and x[1][:400], "contra": y and y[1][:400], "nota": "falta en un lado"}
        campo = 0 if x[0] != y[0] else 1
        tx, ty = x[campo] or "", y[campo] or ""
        k = next((j for j in range(min(len(tx), len(ty))) if tx[j] != ty[j]), min(len(tx), len(ty)))
        return {"indice": i, "campo": ("system", "prompt")[campo], "desde": max(0, k - 120),
                "este": tx[max(0, k - 120):k + 280], "contra": ty[max(0, k - 120):k + 280],
                "peticiones": [len(a), len(b)]}
    return None


def rutas_distintas(a, b, ruta="", limite=40) -> list[str]:
    """Rutas (campo.indice.campo…) en que difieren dos volcados; como mucho `limite`."""
    out: list[str] = []

    def rec(x, y, r):
        if len(out) >= limite or x == y:
            return
        if isinstance(x, dict) and isinstance(y, dict):
            for k in sorted(set(x) | set(y)):
                rec(x.get(k, "<falta>"), y.get(k, "<falta>"), f"{r}.{k}" if r else k)
        elif isinstance(x, list) and isinstance(y, list) and len(x) == len(y):
            for i, (xi, yi) in enumerate(zip(x, y)):
                rec(xi, yi, f"{r}[{i}]")
        else:
            out.append(f"{r}: {json.dumps(x, ensure_ascii=False)[:120]} → {json.dumps(y, ensure_ascii=False)[:120]}")
    rec(a, b, ruta)
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--raiz", default=str(Path(__file__).resolve().parents[2]))
    p.add_argument("--contra", default=None,
                   help="otro árbol: compara campo a campo y dice las rutas distintas del lote")
    p.add_argument("--volcar", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    if a.contra:
        import subprocess
        res = []
        for r in (a.raiz, a.contra):                 # cada árbol en su propio proceso (sus propios módulos)
            sal = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--raiz", r, "--volcar"],
                                 capture_output=True, text=True, check=True).stdout
            res.append(json.loads(sal))
        out = {}
        for nombre in res[0]:
            x, y = res[0][nombre], res[1][nombre]
            out[nombre] = {
                "iguales": {k: x[k] == y[k] for k in ("generador", "verificador", "lote")},
                "campos_distintos": sorted(k for k in set(x["campos"]) | set(y["campos"])
                                           if x["campos"].get(k) != y["campos"].get(k)),
                "rutas_distintas": rutas_distintas(x["_volcado"], y["_volcado"]),
                "primera_peticion_distinta": {k: primera_distinta(x["_peticiones"][k], y["_peticiones"][k])
                                              for k in ("generador", "verificador")}}
        print(json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True))
        return 0
    raiz = Path(a.raiz).resolve()
    sys.path[:0] = [str(raiz / "engine"), str(raiz / "contracts"), str(raiz / "engine" / "tests")]
    out = {}
    for nombre, filas, nivel, pub in [("general", FRASES, "general", False), ("secreto", FRASES, "secreto", False),
                                      ("sin_clasificar", FRASES, None, False),
                                      ("sin_clasificar_con_publicada_general", FRASES, None, True),
                                      ("siete_o_mas_del_mismo_nombre", MUCHOS, "partida", False)]:
        out[nombre] = escenario(filas, nivel, pub)
        if not a.volcar:
            out[nombre].pop("_volcado")
            out[nombre].pop("_peticiones")
    print(json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
