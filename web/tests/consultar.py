"""TODAS las consultas de un lector en unos solos bytes, también las que fallan."""
from __future__ import annotations

from s9k_contrato.comun import ElementoRef
from s9k_contrato.web import DimensionTemporal, Permiso
from s9k_web.consultas import a_json
from s9k_web.errores import ErrorLectura

PALABRAS = ("Ana", "bruno", "sombra", "heredera", "puerto", "la llave", "vive en puerto", "marta", "cuervo", "teme al mar",
            "conoce", "faro", "traiciona", "persona", "grano")

TIPOS = {"ent": "entidad", "clm": "afirmacion", "evd": "evidencia", "doc": "documento", "chk": "fragmento", "idn": "equivalencia_identidad"}


def _intentar(f, *a, **k):
    try:
        return f(*a, **k)
    except ErrorLectura as e:
        return {"error": type(e).__name__, "estado": e.estado, "mensaje": str(e), "args": [str(x) for x in e.args]}


def ids_de(almacen) -> list[str]:
    """Todo id publicado, visible o no: también se piden los ocultos."""
    return sorted({i for (_, _, i) in almacen.nodos if ":" in i})


def todo(q, ids) -> dict:
    r = {"exportar": q.exportar().decode(), "arbol": q.arbol(), "resumen": q.resumen(), "ambitos": q.ambitos()}
    for n in ("contradicciones", "equivalencias", "sesiones", "revelaciones", "propuestas", "auditoria", "avisos", "esperas", "grupos", "documentos"):
        r[n] = getattr(q, n)()
    r["paginas"] = [q.afirmaciones(desde=d, limite=2) for d in range(0, 12, 2)] + [q.documentos(desde=d, limite=2) for d in (0, 2, 4)]
    for d in DimensionTemporal:
        r[f"tiempo {d.value}"] = [q.linea_temporal(d, desde=i, limite=2) for i in (0, 2)] + [q.linea_temporal(d)]
    for p in PALABRAS:
        r[f"buscar {p}"], r[f"completar {p}"] = [q.buscar(p), q.buscar(p, desde=1, limite=2)], q.autocompletar(p[:3], limite=3)
    if any(Permiso.clasificar in p for p in q._p._ctx.permisos_por_ambito.values()):      # lo que le ofrecería `ordenes`
        for i in ids:
            r[f"fragmentos {i}"] = q._p.fragmentos(i, q._cadena[-1])
    if any(Permiso.dirigir in p for p in q._p._ctx.permisos_por_ambito.values()):
        for i in ids:
            if i[:3] in TIPOS:
                r[f"historial {i}"] = _intentar(q.historial, ElementoRef(tipo=TIPOS[i[:3]], id=i))
    ents = [i for i in ids if i.startswith("ent:")]
    for i in ids:
        r[i] = [_intentar(f, i) for f in (q.ficha, q.afirmacion, q.evento, q.afirmaciones, q.equivalencias, q.vecindad)]
    for i in ents:
        r[f"entorno {i}"] = [_intentar(q.vecindad, i, saltos=3, limite=n) for n in (2, 3, 50)]
        r[f"tiempo {i}"] = [_intentar(q.linea_temporal, d, i) for d in DimensionTemporal]
        r[f"rutas {i}"] = [_intentar(q.rutas, i, j) for j in ents]
    return r


def en_bytes(q, ids) -> bytes:
    return a_json(todo(q, ids))
