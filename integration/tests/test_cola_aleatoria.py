"""Prueba general aleatoria de la ingesta (revisión de ad2066d9): lector → cola → dos workers → escritor doble.

Sucesos al azar (semilla fija): altas, cambios (también de vuelta a un contenido anterior), bajas y regresos,
renombrados e intercambios, muertes de un worker con el trabajo en la mano, paradas de emergencia, cancelaciones,
confirmaciones de baja y readmisiones de lo que vuelve después. Invariantes:

- tras una parada, nadie llama al motor hasta que una persona la levanta (se comprueba en cada llamada);
- nada queda bloqueado para siempre: con el tiempo y las decisiones de una persona, la cola llega al reposo;
- en reposo, lo publicado coincide con el disco: cada documento vigente está publicado con el hash, la revisión
  y la ruta que tiene en su bóveda, y cada baja está retirada.
"""
from __future__ import annotations

import json
import os
import random
import time

import pytest

from s9k_integracion import recursos
from s9k_integracion.cola import Cola
from s9k_integracion.decisiones import Decisiones
from s9k_integracion.errores import ConfiguracionInvalida, ParadaFinal, RegresoCambiado
from s9k_integracion.lector_bovedas import DESPLAZADO, LectorBovedas, vault_id_de
from s9k_integracion.worker import hash_fichero

from test_cola_worker import TEXTO, EscritorDoble, MotorDoble, Muerte, _worker

VIEJO = time.time() - 3600
CONTENIDOS = ["Ana vive en Roma con su hermano.", "El puerto abre al alba y cierra al anochecer.", TEXTO,
              "En invierno los dos viajan a Nápoles.", "La tía recibe cartas cada semana desde el norte."]
BOVEDAS = ("Uno", "Dos")


class Mundo(EscritorDoble):
    """Escritor doble con estado por documento: lo que el grafo tendría publicado."""

    def __init__(self):
        super().__init__()
        self.doc: dict[tuple[str, str], dict] = {}
        self.morir_proxima = None

    def publish(self, batch, chunks=None):
        if self.morir_proxima == "antes":
            self.morir_proxima = None
            raise Muerte
        r = super().publish(batch, chunks)
        for c in chunks.values():
            e = self.doc.setdefault((c.vault_id, c.document_id), {"revision": 0})
            if c.document_revision >= e["revision"]:            # una revisión anterior no pisa a una posterior
                e.update(hash=c.source_hash, revision=c.document_revision, ruta=c.source_ref.vault_path, retirado=False)
        if self.morir_proxima == "despues":
            self.morir_proxima = None
            raise Muerte
        return r

    def retirar_fuente(self, vault_id, document_id, *, autor, motivo):
        self.doc.setdefault((vault_id, document_id), {"revision": 0})["retirado"] = True
        return "rcp"

    def hash_publicado(self, vault_id, document_id):
        return self.doc.get((vault_id, document_id), {}).get("hash")

    def reponer_fuente(self, vault_id, document_id, *, autor, motivo):
        if (vault_id, document_id) in self.doc:
            self.doc[(vault_id, document_id)]["retirado"] = False

    def admitir_version(self, vault_id, document_id, desde_revision, *, autor, motivo):
        pass                                                   # sigue retirado hasta que se publique la versión nueva

    def cambiar_ruta(self, vault_id, document_id, ruta):
        if (vault_id, document_id) in self.doc:
            self.doc[(vault_id, document_id)]["ruta"] = ruta


class MotorVigilado(MotorDoble):
    """Comprueba en cada llamada que la cola no está detenida; puede provocar una parada de emergencia."""

    def __init__(self, cola):
        super().__init__()
        self.cola, self.parar_proxima = cola, False

    def process(self, chunks, ctx):
        assert self.cola.parada() is None, "se llamó al motor con la cola detenida"
        if self.parar_proxima:
            self.parar_proxima = False
            raise recursos.parada_definitiva("guarda_emergencia: prueba aleatoria")
        return super().process(chunks, ctx)


def _escribir(p, texto, t):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(texto, encoding="utf-8")
    os.utime(p, (VIEJO + t, VIEJO + t))


@pytest.mark.parametrize("semilla", [1, 2, 3])
def test_recorrido_aleatorio_lo_publicado_coincide_con_el_disco(tmp_path, semilla):
    rnd = random.Random(semilla)
    raiz = tmp_path / "montaje"
    reloj = [1000.0]
    cola = Cola(tmp_path / "estado" / "cola.db", reloj=lambda: reloj[0])
    mundo = Mundo()
    lector = LectorBovedas(raiz, tmp_path / "estado" / "inventario.db", cola, estable_s=60, escritor=mundo)
    decisiones = Decisiones(lector, cola, mundo)
    motor = MotorVigilado(cola)
    workers = [_worker(raiz, cola, motor, mundo, worker_id=f"w{i}", dir_reanudacion=tmp_path / "reanudacion")
               for i in (1, 2)]
    ids = {b: vault_id_de(b) for b in BOVEDAS}
    for b in BOVEDAS:                                  # un ancla por bóveda: nunca queda vacía (no es un montaje caído)
        _escribir(raiz / b / "ancla.md", f"Ancla de la bóveda {b}.", 0)
    limbo: list[tuple] = []                            # documentos borrados que pueden volver
    cancelados_a_mano: set[str] = set()
    n = [0]

    def ficheros():
        return sorted(p for b in BOVEDAS for p in (raiz / b).rglob("*.md") if p.name != "ancla.md")

    def vuelta(w):
        try:
            w.una_vuelta()
        except Muerte:
            reloj[0] += 10_000                          # murió con el trabajo en la mano: quedará huérfano
        except ParadaFinal:
            pass

    for _ in range(60):
        n[0] += 1
        op = rnd.choice(["alta", "alta", "cambio", "cambio", "baja", "regreso", "renombrado", "intercambio",
                         "pasada", "pasada", "worker", "worker", "worker", "worker", "muerte", "parada",
                         "decision", "cancelar", "confirmar"])
        fs = ficheros()
        if op == "alta":
            _escribir(raiz / rnd.choice(BOVEDAS) / f"d{n[0]}.md", rnd.choice(CONTENIDOS), n[0])
        elif op == "cambio" and fs:
            _escribir(rnd.choice(fs), rnd.choice(CONTENIDOS), n[0])
        elif op == "baja" and fs:
            p = rnd.choice(fs)
            limbo.append((p, p.read_text(encoding="utf-8"), p.stat().st_mtime))
            p.unlink()
        elif op == "regreso" and limbo:
            p, texto, m = limbo.pop(rnd.randrange(len(limbo)))
            if not p.exists():
                _escribir(p, texto, 0)
                os.utime(p, (m, m))
        elif op == "renombrado" and fs:
            p = rnd.choice(fs)
            p.rename(p.with_name(f"r{n[0]}.md"))
        elif op == "intercambio" and len(fs) >= 2:
            a, b = rnd.sample(fs, 2)
            if a.parent == b.parent:
                tmp = a.with_name(f"tmp{n[0]}.md")
                a.rename(tmp), b.rename(a), tmp.rename(b)
        elif op == "pasada":
            lector.pasada()
        elif op == "worker":
            vuelta(rnd.choice(workers))
        elif op == "muerte":
            mundo.morir_proxima = rnd.choice(["antes", "despues"])
            vuelta(rnd.choice(workers))
            mundo.morir_proxima = None
        elif op == "parada":
            motor.parar_proxima = True
            vuelta(rnd.choice(workers))
            motor.parar_proxima = False
            # Invariante: con la cola detenida, ningún worker reclama nada ni llama al motor.
            if cola.parada() is not None:
                llamadas = len(motor.llamadas)
                for w in workers:
                    vuelta(w)
                assert len(motor.llamadas) == llamadas and cola.reclamar("intruso") is None
        elif op == "decision":
            _decidir(cola, decisiones)
        elif op == "cancelar":
            vivos = [t for t in cola.trabajos() if t["estado"] in ("pendiente", "ejecutando")]
            if vivos:
                t = rnd.choice(vivos)
                cola.pedir_cancelacion(t["job_id"])
                cancelados_a_mano.add(t["job_id"])
        elif op == "confirmar":
            desap = decisiones.pendientes()["desaparecidos"]
            if desap:
                x = rnd.choice(desap)
                try:
                    decisiones.confirmar_baja(x["vault_id"], x["document_id"], autor="operador", motivo="prueba")
                except ConfiguracionInvalida:
                    pass
            _readmitir(decisiones)
        reloj[0] += rnd.choice([1, 5, 60])

    # Reposo: el tiempo pasa y una persona decide lo pendiente (levanta paradas, reanuda, confirma bajas).
    for ronda in range(80):
        lector.pasada(), lector.pasada()
        for x in decisiones.pendientes()["desaparecidos"]:
            try:
                decisiones.confirmar_baja(x["vault_id"], x["document_id"], autor="operador", motivo="reposo")
            except ConfiguracionInvalida:
                pass
        _readmitir(decisiones)
        _decidir(cola, decisiones, cancelados_a_mano)
        for w in workers:
            for _ in range(200):
                try:
                    if w.una_vuelta() is None:
                        break
                except ParadaFinal:
                    break
        reloj[0] += 4_000                               # más que la espera máxima y que el plazo de huérfanos
        estados = [t["estado"] for t in cola.trabajos()]
        if (cola.parada() is None and "pendiente" not in estados and "ejecutando" not in estados
                and not decisiones.pendientes()["desaparecidos"] and not decisiones.pendientes()["regresos"] and not _a_decidir(cola, cancelados_a_mano)
                and not lector.pendientes_escritor()):
            break
    else:
        pytest.fail("la ingesta no llega al reposo: algo queda bloqueado para siempre")

    # Lo publicado coincide con el disco.
    sin_comprobar = {(t["vault_id"], t["document_id"]) for t in cola.trabajos() if t["job_id"] in cancelados_a_mano}
    for b in BOVEDAS:
        for ruta, f in lector.documentos(ids[b]).items():
            clave = (ids[b], f["document_id"])
            e = mundo.doc.get(clave)
            if f["estado"] == "baja":
                assert (e is None or e.get("retirado")) and not (raiz / b / ruta).is_file(), (b, ruta)
                continue
            assert f["estado"] == "vigente" and not ruta.startswith(DESPLAZADO), (b, ruta, f["estado"])
            p = raiz / b / ruta
            assert p.is_file() and hash_fichero(p) == f["source_hash"], (b, ruta)
            if clave in sin_comprobar:
                continue
            assert e is not None and not e.get("retirado"), (b, ruta)
            assert (e.get("hash"), e.get("revision"), e.get("ruta")) == (f["source_hash"], f["revision"], ruta), \
                (b, ruta, e, {k: f[k] for k in ("document_id", "estado", "revision", "source_hash")},
                 [(t["estado"], t["revision"], json.loads(t["incidencias_json"])[-1:]) for t in cola.trabajos()
                  if t["document_id"] == f["document_id"]])
    recursos.reiniciar_proceso()


def _a_decidir(cola, excluidos=frozenset()):
    continuadas = {t["continuacion_de"] for t in cola.trabajos() if t["continuacion_de"]}
    return [t for t in cola.trabajos() if t["requiere_decision"] and t["estado"] in ("parcial", "fallido")
            and t["job_id"] not in continuadas and t["job_id"] not in excluidos]


def _readmitir(decisiones):
    for x in decisiones.pendientes()["regresos"]:
        try:
            decisiones.readmitir(x["vault_id"], x["document_id"], autor="operador", motivo="ha vuelto", huella=x["source_hash"])
        except (ConfiguracionInvalida, RegresoCambiado):                    # ha vuelto a cambiar o a irse: a la siguiente pasada
            pass


def _decidir(cola, decisiones, excluidos=frozenset()):
    if cola.parada() is not None:
        decisiones.levantar_parada(autor="operador", motivo="guarda revisada", vistas=[p["n"] for p in cola.paradas()])
        recursos.reiniciar_proceso()
    for t in _a_decidir(cola, excluidos):
        decisiones.reanudar(t["job_id"], autor="operador", motivo="decisión de la prueba")
