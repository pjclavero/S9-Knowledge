"""Medición del ESCRITOR CANÓNICO con Neo4j real y un libro inventado (no forma parte de la suite).

    S9K_NEO4J_PRUEBAS_URL=… python integration/herramientas/medir_escritor.py \\
        [--citas 100,1000,5000,10000] [--tope 1800] [--citas-por-fragmento 10] [--fragmentos-por-lote 1] \\
        [--salida informe.json] [--tabla informe.md]

De cada tamaño, sobre una bóveda vacía y en un proceso aparte, por este orden:

- publicar: la primera versión del libro, lote a lote y con el texto de toda la versión, como el worker;
- reingesta_igual: la misma versión, leída otra vez;
- reingesta_1: la versión siguiente, con una de cada cien citas cambiada;
- ocultar_fragmento y deshacer_fragmento: una corrección pequeña y deshacerla;
- candidatas y candidatas_repetida: una consulta del motor recién publicado algo (rehace el índice; sin embeddings) y otra igual;
- ocultar_documento y deshacer_documento: la corrección más grande que hay. Va al final porque es la que antes puede no acabar.

De cada paso: segundos (y cuántos esperando a Neo4j), consultas, registros leídos, registros y relaciones escritos, memoria máxima
del proceso y memoria de Neo4j al acabar (la de Java, orientativa: depende de cuándo limpia). Construir el libro no cuenta.
Exponente: pendiente de log(valor) frente a log(citas). 1 es proporcional; 2, el doble de libro cuesta cuatro veces más.

`--tope`: segundos para TODO un tamaño. Al cumplirse se corta el proceso y el informe dice en qué paso y por dónde iba. Sale con 0
aunque alguno no acabe (es un resultado) y con 1 si algo falla. Borra lo que haya en la base: se niega si no es de pruebas.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RAIZ / "integration"), str(RAIZ / "contracts"), str(RAIZ / "integration" / "tests")]

from escritor_fabrica import CAMPANA, P1, RAIZ as BOVEDA, T0, V, Lote  # noqa: E402
from s9k_contrato.ids import derive_id  # noqa: E402
from s9k_contrato.motor import AlcanceConsulta  # noqa: E402
from s9k_contrato.publicacion import Correction  # noqa: E402
from s9k_integracion.escritor import EscritorCanonico  # noqa: E402
from s9k_integracion.escritor.neo4j_almacen import AlmacenNeo4j, PuertoNeo4j, migrar  # noqa: E402

VARIABLE = "S9K_NEO4J_PRUEBAS_URL"
PASOS = ("publicar", "reingesta_igual", "reingesta_1", "ocultar_fragmento", "deshacer_fragmento", "candidatas", "candidatas_repetida",
         "ocultar_documento", "deshacer_documento")
#: Lo que se mide de cada paso y crece con el tamaño del libro.
CRECEN = ("segundos", "leidos", "escritos", "memoria_mib")
LUGARES = "el puerto|la ermita|el molino viejo|la plaza|el faro|la bodega|el puente|la cantera".split("|")
COSAS = "una llave|un farol|una carta|un mapa|una red|un anillo|una vela|un cuaderno".split("|")


# ----------------------------------------------------------------- contar
class PuertoContado(PuertoNeo4j):
    def __init__(self, driver) -> None:
        super().__init__(driver)
        self.cuenta: Counter = Counter()

    def _ejecutor(self, tx):                                 # type: ignore[override]
        ejecutar = PuertoNeo4j._ejecutor(tx)

        def contado(cypher, parametros):
            antes = time.perf_counter()
            filas = ejecutar(cypher, parametros)
            self.cuenta["neo4j_s"] += time.perf_counter() - antes
            self.cuenta["consultas"] += 1
            self.cuenta["leidos"] += sum("p" in f for f in filas)      # así devuelve el almacén cada registro
            return filas
        return contado


class AlmacenContado(AlmacenNeo4j):
    def __init__(self, puerto: PuertoContado) -> None:
        super().__init__(puerto)
        self.cuenta = puerto.cuenta

    def en_transaccion(self, vault_id, trabajo):
        def envuelto(tx):
            ejecutar = tx.ejecutar

            def contado(plan):
                ejecutar(plan)
                self.cuenta["escritos"] += sum(map(len, plan.crear.values())) + sum(map(len, plan.cambiar.values()))
                self.cuenta["relaciones"] += len(plan.enlazar) + len(plan.desenlazar)
            tx.ejecutar = contado
            return trabajo(tx)
        return super().en_transaccion(vault_id, envuelto)


# ----------------------------------------------------------------- la base
def abrir():
    from neo4j import GraphDatabase
    url = os.environ.get(VARIABLE)
    if not url:
        raise SystemExit(f"falta {VARIABLE}: la base de pruebas, que se vacía")
    return GraphDatabase.driver(url, auth=None)


def vaciar(driver) -> None:
    """Por tandas: un libro grande no cabe en una sola transacción."""
    with driver.session() as s:
        if s.run("MATCH (n) WHERE n.vault_id IS NULL OR n.vault_id <> $v RETURN count(n) AS n", v=V).single()["n"]:
            raise SystemExit("la base indicada contiene datos que no son de pruebas: no se toca")
        while s.run("MATCH (n) WHERE n.vault_id = $v WITH n LIMIT 5000 DETACH DELETE n RETURN count(*) AS n", v=V).single()["n"]:
            pass


def memoria_neo4j(driver) -> float | None:
    try:
        with driver.session() as s:
            r = s.run("CALL dbms.queryJmx('java.lang:type=Memory') YIELD attributes "
                      "RETURN attributes.HeapMemoryUsage.value.properties.used AS b").single()
        return round(r["b"] / 2**20, 1)
    except Exception:  # noqa: BLE001 - no todas las ediciones lo dan: sin medir, no cero
        return None


def _olvidar_maximo() -> None:
    try:
        Path("/proc/self/clear_refs").write_text("5")        # el máximo de memoria vuelve a contar desde aquí
    except OSError:
        pass


def _maximo_mib() -> float | None:
    try:
        linea = next(x for x in Path("/proc/self/status").read_text().splitlines() if x.startswith("VmHWM:"))
        return round(int(linea.split()[1]) / 1024, 1)
    except (OSError, StopIteration):
        return None


# ----------------------------------------------------------------- el libro
def frases(n: int, cambiadas: bool) -> list[tuple[str, str, str, str | None]]:
    """(frase, quién, qué, a quién) de cada cita: unos pocos personajes salen en casi todas y muchos, una vez."""
    azar, cuantos = random.Random(n), max(3, n // 10)
    cambian = {i * 100 + 50 for i in range(n // 100)} if n >= 100 else {n // 2}
    res = []
    for i in range(n):
        quien, otro = (f"Personaje {int(cuantos * azar.random() ** 3)}" for _ in range(2))
        cosa, lugar = azar.choice(COSAS), azar.choice(LUGARES)
        if cambiadas and i in cambian:
            cosa = "un reloj de arena"
        if i % 3 == 0 and quien != otro:
            res.append((f"En {lugar}, {quien} entrega a {otro} {cosa} con la marca {i}.", quien, f"entrega_{i % 7}", otro))
        else:
            res.append((f"{quien} esconde {cosa} con la marca {i} en {lugar}.", quien, f"{cosa} con la marca {i}", None))
    return res


def libro(n: int, por_fragmento: int, por_lote: int, *, revision: int, lectura: str):
    """([(lote, sus fragmentos)], todos los fragmentos de la versión, el libro entero)."""
    l = Lote(lectura, ambito=P1, nivel="partida", doc="libro", revision=revision)
    textos, de_cita = frases(n, revision > 1), {}
    for i in range(0, n, por_fragmento):
        grupo = textos[i:i + por_fragmento]
        l.frase(" ".join(f for f, *_ in grupo), citada=False)
        for f, quien, _, otro in grupo:
            de_cita[l.cita(f)] = (quien, otro)
    menciones: dict[str, list[str]] = {}
    for e, nombres in de_cita.items():
        for x in filter(None, nombres):
            menciones.setdefault(x, []).append(e)
    ids = {x: l.entidad(x, *es) for x, es in menciones.items()}
    for (e, (quien, otro)), (_, _, que, _) in zip(de_cita.items(), textos):
        l.afirma(ids[quien], que if otro else "esconde", ids[otro] if otro else que, e, clave=e)
    lote, chunks = l.lote(validar=False)                     # cada parte la valida el escritor al publicarla
    citas_de: dict[str, list] = {c: [] for c in chunks}
    hechos_de: dict[str, list] = {c: [] for c in chunks}
    fragmento_de = {e.evidence_id: e.chunk_id for e in lote.evidences}
    for e in lote.evidences:
        citas_de[e.chunk_id].append(e)
    for c in lote.claims:
        hechos_de[fragmento_de[c.evidence_ids[0]]].append(c)
    entidades, orden, partes = {e.entity_id: e for e in lote.entities}, list(chunks), []
    for i in range(0, len(orden), por_lote):
        suyos = orden[i:i + por_lote]
        evs = [e for c in suyos for e in citas_de[c]]
        citas: dict[str, list[str]] = {}
        for ev in evs:
            for x in filter(None, de_cita[ev.evidence_id]):
                citas.setdefault(ids[x], []).append(ev.evidence_id)
        partes.append((lote.model_copy(update={
            "batch_id": derive_id("bat", V, lectura, str(i)), "chunk_ids_processed": suyos, "evidences": evs,
            "claims": [x for c in suyos for x in hechos_de[c]],
            "entities": [entidades[x].model_copy(update={"evidence_ids": es}) for x, es in citas.items()],
            "metrics": lote.metrics.model_copy(update={"chunks_received": len(suyos), "chunks_processed": len(suyos),
                                                       "entities_new": len(citas)})}), {c: chunks[c] for c in suyos}))
    return partes, chunks, l


# ----------------------------------------------------------------- un tamaño (proceso hijo)
def _hecho(r) -> None:
    if r.rejected or getattr(r.state, "value", r.state) == "rechazado":
        raise RuntimeError(f"el escritor rechaza lo que se mide: {[(x.code, x.message_es) for x in r.rejected[:3]]}")


def medir(driver, n: int, por_fragmento: int, por_lote: int, decir) -> None:
    puerto = PuertoContado(driver)
    vaciar(driver)
    migrar(puerto)
    esc = EscritorCanonico(AlmacenContado(puerto))
    for a, nombre in ((BOVEDA, "Bóveda"), (CAMPANA, "Campaña"), (P1, "Partida")):
        _hecho(esc.registrar_ambito(a, nombre, "medicion"))

    def paso(que: str, hacer) -> None:
        puerto.cuenta.clear()
        _olvidar_maximo()
        decir({"empieza": que})
        antes = time.perf_counter()
        extra = hacer() or {}
        segundos, c = time.perf_counter() - antes, puerto.cuenta
        decir({"paso": que, "segundos": round(segundos, 3), "neo4j_s": round(c["neo4j_s"], 3),
               **{k: c[k] for k in ("consultas", "leidos", "escritos", "relaciones")},
               "memoria_mib": _maximo_mib(), "neo4j_mib": memoria_neo4j(driver), **extra})

    def publicar(partes, chunks):
        def hacer():
            tiempos, dicho = [], time.perf_counter()
            for k, (lote, suyos) in enumerate(partes, 1):
                antes = time.perf_counter()
                _hecho(esc.publish(lote, suyos, version=chunks))
                tiempos.append(time.perf_counter() - antes)
                if time.perf_counter() - dicho > 5:          # por si se corta: por dónde iba
                    dicho = time.perf_counter()
                    decir({"lotes": k, "de": len(partes), "segundos": round(sum(tiempos), 1), "ultimo_lote_s": round(tiempos[-1], 3)})
            parte = max(1, len(tiempos) // 10)
            return {"lotes": len(tiempos), "s_por_lote_al_empezar": round(sum(tiempos[:parte]) / parte, 4),
                    "s_por_lote_al_acabar": round(sum(tiempos[-parte:]) / parte, 4)}
        return hacer

    def corregir(ident: str, op: str, objetivo: str, payload=None, **kw):
        return lambda: _hecho(esc.apply_correction(Correction(
            schema_version="1.2.0", correction_id=derive_id("cor", V, ident), vault_id=V, op=op, target_ids=[objetivo],
            payload=payload or {}, reason_es="medición", author="medicion", created_at=T0, **kw)))

    partes, chunks, _ = libro(n, por_fragmento, por_lote, revision=1, lectura="primera")
    paso("publicar", publicar(partes, chunks))
    partes, chunks, _ = libro(n, por_fragmento, por_lote, revision=1, lectura="otra-vez")
    paso("reingesta_igual", publicar(partes, chunks))
    partes, chunks, l = libro(n, por_fragmento, por_lote, revision=2, lectura="segunda")
    paso("reingesta_1", publicar(partes, chunks))
    fragmento = l.frases[len(l.frases) // 2]["id"]
    paso("ocultar_fragmento", corregir("fragmento", "cambiar_visibilidad", fragmento, {"nivel": "secreto"}))
    paso("deshacer_fragmento", corregir("deshacer-fragmento", "deshacer", fragmento, undo_of=derive_id("cor", V, "fragmento")))
    busqueda, alcance = esc.crear_lookup(), AlcanceConsulta.de_ambito(P1, "partida")

    def consultar() -> None:
        if not busqueda.find(V, ["Personaje 0"], alcance=alcance):
            raise RuntimeError("la consulta no encuentra a quien más sale en el libro")
    paso("candidatas", consultar)
    paso("candidatas_repetida", consultar)
    paso("ocultar_documento", corregir("documento", "cambiar_visibilidad", l.doc, {"nivel": "secreto"}))
    paso("deshacer_documento", corregir("deshacer-documento", "deshacer", l.doc, undo_of=derive_id("cor", V, "documento")))


# ----------------------------------------------------------------- todos los tamaños
def un_tamano(n: int, a: argparse.Namespace, tope: float) -> dict:
    """`n` = 0: solo vacía la base."""
    orden = [sys.executable, str(Path(__file__).resolve()), "--hijo", str(n), "--citas-por-fragmento", str(a.citas_por_fragmento),
             "--fragmentos-por-lote", str(a.fragmentos_por_lote)]
    antes = time.perf_counter()
    with tempfile.TemporaryFile("w+") as salida, tempfile.TemporaryFile("w+") as errores:
        try:
            rc = subprocess.run(orden, stdout=salida, stderr=errores, timeout=tope).returncode
        except subprocess.TimeoutExpired:                    # `run` ya lo ha matado; el servidor deshace lo que tuviera a medias
            rc = None
        salida.seek(0)
        errores.seek(0)
        lineas, error = salida.read().splitlines(), errores.read()
    res = {"citas": n, "estado": {None: "sin_acabar", 0: "completo"}.get(rc, "fallo"), "total_s": round(time.perf_counter() - antes, 1),
           "pasos": {}}
    en_curso: dict = {}
    for linea in lineas:
        try:
            x = json.loads(linea)
        except ValueError:                                   # la última, si se cortó a medias
            continue
        if "empieza" in x:
            en_curso = {"paso": x["empieza"]}
        elif "paso" in x:
            res["pasos"][x.pop("paso")] = x
            en_curso = {}
        else:
            en_curso |= x
    if rc != 0:
        res["en_curso"] = en_curso or {"paso": "preparar el libro o la base"}
    if rc:
        res["error"] = error.strip().splitlines()[-1:]
        print(error[-4000:], file=sys.stderr)
    return res


def pendiente(puntos: list[tuple[float, float]]) -> float | None:
    """Recta por mínimos cuadrados en escala logarítmica. Los ceros no tienen logaritmo: no cuentan."""
    ps = [(math.log(x), math.log(y)) for x, y in puntos if x > 0 and y > 0]
    if len({x for x, _ in ps}) < 2:
        return None
    mx, my = (sum(c) / len(ps) for c in zip(*ps))
    return round(sum((x - mx) * (y - my) for x, y in ps) / sum((x - mx) ** 2 for x, _ in ps), 2)


def exponentes(tamanos: list[dict]) -> dict:
    """Con todos los tamaños que acabaron cada paso y, aparte, solo entre los dos mayores: ahí se ve lo que viene."""
    res: dict = {}
    for paso in PASOS:
        for que in CRECEN:
            puntos = [(t["citas"], t["pasos"][paso][que]) for t in tamanos if (t["pasos"].get(paso) or {}).get(que)]
            res.setdefault(paso, {})[que] = {"todos": pendiente(puntos), "dos_mayores": pendiente(sorted(puntos)[-2:]), "tamanos": len(puntos)}
    return res


def tabla(inf: dict) -> str:
    def v(x) -> str:
        return "—" if x is None else str(x)
    filas = ["# Medición del escritor", "",
             f"Libro inventado, {inf['citas_por_fragmento']} citas por fragmento y {inf['fragmentos_por_lote']} fragmentos por lote. "
             f"Tope: {inf['tope_s']} s por tamaño. «—»: no medido.", "",
             "| Citas | Paso | Segundos | En Neo4j | Consultas | Leídos | Escritos | Relaciones | Memoria (MiB) | Neo4j (MiB) | s/lote al empezar → acabar |",
             "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for t in inf["tamanos"]:
        for paso in PASOS:
            x = t["pasos"].get(paso)
            if x is None:
                que = "no terminó" if t.get("en_curso", {}).get("paso") == paso else "no se llegó"
                filas.append(f"| {t['citas']} | {paso} | **{que}** | | | | | | | | |")
                continue
            lote = f"{x['s_por_lote_al_empezar']} → {x['s_por_lote_al_acabar']}" if "s_por_lote_al_acabar" in x else ""
            filas.append(f"| {t['citas']} | {paso} | " + " | ".join(v(x[k]) for k in (
                "segundos", "neo4j_s", "consultas", "leidos", "escritos", "relaciones", "memoria_mib", "neo4j_mib")) + f" | {lote} |")
    for t in inf["tamanos"]:
        if t["estado"] != "completo":
            c = t["en_curso"]
            donde = f", lote {c['lotes']} de {c['de']}, el último en {c['ultimo_lote_s']} s" if "lotes" in c else ""
            filas += ["", f"**{t['citas']} citas: {'no terminó' if t['estado'] == 'sin_acabar' else 'FALLÓ'}** a los {t['total_s']} s, "
                          f"en «{c['paso']}»{donde}. {' '.join(t.get('error', []))}".rstrip()]
    filas += ["", "## Exponente de crecimiento", "", "Todos los tamaños acabados / solo los dos mayores. 1 = proporcional al libro; "
              "0 = no depende de él.", "", "| Paso | Tiempo | Leídos | Escritos | Memoria |", "|---|---|---|---|---|"]
    for paso, x in inf["exponentes"].items():
        filas.append(f"| {paso} | " + " | ".join(f"{v(x[q]['todos'])} / {v(x[q]['dos_mayores'])}" for q in CRECEN) + " |")
    return "\n".join(filas) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Mide el escritor canónico con Neo4j de pruebas.")
    p.add_argument("--citas", default="100,1000,5000,10000")
    p.add_argument("--tope", type=float, default=1800, help="segundos por tamaño")
    p.add_argument("--citas-por-fragmento", type=int, default=10)
    p.add_argument("--fragmentos-por-lote", type=int, default=1, help="el worker publica de uno en uno")
    p.add_argument("--salida", type=Path)
    p.add_argument("--tabla", type=Path)
    p.add_argument("--hijo", type=int, help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    if a.hijo is not None:
        driver = abrir()
        try:
            if a.hijo:
                medir(driver, a.hijo, a.citas_por_fragmento, a.fragmentos_por_lote, lambda x: print(json.dumps(x), flush=True))
            else:
                vaciar(driver)
        finally:
            driver.close()
        return 0
    abrir().close()                                          # sin la variable, se dice antes de empezar
    inf: dict = {"citas_por_fragmento": a.citas_por_fragmento, "fragmentos_por_lote": a.fragmentos_por_lote, "tope_s": a.tope, "tamanos": []}
    for n in sorted({int(x) for x in a.citas.split(",")}):
        print(f"{n} citas…", file=sys.stderr, flush=True)
        inf["tamanos"].append(un_tamano(n, a, a.tope))
        inf["exponentes"] = exponentes(inf["tamanos"])
        if a.salida:                                         # tras cada tamaño: si se corta el trabajo, queda lo medido
            a.salida.write_text(json.dumps(inf, ensure_ascii=False, indent=1))
        if a.tabla:
            a.tabla.write_text(tabla(inf))
    limpia = un_tamano(0, a, 600)["estado"] == "completo"
    print(tabla(inf))
    if not limpia:
        print("la base de pruebas no se ha podido vaciar al acabar", file=sys.stderr)
    return 0 if limpia and all(t["estado"] != "fallo" for t in inf["tamanos"]) else 1


if __name__ == "__main__":
    sys.exit(main())
