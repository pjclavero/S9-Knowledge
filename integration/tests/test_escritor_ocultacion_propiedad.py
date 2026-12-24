"""Nada que una persona ocultó vuelve a verse, salvo que una orden humana posterior lo nombre a él.

Secuencias al azar (semillas fijas, en memoria) de versiones de un documento, bajas y regresos, cambios de nivel, decisiones
en bloque y cambios de partida. El oráculo no sabe nada de `ocultacion`: cada frase lleva una palabra que solo está en ella,
también cuando se retoca, se parte o se junta con otra, y solo se mira qué palabras lee quien juega. Un fallo dice la semilla
y la historia. Más semillas a mano: `python test_escritor_ocultacion_propiedad.py DESDE HASTA [PASOS]`."""
from __future__ import annotations

import random
import re
import sys

import pytest

from escritor_fabrica import P1, P2, V, Lote
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Correction
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import NoAplicable
from s9k_integracion.escritor.lectura import ver_afirmacion, visible
from test_escritor import T0, jugador, leer, nodos
from test_escritor_ambito import _escritor_en_memoria, mover

FIRMA = dict(autor="d", motivo="m")
COMUNES = ("Dora guarda siempre aquella llave vieja bajo el altar de la ermita y canta por la noche en el puerto "
           "mientras su hermana cose redes junto a la lumbre").split()
MARCA = re.compile(r"marca\d+")
PASOS = {"version": 5, "nivel": 4, "bloque": 1.5, "baja": 1, "mover": .8}
ABIERTO, CERRADOS = "partida", ("director", "secreto")


class Historia:
    def __init__(self, semilla):
        self.esc, self.azar, self.semilla, self.historia = _escritor_en_memoria(), random.Random(semilla), semilla, []
        self.doc, self.rev, self.n, self.marcas, self.ambito = derive_id("doc", V, "cuaderno"), 0, 0, 0, P1
        self.fragmentos = [[self.frase()] for _ in range(4)]     # la versión que se escribe: fragmentos, y en cada uno sus frases
        self.borradas: list[str] = []
        self.dicho: dict[str, set[str]] = {}                 # fragmento publicado -> marcas de su texto
        self.ocultas: dict[str, set[str]] = {}               # marca -> con qué clase de orden se ocultó y sigue sin nombrarse
        self.publicadas: set[str] = set()
        self.cerrado = False                                 # el documento, por orden de una persona
        self.publicar()

    # ------------------------------------------------------------- el texto
    def frase(self, marca=None):
        self.marcas += marca is None
        ps = self.azar.sample(COMUNES, self.azar.randint(3, 9))
        ps.insert(self.azar.randint(0, len(ps)), marca or f"marca{self.marcas}")
        return " ".join(ps)

    def retocar(self, frase):
        """Cambia una palabra, varias o todas menos la que la distingue; a veces, también su sitio."""
        marca = MARCA.search(frase)
        if marca is None or self.azar.random() < .3:
            return self.frase(marca[0] if marca else None)
        ps = frase.split()
        i = self.azar.choice([i for i, p in enumerate(ps) if p != marca[0]] or [0])
        if ps[i] != marca[0]:
            ps[i] = self.azar.choice(COMUNES)
        return " ".join(ps)

    def editar(self):
        a, fs = self.azar, self.fragmentos
        i = a.randrange(len(fs))
        j = a.randrange(len(fs[i]))
        que = a.choice(["retocar", "retocar", "mover", "partir", "partir_frase", "juntar", "borrar", "volver", "volver", "anadir"])
        if que == "retocar":
            fs[i][j] = self.retocar(fs[i][j])
        elif que == "mover":
            fs.insert(a.randrange(len(fs)), fs.pop(i))
        elif que == "partir" and len(fs[i]) > 1:
            fs[i:i + 1] = [fs[i][:1], fs[i][1:]]
        elif que == "partir_frase" and len(ps := fs[i][j].split()) > 3:
            k = a.randint(1, len(ps) - 1)
            fs[i:i + 1] = [[*fs[i][:j], " ".join(ps[:k])], [" ".join(ps[k:]), *fs[i][j + 1:]]]
        elif que == "juntar" and i + 1 < len(fs):
            fs[i:i + 2] = [fs[i] + fs[i + 1]]
        elif que == "borrar" and len(fs) > 1:
            self.borradas += [f for f in fs.pop(i) if MARCA.search(f)]
        elif que == "volver" and self.borradas:
            f = self.borradas.pop(a.randrange(len(self.borradas)))
            a.choice(fs).append(f if a.random() < .5 else self.retocar(f))
        elif que == "anadir":
            fs.insert(a.randint(0, len(fs)), [self.frase()])

    # ------------------------------------------------------------- pasos
    def publicar(self):
        self.rev += 1
        ambito, nivel = (P1, ABIERTO) if self.rev == 1 else self.esc.ambito_y_nivel(V, self.doc)
        l = Lote(f"v{self.rev}", ambito=ambito, nivel=getattr(nivel, "value", nivel), doc="cuaderno", revision=self.rev)
        citas = {}
        for frases in self.fragmentos:
            l.frase(" ".join(frases), citada=False)
            fragmento = l.frases[-1]["id"]
            self.dicho[fragmento] = set(MARCA.findall(" ".join(frases)))
            ini = 0
            for i, f in enumerate(frases):                   # cada frase y, a veces, su primera mitad y ella con la siguiente
                ps = f.split()
                textos = {f, *([" ".join(ps[:-(-len(ps) // 2)])] if self.azar.random() < .2 else []),
                          *([f"{f} {frases[i + 1]}"] if i + 1 < len(frases) and self.azar.random() < .3 else [])}
                for t in sorted(textos):
                    e = derive_id("evd", V, fragmento, str(ini), t)
                    l.evs[e], l.tramos[e], citas[e] = len(l.frases) - 1, (ini, ini + len(t)), t
                ini += len(f) + 1
        d = l.entidad("Dora", *citas)
        for e, t in citas.items():
            l.afirma(d, "cuenta", t, e, clave=f"{self.rev}-{e}")
        dichas = {m for frases in self.fragmentos for m in MARCA.findall(" ".join(frases))}
        for m in dichas - self.publicadas if self.cerrado else ():      # nacen en un documento que alguien cerró
            self.ocultas.setdefault(m, set()).add("documento")
        self.publicadas |= dichas
        self.historia.append((f"versión {self.rev}", [" / ".join(f) for f in self.fragmentos]))
        lote, chunks = l.lote()
        if self.azar.random() < .5:                          # de una vez, o como el worker: cada fragmento con el texto de todos
            partes = [(lote, chunks)]
        else:
            partes = [(self.parte(lote, i), {i: c}) for i, c in chunks.items()]
        for lote, suyos in partes:
            r = self.esc.publish(lote, suyos, version=chunks)
            self.exige(r.state != "rechazado", f"no se publica: {r.rejected}")

    @staticmethod
    def parte(lote, chunk):
        evs = [e for e in lote.evidences if e.chunk_id == chunk]
        ids = {e.evidence_id for e in evs}
        return lote.model_copy(update={
            "batch_id": derive_id("bat", V, lote.batch_id, chunk), "chunk_ids_processed": [chunk], "evidences": evs,
            "claims": [c for c in lote.claims if set(c.evidence_ids) <= ids],
            "entities": [e.model_copy(update={"evidence_ids": [i for i in e.evidence_ids if i in ids]}) for e in lote.entities],
            "metrics": lote.metrics.model_copy(update={"chunks_received": 1, "chunks_processed": 1})})

    def version(self):
        for _ in range(self.azar.randint(1, 3)):
            self.editar()
        self.publicar()

    def ordenar(self, objetivo, payload):
        self.n += 1
        r = self.esc.apply_correction(Correction(
            schema_version="1.2.0", correction_id=derive_id("cor", V, str(self.n)), vault_id=V, op="cambiar_visibilidad",
            target_ids=[objetivo], payload=payload, reason_es="p", author="d", created_at=T0))
        self.historia.append((objetivo[:3], objetivo[-6:], payload, r.state.value, [x.message_es for x in r.rejected]))
        return r.state == "publicado"

    def nivel(self):
        """Ocultar alcanza a todo lo que dice esa pieza. Abrir una cita la nombra; abrir su fragmento o el documento nombra lo que
        se ocultó con una orden igual de amplia, no lo que alguien ocultó señalándolo más de cerca."""
        a = self.azar
        clase = a.choice(["documento", "fragmento", "fragmento", "cita", "cita", "cita"])
        if clase == "documento":
            objetivo, marcas = self.doc, set(self.publicadas)
        elif clase == "fragmento":
            objetivo = a.choice(sorted(self.dicho))
            marcas = self.dicho[objetivo]
        else:
            e = a.choice(sorted(nodos(self.esc, M.EVIDENCIA, document_id=self.doc), key=lambda e: e["id"]))
            objetivo, marcas = e["id"], set(MARCA.findall(e["cita"]))
        nivel = ABIERTO if a.random() < .45 else a.choice(CERRADOS)
        if not self.ordenar(objetivo, {"nivel": nivel}):
            return
        if clase == "documento":
            self.cerrado = nivel != ABIERTO
        for m in marcas:
            if nivel != ABIERTO:
                self.ocultas.setdefault(m, set()).add(clase)
            elif m in self.ocultas:
                self.ocultas[m] -= {"documento": {"documento"}, "fragmento": {"documento", "fragmento"}}.get(clase, self.ocultas[m])

    def bloque(self):
        """No nombra nada: no cambia lo que está oculto."""
        self.ordenar(self.doc, {"nivel": self.azar.choice([ABIERTO, ABIERTO, "secreto"]), "por_decidir": True})

    def baja(self):
        self.historia.append(("baja",))
        self.esc.retirar_fuente(V, self.doc, **FIRMA)
        self.comprobar()
        if self.azar.random() < .5:
            self.historia.append(("vuelve igual",))
            self.esc.reponer_fuente(V, self.doc, **FIRMA)
        else:
            self.historia.append(("vuelve con otra versión",))
            self.esc.admitir_version(V, self.doc, self.rev + 1, **FIRMA)
            self.version()

    def mover(self):
        destino = P2 if self.ambito is P1 else P1
        l = Lote("cualquiera", doc="cuaderno")
        try:
            mover(self.esc, l, destino)
        except NoAplicable as e:
            self.historia.append(("mover", "no", e.mensaje_es))
            return
        self.ambito = destino
        self.historia.append(("mover", "P2" if destino is P2 else "P1"))

    # ------------------------------------------------------------- lo que se exige
    def exige(self, bien, que):
        assert bien, f"semilla {self.semilla}: {que}\n  " + "\n  ".join(map(str, self.historia))

    def se_lee(self):
        def mirar(b):
            textos = []
            for ambito in (P1, P2):
                ctx = jugador(b, ambito, None, 99)
                textos += [e["cita"] for e in b.listar(M.EVIDENCIA) if visible(b, M.EVIDENCIA, e["id"], ctx)]
                textos += [r["contenido"] for r in b.listar(M.AFIRMACION) if ver_afirmacion(b, r["id"], ctx).visible]
            return {m for t in textos for m in MARCA.findall(t)}
        return leer(self.esc, mirar)

    def comprobar(self):
        leidas = self.se_lee()
        mal = {m: clases for m, clases in self.ocultas.items() if clases and m in leidas}
        self.exige(not mal, f"se lee lo que alguien ocultó: {mal}")

    def correr(self, pasos):
        self.exige(self.se_lee() == self.publicadas, "recién publicado no se lee todo")
        for _ in range(pasos):
            getattr(self, self.azar.choices(list(PASOS), list(PASOS.values()))[0])()
            self.comprobar()


@pytest.mark.parametrize("semilla", range(40))
def test_nada_que_una_persona_oculto_vuelve_a_verse_sin_una_orden_que_lo_nombre(semilla):
    Historia(semilla).correr(12)


if __name__ == "__main__":
    fallos = 0
    for s in range(*map(int, sys.argv[1:3])):
        try:
            Historia(s).correr(int(sys.argv[3]) if len(sys.argv) > 3 else 12)
        except Exception as e:  # noqa: BLE001 - se cuentan y se enseñan todos
            fallos += 1
            print(f"--- semilla {s} {type(e).__name__}\n{str(e)[:3000]}", flush=True)
    print(f"fallos: {fallos}", flush=True)
