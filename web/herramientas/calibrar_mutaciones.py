"""Calibración de la capa de lectura: una mutación por fuga posible (no forma parte de la suite).

Copia `web/`, `integration/` y `contracts/` a un directorio temporal, aplica UNA mutación cada vez sobre la
copia y exige que la suite se ponga roja. La línea base debe estar verde y el texto original aparecer una
sola vez. Uso: python web/herramientas/calibrar_mutaciones.py [PREFIJO …]
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
P, C, A, I, S = "proyeccion.py", "consultas.py", "acceso.py", "instantanea.py", "servicio.py"
# (id, fuga, fichero, original, mutado)
MUTACIONES = [
    ("B1", "entidad oculta", P, 'r["estado"] != "vigente" or not self._ve(M.ENTIDAD, r["id"])', 'r["estado"] != "vigente"'),
    ("B2", "nombre o alias oculto", P, 'if self._ve(M.NOMBRE, r["id"]) and (', "if ("),
    ("B3", "descripción que resume algo oculto", P,
     '[r for r in self._b.buscar(M.DESCRIPCION, "titular_id", [entidad_id]) if self._ve(M.DESCRIPCION, r["id"]) and (',
     '[r for r in self._b.buscar(M.DESCRIPCION, "titular_id", [entidad_id]) if ('),
    ("B4", "la regla única no decide", P, "d = ver_afirmacion(self._b, ident, self._ctx)",
     "d = DecisionVisibilidad(visible=r is not None, motivo='x', evidencias_visibles=[a['evidencia_id'] for a in self._apoyos(r)] if r else [])"),
    ("B5", "afirmación con un referido que no se muestra", P,
     'if not d.visible or not all(self._referido_visible(i) for i in r["referidos"]):', "if not d.visible:"),
    ("B6", "cita de un documento oculto", P, 'and all(self._citable(i) for i in {a["evidencia_id"], *a["evidencias_conjuntas"]})', ""),
    ("B7", "estado guardado en vez del que ve el lector", P,
     'return PublishedState(estado_para(_SoloCitables(self._b, citas), r["id"], self._ctx))',
     'return PublishedState(r["estado"])'),
    ("B8", "estado con citas que no ve", P, "estado_para(_SoloCitables(self._b, citas), ", "estado_para(_SoloCitables(self._b, [a['evidencia_id'] for a in self._apoyos(r)]), "),
    ("B9", "evento cerrado con citas públicas", P, 'return citas if self._ve(etiqueta, r["id"]) and (', "return citas if ("),
    ("B10", "papel o contradicción de fuente desconocida", P,
     'return self._dirige(r["ambito_id"]) if citas is None else', "return True if citas is None else"),
    ("B11", "papel sostenido por una cita oculta", P, "else any(self._citable(i) for i in citas)", "else True"),
    ("B12", "identidad oculta", P, 'if self._con_cita(M.EQUIVALENCIA, r) is not None and all(', "if all("),
    ("B13", "identidad con una de las dos entidades oculta", P,
     ' is not None and all(i in self.entidades for i in r["entidades"])', " is not None"),
    ("B14", "sesión ajena no compartida", P, "return self._en_tope(s.ambito_id, s.orden) and (", "return self._en_tope(s.ambito_id, s.orden) or ("),
    ("B15", "sesión posterior al tope", P, "            return orden <= tope.valor ", "            return True "),
    ("B16", "revelación ajena", P, 'not (dirige or r["id"] in concedidos)', "False"),
    ("B17", "destinatario de una revelación", P, "            if dirige:\n                quien", "            if True:\n                quien"),
    ("B18", "auditoría de algo oculto", P, 'for r in rs if visibles[r["id"]] and', "for r in rs if"),
    ("B19", "nivel de visibilidad a quien no dirige", P, 'if self._dirige(r["ambito_id"]) else None)\n        origen', "if True else None)\n        origen"),
    ("B22", "elementos ocultos dentro de una revelación", P, "if (t := self._texto_elemento(e)) is not None]", "if (t := self._texto_elemento(e) or e.id)]"),
    ("C1", "total anterior al filtro", C, "documents=len(p.documentos)", 'documents=len(p._b.todos("S9KDocumento"))'),
    ("C2", "la búsqueda mira nombres ocultos", C, "[e.label, *(a.text for a in e.aliases), e.tipo.label_es,",
     "[e.label, *(r['texto'] for r in self._p._b.buscar('S9KNombre', 'titular_id', [e.entity_id])), e.tipo.label_es,"),
    ("C3", "rumor servido sin decirlo", C, "texto_es=a.frase,\n", "texto_es=a.vista.predicate.label_es,\n"),
    ("C4", "dimensiones temporales mezcladas", C, "c.valid_time if d == DimensionTemporal.mundo else c.vigencia",
     "c.valid_time or c.vigencia"),
    ("A1", "ámbito particular ajeno", A, "a not in propios for a in completa):\n        raise NoEncontrado", "a not in propios for a in completa):\n        pass"),
    ("A2", "personaje no vinculado", A, "or sel.personaje_id not in cuenta.personajes", ""),
    ("A3", "«ver como» sin rol", A, "        raise SinPermiso", "        raise NoEncontrado"),
    ("A4", "«ver como» de un ámbito que no dirige", A,
     "if not any(PERMISOS_VER_COMO & cuenta.permisos.get(a, frozenset()) for a in [*cadena, p.ambito_id]):", "if False:"),
    ("A5", "«ver como» con permisos de quien mira", A, "    ctx = contexto_lector(\n        b, activo, usuario_id=usuario_id, acceso_boveda=AccesoBoveda.miembro, personaje_activo_id=personaje_id,",
     "    ctx = contexto_lector(\n        b, activo, usuario_id=usuario_id, acceso_boveda=AccesoBoveda.miembro, personaje_activo_id=None if registro else personaje_id,"),
    ("A6", "sin tope fijado se abre", A, 'else TopeSesion(estado="ausente")', 'else TopeSesion(estado="valor", valor=1 << 30)'),
    ("A7", "acceso retirado conserva permisos", A, "        cuenta = None\n    activo", "        pass\n    activo"),
    ("A8", "sesión pedida de otro ámbito delatada", A, "if set(sel.sesiones) - set(cadena):", "if False:"),
    ("S1", "«ver como» sin auditar", S, "            self._auditar(lector.ver_como)", "            pass"),
    ("S2", "nombre de un ámbito en el que no ve nada", S, "if Proyeccion(b, otro.ctx).con_algo_en(a):", "if True:"),
    ("I1", "una revocación no se nota", I, "if ya is not None and ya.revision == revision:", "if ya is not None:"),
    ("I2", "mezcla de dos revisiones", I, "if self._revision(tx) != revision:", "if False:"),
    ("I3", "registros de otra bóveda", I, 'if any(r.get("vault_id") != vault_id for r in rs):', "if False:"),
]


def ejecutar(raiz: Path) -> tuple[int, str]:
    r = subprocess.run([sys.executable, "-m", "pytest", "web/tests/test_no_interferencia.py", "web/tests/test_lectura.py", "-q", "-x", "--tb=line", "-p", "no:cacheprovider"], cwd=raiz,
                       capture_output=True, text=True, timeout=600)
    fallo = " ".join(x for x in r.stdout.splitlines() if x.startswith(("FAILED", "ERROR", "E  ")) or "Error" in x[:200])
    return r.returncode, fallo


def main() -> int:
    prefijos = tuple(sys.argv[1:])
    elegidas = [m for m in MUTACIONES if not prefijos or m[0].startswith(prefijos)]
    malas = [m[0] for m in elegidas if (RAIZ / "web/s9k_web" / m[2]).read_text(encoding="utf-8").count(m[3]) != 1]
    if malas:
        print(f"RESULTADO: mutaciones no aplicables: {malas}")
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        raiz = Path(tmp)
        for d in ("web", "integration", "contracts"):
            shutil.copytree(RAIZ / d, raiz / d, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.egg-info"))
        rc, fallo = ejecutar(raiz)
        print(f"BASE: rc={rc} {fallo}", flush=True)
        if rc:
            return 2
        vivas = []
        for ident, fuga, fichero, original, mutado in elegidas:
            f = raiz / "web/s9k_web" / fichero
            limpio = f.read_text(encoding="utf-8")
            f.write_text(limpio.replace(original, mutado), encoding="utf-8")
            rc, fallo = ejecutar(raiz)
            f.write_text(limpio, encoding="utf-8")
            if rc != 1:
                vivas.append(ident)
            print(f"{ident} [{fuga}]: {'DETECTADA' if rc == 1 else f'NO DETECTADA (rc={rc})'} {fallo[:260]}", flush=True)
    print(f"RESULTADO: {'todas detectadas' if not vivas else f'sin detectar {vivas}'} ({len(elegidas)})")
    return 1 if vivas else 0


if __name__ == "__main__":
    raise SystemExit(main())
