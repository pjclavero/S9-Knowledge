"""TODAS las consultas de un lector en unos solos bytes, también las que fallan."""
from __future__ import annotations

from s9k_contrato.comun import ElementoRef
from s9k_contrato.web import DimensionTemporal, Permiso
from s9k_web.consultas import a_json
from s9k_web.errores import ErrorLectura

PALABRAS = ("Ana", "bruno", "sombra", "heredera", "puerto", "la llave", "vive en puerto", "marta", "cuervo", "teme al mar",
            "conoce", "faro", "traiciona", "persona", "grano")

TIPOS = {"ent": ("entidad", "evento"), "clm": ("afirmacion",), "evd": ("evidencia",), "doc": ("documento",), "chk": ("fragmento",),
         "idn": ("equivalencia_identidad",)}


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
    for n in ("contradicciones", "equivalencias", "sesiones", "revelaciones", "propuestas", "auditoria", "avisos", "esperas", "grupos", "documentos",
              "notas_sueltas", "sin_clasificar"):
        r[n] = getattr(q, n)()
    r["paginas"] = [q.afirmaciones(desde=d, limite=2) for d in range(0, 12, 2)] + [q.documentos(desde=d, limite=2) for d in (0, 2, 4)]
    for d in DimensionTemporal:
        r[f"tiempo {d.value}"] = [q.linea_temporal(d, desde=i, limite=2) for i in (0, 2)] + [q.linea_temporal(d)]
    for p in PALABRAS:
        r[f"buscar {p}"], r[f"completar {p}"] = [q.buscar(p), q.buscar(p, desde=1, limite=2)], q.autocompletar(p[:3], limite=3)
    if any(Permiso.clasificar in p for p in q._p._ctx.permisos_por_ambito.values()):      # lo que le ofrecería `ordenes`
        for i in ids:
            r[f"fragmentos {i}"] = q._p.fragmentos(i, q._cadena[-1])
    for i in ids:
        for tipo in TIPOS.get(i[:3], ()):
            r[f"historial {tipo} {i}"] = _intentar(q.historial, ElementoRef(tipo=tipo, id=i))
    ents = [i for i in ids if i.startswith("ent:")]
    for i in ids:
        for f in (q.ficha, q.afirmacion, q.evento, q.afirmaciones, q.equivalencias, q.vecindad, q.etiqueta, q.cita, q.documento):
            r[f"{f.__name__} {i}"] = _intentar(f, i)
    for i in ents:
        r[f"entorno {i}"] = [_intentar(q.vecindad, i, saltos=3, limite=n) for n in (2, 3, 50)]
        r[f"tiempo {i}"] = [_intentar(q.linea_temporal, d, i) for d in DimensionTemporal]
        r[f"rutas {i}"] = [_intentar(q.rutas, i, j) for j in ents]
    return r


def en_bytes(q, ids) -> bytes:
    return a_json(todo(q, ids))


def diferencias(una, otra, almacen, cuantas=20) -> str:
    """Vacío si las dos contestan lo mismo, byte a byte, a todo. Si no, qué consulta y qué elemento, y desde dónde cambia."""
    ids = ids_de(almacen)
    a, b = todo(una, ids), todo(otra, ids)
    if a_json(a) == a_json(b):
        return ""
    dice = {i: f" [{e}: {next((r[k] for k in ('cita', 'texto', 'titulo', 'ruta', 'nombre', 'motivo_es') if r.get(k)), '')}]"
            for (e, _, i), r in almacen.nodos.items()}
    lineas = []
    for k in sorted(a.keys() | b.keys()):
        x, y = a_json(a.get(k)), a_json(b.get(k))
        if x != y:
            n = max(0, next((i for i, (p, q) in enumerate(zip(x, y)) if p != q), min(len(x), len(y))) - 60)
            lineas.append(f"{k}{dice.get(k.rsplit(' ', 1)[-1], '')}\n    una:  {x[n:n + 200].decode(errors='replace')!r}\n"
                          f"    otra: {y[n:n + 200].decode(errors='replace')!r}")
    return f"{len(lineas)} consultas distintas\n" + "\n".join(lineas[:cuantas])
