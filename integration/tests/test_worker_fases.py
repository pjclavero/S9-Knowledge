"""Worker en dos fases: el análisis de Stanza va en un proceso hijo (con su reserva) y el proceso del worker, que
hace la fase LLM, no carga Stanza nunca; el análisis guardado y vigente se reutiliza al reanudar (28-12). Y lo que
pidió la revisión: plazo de la fase LLM, coordinador que ve el modelo, espera con tope, ventana y E5 suelto."""
from __future__ import annotations

import json
import os
import sys
import types
from pathlib import Path

import pytest

from s9k_contrato.ejecucion import JobState

from s9k_integracion import orden_worker, recursos
from s9k_integracion.administracion_proveedores import NO_ES_EVALUACION
from s9k_integracion.cola import MAX_REINTENTOS_PASAJEROS
from s9k_integracion.errores import ConfiguracionInvalida, ParadaFinal, ProveedorNoDisponible
from s9k_integracion.recursos import Coordinador
from s9k_integracion.worker import (EN_ESPERA_GUARDA, ProveedoresInvalidos, Worker, comprobar_modelo_visible,
                                    hash_fichero)

from test_cola_worker import TEXTO, EscritorDoble, MotorDoble, Muerte, entorno  # noqa: F401 - fixture
from test_administracion_proveedores import adm  # noqa: F401 - fixture
from test_orden_worker import _main as main_orden, cfg  # noqa: F401 - fixture

ESPEC = "test_worker_fases:crear_motor"


def _anotar(clave: str, valor) -> None:
    """Registro entre procesos (`S9K_DOBLE_REGISTRO`): lo que hizo cada motor y en qué proceso."""
    ruta = os.environ.get("S9K_DOBLE_REGISTRO")
    if not ruta:
        return
    p = Path(ruta)
    d = json.loads(p.read_text()) if p.exists() else {}
    d.setdefault(clave, []).append(valor)
    p.write_text(json.dumps(d))


def _registro(tmp_path) -> dict:
    r = tmp_path / "registro.json"
    return json.loads(r.read_text()) if r.exists() else {}


class MotorConFases:
    """Doble con la API de fases de A: con `S9K_STANZA_DIR` construye su «Stanza» (y anota su pid); `process` exige
    el análisis precalculado y no tener Stanza; carga E5 si el conjunto lo trae."""
    name, version = "doble-fases-worker", "0"

    def __init__(self, max_caracteres_ventana: int = 1200) -> None:
        self.config = types.SimpleNamespace(max_caracteres_ventana=max_caracteres_ventana, correferencia=True)
        self.analizador = object() if os.environ.get("S9K_STANZA_DIR") else None
        if self.analizador is not None:
            _anotar("pid_con_stanza", os.getpid())

    def analizar(self, chunks):
        assert self.analizador is not None
        _anotar("analizados", len(chunks))
        d = os.environ.get("S9K_RECURSOS_DIR")
        if d:      # reservas vivas cuando el hijo ya analiza: la suya y, si las hubiera, las del padre
            _anotar("sucesos", ["analisis", sorted(r["tipo"] for r in Coordinador(Path(d)).estado()["reservas"])])
        return {"configuracion": {"correferencia": True, "max_caracteres_ventana": self.config.max_caracteres_ventana},
                "fragmentos": {c.chunk_id: {} for c in chunks}}

    def process(self, chunks, ctx, analisis_precalculado=None):
        assert self.analizador is None and analisis_precalculado is not None
        assert {c.chunk_id for c in chunks} <= set(analisis_precalculado["fragmentos"])
        _anotar("lotes", [c.chunk_id for c in chunks])
        _anotar("plazos", ctx.deadline_seconds)
        e5 = getattr(ctx.providers, "embeddings", None)
        if e5 is not None:
            e5.cargar()                    # como la búsqueda de candidatas: E5 queda cargado en el worker
        return MotorDoble().process(chunks, ctx)


def crear_motor(**opciones):
    return MotorConFases(**opciones)


def crear_motor_otra_ventana(**_):
    return MotorConFases(max_caracteres_ventana=2000)          # no toma la ventana que se le pide


class E5Doble:
    """E5 de prueba: se carga por `carga_pesada` (reserva residente) y se suelta como `EmbeddingsLocales.liberar`."""

    def __init__(self) -> None:
        self.cargado = False

    def cargar(self) -> None:
        if not self.cargado:
            with recursos.carga_pesada("embeddings", "E5 de prueba"):
                self.cargado = True
            _anotar("sucesos", ["e5_cargado"])

    def liberar(self) -> None:
        if self.cargado:
            self.cargado = False
            _anotar("sucesos", ["e5_liberado"])
        recursos.soltar_residente("embeddings")


class ConjuntoDoble:
    def __init__(self) -> None:
        self.embeddings = E5Doble()

    def liberar_modelos(self) -> None:
        self.embeddings.liberar()


def _preparar(tmp_path, monkeypatch, **coord) -> Coordinador:
    """Como en producción: el worker NO va bajo `recursos ejecutar` y toma sus reservas por fase."""
    monkeypatch.setenv("S9K_DOBLE_REGISTRO", str(tmp_path / "registro.json"))
    monkeypatch.setenv("S9K_STANZA_DIR", str(tmp_path))            # para el hijo; el worker la retira al cargar
    for v in ("S9K_RESERVA_TIPO", "S9K_RESERVA_TICKET"):
        monkeypatch.delenv(v, raising=False)
    c = Coordinador(tmp_path / "recursos", capacidad_mib=10**6, memoria=lambda: 10**6, rss=lambda pids: 0, **coord)
    monkeypatch.setenv("S9K_RECURSOS_DIR", str(c.directorio))
    recursos.usar_coordinador(c)
    pruebas = Path(__file__).parent
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(pruebas), str(pruebas.parent),
                                                      os.environ.get("PYTHONPATH", "")]))
    return c


def _worker(raiz, cola, escritor, coord, tmp_path, **kw):
    kw.setdefault("motor_spec", ESPEC)
    return Worker(cola=cola, raiz=raiz, escritor=escritor, crear_lookup=escritor.crear_lookup, latido_s=3600,
                  max_caracteres=60, lote_fragmentos=10, evaluacion=NO_ES_EVALUACION, coordinador=coord,
                  dir_reanudacion=tmp_path / "estado" / "reanudacion", python=sys.executable, **kw)


def test_el_worker_no_carga_stanza_y_reanuda_sin_reanalizar(entorno, tmp_path, monkeypatch):
    raiz, cola, job, reloj, _ = entorno
    coord = _preparar(tmp_path, monkeypatch)
    escritor = EscritorDoble(morir=(1, "antes"))
    with pytest.raises(Muerte):                                    # muere tras el análisis, al publicar
        _worker(raiz, cola, escritor, coord, tmp_path, worker_id="w1").una_vuelta()
    reg = _registro(tmp_path)
    assert reg["pid_con_stanza"] and os.getpid() not in reg["pid_con_stanza"]     # Stanza solo en el hijo
    assert os.environ["S9K_STANZA_DIR"] == str(tmp_path)
    n_analizados = sum(reg["analizados"])
    assert n_analizados >= 3 and len(reg["lotes"]) == 1            # lotes de ventanas completas, no uno por fragmento
    reloj[0] += 10_000                                             # huérfano: otro worker lo retoma
    escritor.morir = None
    assert _worker(raiz, cola, escritor, coord, tmp_path, worker_id="w2").ejecutar(espera_s=0) == 0
    reg = _registro(tmp_path)
    assert len(reg["pid_con_stanza"]) == 1 and sum(reg["analizados"]) == n_analizados   # no se reanaliza
    assert cola.progreso(job).state == JobState.completo_sin_hechos
    assert sorted(reg["lotes"][-1]) == sorted(escritor.publicados)  # todo el documento, publicado y confirmado


def test_un_analisis_guardado_incompatible_se_rehace(entorno, tmp_path, monkeypatch):
    """M1: guardado con otra configuración no cuenta como hecho: se analiza otra vez (no queda pendiente)."""
    raiz, cola, job, reloj, _ = entorno
    coord = _preparar(tmp_path, monkeypatch)
    escritor = EscritorDoble(morir=(1, "antes"))
    with pytest.raises(Muerte):
        _worker(raiz, cola, escritor, coord, tmp_path, worker_id="w1").una_vuelta()
    guardados = list((tmp_path / "estado" / "reanudacion").rglob("analisis/*.json"))
    assert guardados
    for f in guardados:
        d = json.loads(f.read_text())
        d["configuracion"]["max_caracteres_ventana"] = 999
        f.write_text(json.dumps(d))
    reloj[0] += 10_000
    escritor.morir = None
    assert _worker(raiz, cola, escritor, coord, tmp_path, worker_id="w2").ejecutar(espera_s=0) == 0
    assert len(_registro(tmp_path)["pid_con_stanza"]) == 2       # el hijo volvió a analizar
    assert cola.progreso(job).state == JobState.completo_sin_hechos


def test_segundo_trabajo_seguido_el_hijo_arranca_con_e5_suelto_y_sin_reservas_del_padre(entorno, tmp_path,
                                                                                         monkeypatch):
    raiz, cola, _, _, _ = entorno
    otro = raiz / "BovedaA" / "notas" / "b.txt"
    otro.write_text(TEXTO.replace("Ana", "Eva"), encoding="utf-8")
    cola.encolar("boveda-a", "BovedaA", "notas/b.txt", hash_fichero(otro))
    coord = _preparar(tmp_path, monkeypatch)
    escritor = EscritorDoble()
    assert _worker(raiz, cola, escritor, coord, tmp_path, proveedores=ConjuntoDoble()).ejecutar(espera_s=0) == 0
    sucesos = _registro(tmp_path)["sucesos"]
    # El primer trabajo carga E5; antes del análisis del segundo, el worker lo suelta. El hijo solo ve su reserva.
    assert [x[0] for x in sucesos] == ["analisis", "e5_cargado", "e5_liberado", "analisis", "e5_cargado"]
    assert [x[1] for x in sucesos if x[0] == "analisis"] == [["stanza_coref"], ["stanza_coref"]]
    assert all(t["estado"] == "completo_sin_hechos" for t in cola.trabajos())


def test_el_plazo_de_la_fase_llm_cuenta_desde_el_fin_del_analisis(entorno, tmp_path, monkeypatch):
    """A1: un análisis (o una espera de turno) más largo que el plazo no deja al primer lote con 1 s."""
    raiz, cola, job, _, _ = entorno
    coord = _preparar(tmp_path, monkeypatch)
    ahora = [0.0]

    def analisis_largo(self, t, latido, lotes, extra):
        ahora[0] += 1000.0
        return lambda g: {"fragmentos": {c.chunk_id: {} for c in g}}
    monkeypatch.setattr(Worker, "_analizar_en_hijo", analisis_largo)
    w = _worker(raiz, cola, EscritorDoble(), coord, tmp_path, plazo_s=100.0, reloj=lambda: ahora[0])
    assert w.ejecutar(espera_s=0) == 0
    assert _registro(tmp_path)["plazos"] == [100.0]
    assert cola.progreso(job).state == JobState.completo_sin_hechos


def test_sin_turno_para_stanza_se_aplaza_con_el_motivo_del_coordinador(entorno, tmp_path, monkeypatch):
    """A3: con el modelo del producto residente, la espera tiene tope; el trabajo se aplaza diciendo por qué."""
    raiz, cola, job, _, _ = entorno
    coord = _preparar(tmp_path, monkeypatch, ollama=lambda: [{"name": "qwen2.5:7b"}])
    _worker(raiz, cola, EscritorDoble(), coord, tmp_path, espera_analisis_max_s=0.0).una_vuelta()
    t = cola.trabajo(job)
    inc = json.dumps(json.loads(t["incidencias_json"]), ensure_ascii=False)
    assert t["estado"] == "pendiente" and "analisis_sin_turno" in inc and "modelo_generativo_cargado" in inc
    assert "pid_con_stanza" not in _registro(tmp_path)              # Stanza no llegó a cargarse
    # M2 (revisión de 1788a23f): con la guarda permitiendo, la falta de turno SÍ cuenta (si no, espera sin fin).
    assert int(t["reintentos"]) == 1


def _conjunto(url, modelo="qwen2.5:7b", keep_alive="5m"):
    con = types.SimpleNamespace(base_url=url, model=modelo, keep_alive=keep_alive)
    opcion = types.SimpleNamespace(modelo=types.SimpleNamespace(conexion=con))
    return types.SimpleNamespace(generation=types.SimpleNamespace(opciones=[opcion]), verification=None, por_funcion={})


@pytest.mark.parametrize("entorno_ollama, conjunto, motivo", [
    (None, _conjunto("http://modelos.invalid:11434"), "S9K_OLLAMA_URL"),
    ("http://otro.invalid:11434", _conjunto("http://modelos.invalid:11434"), "otro servidor"),
    ("http://modelos.invalid:11434", _conjunto("http://modelos.invalid:11434", modelo="otro:1b"), "S9K_MODELOS_PRODUCTO"),
    ("http://modelos.invalid:11434", _conjunto("http://modelos.invalid:11434", keep_alive="-1"), "keep_alive"),
    ("http://modelos.invalid:11434/", _conjunto("http://modelos.invalid:11434"), None),
])
def test_el_coordinador_tiene_que_ver_el_modelo_del_producto(tmp_path, monkeypatch, entorno_ollama, conjunto, motivo):
    """A2 (y A3, keep_alive): si el coordinador no vería a Qwen residente, no se empieza."""
    monkeypatch.setenv("S9K_RECURSOS_DIR", str(tmp_path))
    for v in ("S9K_MODELOS_PRODUCTO", "S9K_BLOQUEAN_STANZA", "S9K_OLLAMA_URL"):
        monkeypatch.delenv(v, raising=False)
    if entorno_ollama:
        monkeypatch.setenv("S9K_OLLAMA_URL", entorno_ollama)
    if motivo is None:
        comprobar_modelo_visible(conjunto)
    else:
        with pytest.raises(ConfiguracionInvalida, match=motivo):
            comprobar_modelo_visible(conjunto)


@pytest.mark.parametrize("cambio", [{"max_caracteres": 4000}, {"max_caracteres_ventana": 2000}])
def test_una_ventana_mayor_que_la_reserva_se_rechaza_al_arrancar(tmp_path, cambio):
    """A4: ni el fragmento ni la ventana por encima de la ventana medida de la reserva de Stanza."""
    (tmp_path / "montaje").mkdir()
    f = tmp_path / "worker.json"
    f.write_text(json.dumps({"raiz": str(tmp_path / "montaje"), "estado": str(tmp_path / "estado"),
                             "evaluacion": NO_ES_EVALUACION, **cambio}), encoding="utf-8")
    with pytest.raises(ConfiguracionInvalida, match="ventana medida"):
        orden_worker.leer_config(f)


def test_un_motor_que_no_toma_la_ventana_para_en_vez_de_seguir(entorno, tmp_path, monkeypatch):
    """A4: tras cargar se comprueba la ventana del motor; si no es la del worker, parada (el análisis no casaría)."""
    raiz, cola, _, _, _ = entorno
    coord = _preparar(tmp_path, monkeypatch)
    w = _worker(raiz, cola, EscritorDoble(), coord, tmp_path, motor_spec="test_worker_fases:crear_motor_otra_ventana")
    with pytest.raises(ParadaFinal, match="ventana_distinta"):
        w.motor()


# ------------------------------------------------------------------ arreglos menores tras el ensayo real (28-12)
class AdmDoble:
    """Administración de proveedores de prueba: su huella cambia cuando «la web» cambia la configuración."""

    def __init__(self, fallo=None) -> None:
        self.huella, self.fallo, self.conjuntos = "v1", fallo, []

    def huella_configuracion(self):
        return self.huella

    def construir(self, *, evaluacion):
        if self.fallo is not None:
            raise self.fallo
        self.conjuntos.append(ConjuntoDoble())
        return self.conjuntos[-1]


def test_refrescar_el_conjunto_suelta_los_modelos_del_viejo(entorno, tmp_path):
    """4: un cambio en la web reconstruye el conjunto; el viejo suelta E5 antes (no quedan dos cargados)."""
    raiz, cola, _, _, _ = entorno
    adm = AdmDoble()
    w = _worker(raiz, cola, EscritorDoble(), None, tmp_path, administracion=adm)
    viejo = w.conjunto()
    viejo.embeddings.cargado = True
    adm.huella = "v2"
    w.refrescar_conjunto()
    assert viejo.embeddings.cargado is False and w.conjunto() is not viejo


@pytest.mark.parametrize("fallo", [ConfiguracionInvalida("el modelo otro:1b no está en S9K_MODELOS_PRODUCTO"),
                                   ProveedorNoDisponible("no hay proveedor de generación disponible")])
def test_proveedores_que_no_sirven_detienen_antes_de_stanza_sin_gastar_el_trabajo(entorno, tmp_path, monkeypatch,
                                                                                    fallo):
    """1: la configuración de proveedores rota se detecta antes del análisis: ni Stanza, ni error_interno en cada
    documento; el trabajo vuelve a la cola intacto y el worker para con su motivo."""
    raiz, cola, job, _, _ = entorno
    coord = _preparar(tmp_path, monkeypatch)
    w = _worker(raiz, cola, EscritorDoble(), coord, tmp_path, administracion=AdmDoble(fallo))
    with pytest.raises(ProveedoresInvalidos, match="proveedores_no_validos"):
        w.una_vuelta()
    t = cola.trabajo(job)
    assert t["estado"] == "pendiente" and int(t["reintentos"]) == 0 and t["bloqueado_por"] is None
    assert "pid_con_stanza" not in _registro(tmp_path)


def test_sin_proveedor_activo_al_arrancar_sale_con_codigo_2_y_su_motivo(tmp_path, monkeypatch, capsys):
    """3: salida 2 con mensaje, no una traza (que el servicio relanzaría sin fin)."""
    from s9k_integracion.administracion_proveedores import AdministracionProveedores
    (tmp_path / "montaje").mkdir()

    def sin_proveedor(self, **_):
        raise ProveedorNoDisponible("no hay proveedor de generación disponible")
    monkeypatch.setattr(AdministracionProveedores, "construir", sin_proveedor)
    f = tmp_path / "worker.json"
    f.write_text(json.dumps({"raiz": str(tmp_path / "montaje"), "estado": str(tmp_path / "estado"),
                             "proveedores": str(tmp_path / "proveedores"), "evaluacion": NO_ES_EVALUACION,
                             "motor": ESPEC}), encoding="utf-8")
    assert orden_worker.main(["--config", str(f), "--una-pasada"], escritor=EscritorDoble()) == 2
    salida = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert salida["salida"] == 2 and "sin proveedor activo" in salida["error"]


def _guarda_que(monkeypatch, permitido, clase="denegada"):
    from s9k_integracion import vigilancia
    monkeypatch.setattr(vigilancia, "consultar_guarda_vigente", lambda orden: {
        "configurada": True, "permitido": permitido, "motivo": "guarda_denegada: salida 1", "clase": clase})


def test_con_la_guarda_denegando_no_se_reclama_nada_y_la_emergencia_si_para(entorno, tmp_path, monkeypatch):
    """2: denegación ordinaria = espera del entorno: no se reclama el trabajo ni se gasta nada; se vuelve a
    preguntar en el siguiente ciclo. Solo la emergencia que distingue la guarda es parada definitiva."""
    raiz, cola, job, _, _ = entorno
    conjunto = ConjuntoDoble()
    w = _worker(raiz, cola, EscritorDoble(), _preparar(tmp_path, monkeypatch), tmp_path, proveedores=conjunto)
    conjunto.embeddings.cargar()                                        # E5 cargado de un trabajo anterior
    _guarda_que(monkeypatch, False)
    assert w.una_vuelta() == EN_ESPERA_GUARDA
    assert conjunto.embeddings.cargado is False                         # M1: mientras espera, no retiene E5
    t = cola.trabajo(job)
    assert t["estado"] == "pendiente" and t["bloqueado_por"] is None and int(t["reintentos"]) == 0
    assert w.ejecutar(espera_s=0) == 0                                  # una pasada: termina sin tocarlo
    _guarda_que(monkeypatch, False, clase="emergencia")
    with pytest.raises(ParadaFinal, match="guarda_emergencia"):
        w.una_vuelta()
    assert "guarda_emergencia" in cola.parada()["motivo"]               # M3: la web la enseña y se puede levantar
    recursos.reiniciar_proceso()


def test_la_guarda_durante_el_analisis_aplaza_sin_gastar_reintentos(entorno, tmp_path, monkeypatch):
    """2: `analisis_en_espera` (guarda durante el análisis) no consume el contador ni pide decisión humana."""
    raiz, cola, job, reloj, _ = entorno
    coord = _preparar(tmp_path, monkeypatch)
    monkeypatch.setattr(Worker, "_vigia_analisis", lambda self, t, latido: "guarda: guarda_denegada: salida 1")

    def hijo_abortado_por_el_vigia(self, orden, vigia):     # sin lanzar el hijo: lo que hace el vigía al abortarlo
        assert vigia()
        return recursos.SALIDA_ABORTADA_POR_VIGIA
    monkeypatch.setattr(Worker, "_ejecutar_hijo", hijo_abortado_por_el_vigia)
    w = _worker(raiz, cola, EscritorDoble(), coord, tmp_path)
    for _ in range(MAX_REINTENTOS_PASAJEROS + 2):                        # más veces que el tope de reintentos
        assert w.una_vuelta() == JobState.pendiente.value
        t = cola.trabajo(job)
        assert t["estado"] == "pendiente" and int(t["reintentos"]) == 0 and not t["requiere_decision"]
        reloj[0] += 10_000                                               # pasa su espera
    assert "analisis_en_espera" in t["incidencias_json"] and "sin gastar reintentos" in t["incidencias_json"]


def crear_motor_guarda(**opciones):
    m = MotorConFases(**opciones)

    def process(chunks, ctx, analisis_precalculado=None):
        raise recursos.GuardaEnEspera("guarda_denegada_mas_de_20_min: guarda_denegada: salida 1 (antes de llm)")
    m.process = process
    return m


def test_la_guarda_agotada_en_la_fase_llm_es_espera_no_parada(entorno, tmp_path, monkeypatch):
    """2: la pausa larga de la guarda (más de 20 min) aplaza sin contar; no es ParadaFinal ni detiene la cola."""
    raiz, cola, job, _, _ = entorno
    coord = _preparar(tmp_path, monkeypatch)
    w = _worker(raiz, cola, EscritorDoble(), coord, tmp_path, motor_spec="test_worker_fases:crear_motor_guarda")
    assert w.una_vuelta() == JobState.pendiente.value
    t = cola.trabajo(job)
    assert int(t["reintentos"]) == 0 and "guarda_en_espera" in t["incidencias_json"] and cola.parada() is None


def test_guarda_denegando_con_ollama_y_busqueda_reales_el_trabajo_espera_entero(entorno, adm, ollama, tmp_path,
                                                                                  monkeypatch):
    """Prueba conjunta (revisión de 1788a23f): guarda de verdad (orden externa) que deja reclamar y luego deniega;
    `OllamaGenerativo` (servidor doble) y la búsqueda con E5 en proceso, de verdad, por `carga_pesada`. El motor es
    un doble que, como el de A (`es_pasajera`), deja salir la excepción pasajera. Resultado: el trabajo vuelve a
    `pendiente` con `reintentos=0`, ningún fragmento fallido, a Ollama no llega nada y solo se publica lo
    confirmado; con la guarda permitiendo otra vez, termina."""
    from s9k_contrato.proveedores import ProviderConfig as PC

    from s9k_integracion import vigilancia
    from s9k_integracion.busqueda import BusquedaCandidatos, PerfilConsulta
    from s9k_integracion.embeddings import ConfigEmbeddings, EmbeddingsLocales

    from conftest import SentenceTransformerSimulado
    from test_administracion_proveedores import GENERATIVAS, YO, _local
    from test_cola_worker import _worker as worker_doble
    from test_embeddings_busqueda import _cand
    from test_espera_y_cambios_en_marcha import _publico
    raiz, cola, job, reloj, _ = entorno
    _local(adm, ollama.url)
    adm.seleccionar(YO, {f: ["loc"] for f in GENERATIVAS})
    permiso = tmp_path / "permiso"
    guarda = tmp_path / "guarda.sh"
    guarda.write_text(f"#!/bin/sh\n[ -e '{permiso}' ] && exit 0\nexit 1\n")
    guarda.chmod(0o700)
    monkeypatch.setenv("S9K_IA_GUARDA_CMD", str(guarda))
    monkeypatch.setattr(recursos, "PAUSA_GUARDA_MAX_S", 0.0)          # sin pausas reales: GuardaEnEspera enseguida
    coord = _preparar(tmp_path, monkeypatch)
    e5 = EmbeddingsLocales(PC(provider_id="st-local", kind="local_en_proceso", local=True, capabilities=["embeddings"],
                              model="intfloat/multilingual-e5-small"),
                           ConfigEmbeddings(ruta_local="<dir_modelos>/e5", revision="rev"),
                           fabrica=lambda c: SentenceTransformerSimulado())
    busqueda = BusquedaCandidatos(e5)
    busqueda.registrar("boveda-a", [_cand("boveda-a", "Rodrigo")])     # hay corpus: la vía semántica carga E5
    w: dict = {}

    def denegar():
        permiso.unlink(missing_ok=True)
        vigilancia._VIGENTES.clear()

    def permitir():
        permiso.write_text("")
        vigilancia._VIGENTES.clear()

    def al_llamar(n):
        if n == 2:                       # a mitad del documento la guarda deniega: generación real
            denegar()
            w["w"].conjunto().generation.generate(_publico())
        if n == 3:                       # en la reanudación: la búsqueda real (carga E5)
            denegar()
            busqueda.find_contextual("boveda-a", PerfilConsulta(name="Ana", context=["Ana cruzó el río"]), 5)
    escritor = EscritorDoble()
    w["w"] = worker_doble(raiz, cola, MotorDoble(al_llamar), escritor, administracion=adm, coordinador=coord,
                          crear_lookup=lambda conjunto: busqueda, lote_fragmentos=1)

    def sin_gasto():
        t = cola.trabajo(job)
        assert t["estado"] == "pendiente" and int(t["reintentos"]) == 0 and not t["requiere_decision"]
        assert cola.progreso(job).chunks_failed == 0 and "guarda_en_espera" in t["incidencias_json"]
        assert sorted(escritor.publicados) == sorted(cola.hechos(*_hechos(t)))     # nada a medias
        assert ollama.peticiones == [] and cola.parada() is None

    def _hechos(t):
        return t["vault_id"], t["document_id"], t["source_hash"], w["w"].version_fragmentos(int(t.get("revision") or 1))

    permitir()
    assert w["w"].una_vuelta() == "pendiente"                            # la generación, con la guarda denegando
    sin_gasto()
    reloj[0] += 10_000
    assert w["w"].una_vuelta() == EN_ESPERA_GUARDA                       # sigue denegando: no se reclama
    permitir()
    assert w["w"].una_vuelta() == "pendiente"                            # la búsqueda, con la guarda denegando
    sin_gasto()
    reloj[0] += 10_000
    permitir()
    assert w["w"].ejecutar(espera_s=0) == 0
    t = cola.trabajo(job)
    assert t["estado"] == "completo_sin_hechos" and int(t["reintentos"]) == 0 and cola.progreso(job).chunks_failed == 0
    assert ollama.peticiones == []


# ------------------------------------------------------------------ arranque con una parada en pie (VM110, 28-12)
def test_con_la_parada_en_pie_no_se_tocan_proveedores_y_se_siguen_revisando_carpetas(cfg, tmp_path, capsys,
                                                                                      monkeypatch):
    """Con la cola detenida, el arranque no construye proveedores (ni pregunta a Ollama cada minuto) y un proveedor
    mal puesto no tapa la parada con un 2: sale con 7. La revisión de carpetas sigue haciéndose."""
    from s9k_integracion.administracion_proveedores import AdministracionProveedores
    from s9k_integracion.cola import Cola
    llamadas = []

    def construir(self, **_):
        llamadas.append(1)
        raise ProveedorNoDisponible("no hay proveedor de generación disponible")
    monkeypatch.setattr(AdministracionProveedores, "construir", construir)
    c = {**cfg, "proveedores": str(tmp_path / "proveedores")}
    (tmp_path / "estado").mkdir(exist_ok=True)
    cola = Cola(tmp_path / "estado" / "cola.db")
    cola.detener(None, "otro-worker", "guarda_emergencia: prueba")
    for _ in range(2):
        recursos.reiniciar_proceso()
        rc, r = main_orden(tmp_path, c, capsys=capsys)
        assert rc == 7 and "cola detenida" in r["parada"]
    assert llamadas == []
    assert len(cola.trabajos()) == 1                     # el documento estable entró en la cola: se revisaron carpetas


def test_sin_e5_al_arrancar_sale_con_codigo_2_y_su_motivo(cfg, tmp_path, capsys, monkeypatch):
    """El E5 que declara la instalación (`S9K_E5_DIR`) y no está: código 2 con su motivo, no una traza."""
    monkeypatch.setenv("S9K_E5_DIR", str(tmp_path / "sin-e5"))          # sin modules.json
    rc, r = main_orden(tmp_path, {**cfg, "proveedores": str(tmp_path / "proveedores")}, capsys=capsys)
    assert rc == 2 and "embeddings_no_disponibles" in r["error"] and "S9K_E5_DIR" in r["error"]
    assert recursos._PROCESO["parada"] is None
