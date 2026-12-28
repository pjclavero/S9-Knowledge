"""Servicio de configuración de proveedores. Solo servidor falso local; ninguna clave ni llamada real."""
from __future__ import annotations

import json

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import FinishReason, GenerationRequest

from s9k_integracion.administracion_proveedores import (AVISO_OLLAMA, AVISO_PASARELA, NO_ES_EVALUACION, PERFILES,
                                                        AdministracionProveedores)
from s9k_integracion.credenciales import ENV_CLAVE_MAESTRA
from s9k_integracion.errores import (ConfiguracionInvalida, CosteAgotado, CredencialNoDisponible, DestinoNoPermitido, EnvioNoPermitido,
                                     ErrorIntegracion, ParadaFinal)
from s9k_integracion.politica import VARIABLE_EVALUACION

from boveda_prueba import BOVEDA, en_boveda  # noqa: F401
from conftest import SentenceTransformerSimulado

#: Los envíos a externos de este módulo llevan material de una bóveda declarada y autorizada.
pytestmark = pytest.mark.usefixtures("en_boveda")

U, P, R = PrivacyClass.publico, PrivacyClass.privado, PrivacyClass.reservado
CLAVE = "clave-falsa-de-prueba-wxyz"
PRECIOS = {"coste_max_eur": 1.0, "precio_entrada_eur_mtok": 1.0, "precio_salida_eur_mtok": 2.0}
GENERATIVAS = ("entidades", "relaciones", "atributos", "eventos_cronologia")
YO = "admin@prueba"
NO = NO_ES_EVALUACION


@pytest.fixture
def adm(tmp_path):
    return AdministracionProveedores(tmp_path / "prov", env={ENV_CLAVE_MAESTRA: "m" * 40})


def _externo(adm, url, pid="ext", **params):
    return adm.alta(YO, {"provider_id": pid, "kind": "openai_compatible", "local": False, "priority": 0,
                         "capabilities": ["generacion", "verificacion"], "model": "modelo-x",
                         "params": {**PRECIOS, "timeout_s": 5, **params}}, base_url=url)


def _local(adm, url, pid="loc"):
    adm.alta(YO, {"provider_id": pid, "kind": "ollama", "local": True, "capabilities": ["generacion", "verificacion"],
                  "model": "modelo-l", "params": {"num_ctx": 8192, "timeout_s": 5}}, base_url=url)
    adm.activar(YO, pid, True)


def _listo(adm, url):
    """Un externo con todos los pasos expresos dados, menos la selección."""
    _externo(adm, url)
    adm.guardar_credencial(YO, "ext", CLAVE)
    adm.permitir_externos(YO, True)
    adm.activar(YO, "ext", True)
    adm.autorizar_boveda(YO, "ext", BOVEDA)


def _chat():
    return {"model": "modelo-x", "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5}}


def _req(privacy=U):
    return GenerationRequest(prompt="x", max_tokens=8, privacy=privacy)


def test_todo_desactivado_y_cada_paso_es_expreso(adm, ollama):
    v = _externo(adm, ollama.url)
    assert not v["enabled"] and not v["allows_private_data"] and v["credencial"] == {"existe": False, "pista": None}
    with pytest.raises(ConfiguracionInvalida, match="no están permitidos"):
        adm.activar(YO, "ext", True)
    adm.permitir_externos(YO, True)
    with pytest.raises(ConfiguracionInvalida, match="credencial"):
        adm.activar(YO, "ext", True)
    adm.guardar_credencial(YO, "ext", CLAVE)
    adm.activar(YO, "ext", True)
    adm.autorizar_boveda(YO, "ext", BOVEDA)
    _local(adm, ollama.url)
    # Activo, con más prioridad y sin seleccionar: no se usa.
    assert [o.cfg.provider_id for o in adm.construir(evaluacion=NO).generation.opciones] == ["loc"]
    with pytest.raises(ConfiguracionInvalida, match="relevo"):
        adm.seleccionar(YO, {f: ["loc", "ext"] for f in GENERATIVAS})
    with pytest.raises(ConfiguracionInvalida, match="mismos proveedores"):
        adm.seleccionar(YO, {"entidades": ["ext"]})
    adm.seleccionar(YO, {f: ["ext", "loc"] for f in GENERATIVAS})
    ps = adm.construir(evaluacion=NO)
    assert [o.cfg.provider_id for o in ps.generation.opciones] == ["ext", "loc"]
    assert ps.verification.proveedor.provider_id == "loc"
    ollama.programar(_chat())
    assert ps.generation.generate(_req()).finish_reason == FinishReason.stop
    assert adm.ver("ext")["coste"]["gastado_eur"] == pytest.approx(30e-6)      # consumo acumulado
    adm.baja(YO, "ext")
    assert adm.ajustes()["seleccion"] == {f: ["loc"] for f in GENERATIVAS}
    assert _externo(adm, ollama.url)["coste"]["gastado_eur"] == pytest.approx(30e-6)   # la baja no borra el gasto


def test_la_credencial_entra_y_no_sale(adm, tmp_path, ollama):
    _externo(adm, ollama.url)
    assert adm.guardar_credencial(YO, "ext", CLAVE)["pista"].endswith("wxyz")
    todo = json.dumps([adm.listar(), adm.auditoria(), adm.ajustes()]) + "".join(
        f.read_text() for f in (tmp_path / "prov").iterdir())
    assert CLAVE not in todo
    assert all((f.stat().st_mode & 0o077) == 0 for f in (tmp_path / "prov").glob("*.json*"))
    with pytest.raises(CredencialNoDisponible) as e:     # rompería la cabecera HTTP y el error la repetiría
        adm.guardar_credencial(YO, "ext", CLAVE + "\nX: y")
    assert CLAVE not in str(e.value)
    for malos in ({"api_key": CLAVE}, {"coste_max_eur": float("nan")}, {"coste_max_eur": True}, {"protocolo": "otro"}):
        with pytest.raises(ConfiguracionInvalida) as e:
            _externo(adm, ollama.url, "otro", **malos)
        assert CLAVE not in str(e.value)
    with pytest.raises(ConfiguracionInvalida):
        adm.alta(YO, {"provider_id": "otro", "secret_ref": "proveedor-ext"}, base_url=ollama.url)


@pytest.mark.parametrize("que", ["base_url", "model"])
def test_cambiar_el_destino_anula_lo_concedido(adm, ollama, que):
    _listo(adm, ollama.url)
    adm.aceptar_privado(YO, "ext", confirmacion="ext")
    adm.autorizar_en_evaluacion(YO, "ext", "H1", referencia="DP-99")
    assert adm.editar(YO, "ext", {"priority": 5})["enabled"]                    # lo demás no cambia el destino
    cambio = {"base_url": "https://otro.example/v1"} if que == "base_url" else {}
    v = adm.editar(YO, "ext", {} if cambio else {"model": "otra-casa/modelo-y"}, **cambio)
    assert not v["enabled"] and not v["credencial"]["existe"] and v["privado"] is None and v["evaluaciones"] == {}
    assert not adm.credenciales.existe("proveedor-ext")
    assert not adm.politica(NO).permite(P, adm.configuracion("ext"))


def test_privado_con_aceptacion_y_reservado_nunca(adm, ollama):
    _listo(adm, ollama.url)
    adm.seleccionar(YO, {f: ["ext"] for f in GENERATIVAS})
    with pytest.raises(EnvioNoPermitido):
        adm.construir(evaluacion=NO).generation.generate(_req(P))
    with pytest.raises(ConfiguracionInvalida):
        adm.aceptar_privado(YO, "ext", confirmacion="sí")
    adm.aceptar_privado(YO, "ext", confirmacion="ext")
    ollama.programar(_chat())
    adm.construir(evaluacion=NO).generation.generate(_req(P))
    with pytest.raises(EnvioNoPermitido):
        adm.construir(evaluacion=NO).generation.generate(_req(R))
    adm.retirar_privado(YO, "ext")
    with pytest.raises(EnvioNoPermitido):
        adm.construir(evaluacion=NO).generation.generate(_req(P))
    assert len(ollama.peticiones) == 1


def test_en_evaluacion_solo_con_autorizacion_para_esa(adm, ollama, monkeypatch):
    _listo(adm, ollama.url)
    cfg = adm.configuracion("ext")
    assert adm.politica(NO).permite(U, cfg) and not adm.politica("H1").permite(U, cfg)
    monkeypatch.setenv(VARIABLE_EVALUACION, "H2")        # olvidar el argumento no abre la puerta
    assert not adm.politica(NO).permite(U, cfg)
    with pytest.raises(EnvioNoPermitido):
        adm.probar(YO, "ext", coste_aceptado_eur=1.0)
    with pytest.raises(ConfiguracionInvalida):
        adm.autorizar_en_evaluacion(YO, "ext", "H1", referencia=" ")
    adm.autorizar_en_evaluacion(YO, "ext", "H1", referencia="DP-99")
    assert not adm.politica("H1").permite(U, cfg)        # el proceso está en H2
    assert not adm.politica("H2").permite(U, cfg)        # y la autorización era para H1
    monkeypatch.setenv(VARIABLE_EVALUACION, "H1")
    assert adm.politica("H1").permite(U, cfg) and not adm.politica("H1").permite(R, cfg)
    adm.retirar_de_evaluacion(YO, "ext", "H1")
    assert not adm.politica("H1").permite(U, cfg) and ollama.peticiones == []


def test_se_sabe_si_contesta_cada_ollama_activado_sin_anotar_nada_ni_preguntar_a_los_externos(adm, ollama, monkeypatch):
    _listo(adm, ollama.url)
    _local(adm, ollama.url)
    _local(adm, ollama.url, "apagado")
    adm.activar(YO, "apagado", False)
    preguntas, contesta = [], [{"ok": True}, {"error": "no responde"}]
    monkeypatch.setattr(adm, "_probar_ollama", lambda cfg, url: preguntas.append(cfg.provider_id) or contesta.pop(0))
    antes = adm.auditoria()
    assert adm.modelos_locales() == [{"proveedor_id": "loc", "modelo": "modelo-l"}] and preguntas == []
    assert [adm.modelo_contesta("loc") for _ in range(2)] == [{"contesta": ok, "error": e} for ok, e in ((True, None), (False, "no responde"))]
    for otro in ("ext", "apagado", "no-existe"):
        with pytest.raises(ConfiguracionInvalida):
            adm.modelo_contesta(otro)
    assert preguntas == ["loc", "loc"] and adm.auditoria() == antes


def test_prueba_de_conexion_a_peticion_y_con_coste_declarado(adm, ollama):
    _externo(adm, ollama.url)
    adm.guardar_credencial(YO, "ext", CLAVE)
    maximo = adm.coste_maximo_prueba("ext")["coste_max_eur"]
    with pytest.raises(ConfiguracionInvalida, match="importe"):
        adm.probar(YO, "ext", coste_aceptado_eur=maximo / 2)
    with pytest.raises(EnvioNoPermitido):                # externos sin permitir
        adm.probar(YO, "ext", coste_aceptado_eur=maximo)
    adm.permitir_externos(YO, True)
    assert ollama.peticiones == []
    ollama.programar(_chat())
    r = adm.probar(YO, "ext", coste_aceptado_eur=maximo)
    assert r["ok"] and r["coste_eur"] == pytest.approx(30e-6) and r["coste_eur"] <= maximo
    assert not adm.ver("ext")["enabled"]                 # probar no activa
    ollama.programar({"error": CLAVE}, estado=401)
    r = adm.probar(YO, "ext", coste_aceptado_eur=maximo)
    assert not r["ok"] and "autenticacion_rechazada" in r["error"] and CLAVE not in json.dumps([r, adm.auditoria()])
    adm.editar(YO, "ext", {"params": {**PRECIOS, "coste_max_eur": 40e-6}})
    with pytest.raises(CosteAgotado):
        adm.probar(YO, "ext", coste_aceptado_eur=maximo)
    assert len(ollama.peticiones) == 2
    # Ollama: solo se pregunta si el modelo está; no se genera nada.
    _local(adm, ollama.url)
    assert "modelo_no_listado" in adm.probar(YO, "loc", coste_aceptado_eur=0)["error"]
    ollama.tags = {"models": [{"name": "modelo-l:latest"}]}
    assert adm.probar(YO, "loc", coste_aceptado_eur=0)["ok"] and len(ollama.peticiones) == 2


def test_un_conjunto_ya_construido_obedece_lo_que_cambia(adm, ollama):
    otro = type(ollama)()
    try:
        _listo(adm, ollama.url)
        adm.aceptar_privado(YO, "ext", confirmacion="ext")
        adm.seleccionar(YO, {f: ["ext"] for f in GENERATIVAS})
        vivo = adm.construir(evaluacion=NO).generation
        directo = vivo.opciones[0].modelo                # también por debajo de la traza
        for _ in range(9):
            ollama.programar(_chat())
        vivo.generate(_req(P))
        assert len(ollama.peticiones) == 1

        def nada(privacy):
            for g in (vivo, directo):
                with pytest.raises(EnvioNoPermitido):
                    g.generate(_req(privacy))
            assert len(ollama.peticiones) == n
        n = 1
        adm.retirar_privado(YO, "ext")
        nada(P)
        vivo.generate(_req(U))
        n = 2
        adm.permitir_externos(YO, False)
        nada(U)
        adm.permitir_externos(YO, True)
        adm.activar(YO, "ext", False)
        nada(U)
        adm.activar(YO, "ext", True)
        adm.editar(YO, "ext", {"params": {**PRECIOS, "timeout_s": 5, "coste_max_eur": 0.5}})
        nada(U)                                          # llevaba dentro el tope anterior
        adm.editar(YO, "ext", {}, base_url=otro.url)
        adm.guardar_credencial(YO, "ext", "clave-falsa-nueva-0000")
        adm.activar(YO, "ext", True)
        adm.aceptar_privado(YO, "ext", confirmacion="ext")
        nada(U)
        # Aunque fallara la consulta, la credencial nueva no se descifra para la dirección antigua.
        with pytest.raises(CredencialNoDisponible):
            adm.credenciales.obtener("proveedor-ext", directo.base_url)
        adm.baja(YO, "ext")
        nada(U)
        assert otro.peticiones == []
    finally:
        otro.cerrar()


def test_un_local_que_sale_a_la_nube_no_es_local(adm, ollama):
    def alta(pid, modelo, kind="ollama", url=ollama.url):
        return adm.alta(YO, {"provider_id": pid, "kind": kind, "local": True, "capabilities": ["generacion"],
                             "model": modelo, "params": {"num_ctx": 8192, "timeout_s": 5}}, base_url=url)
    for kind in ("ollama", "openai_compatible"):
        with pytest.raises(DestinoNoPermitido):
            alta("nube", "x:120b-cloud", kind)
    remoto = {"models": [{"name": "alias:latest", "remote_host": "https://nube.example"}, {"name": "propio:latest"}]}
    ollama.tags = remoto
    with pytest.raises(DestinoNoPermitido):              # sin el sufijo, pero la API lo declara
        alta("nube", "alias")
    assert alta("loc", "propio")["avisos"] == []
    with pytest.raises(DestinoNoPermitido):
        adm.editar(YO, "loc", {"model": "alias"})
    with pytest.raises(DestinoNoPermitido):
        adm.editar(YO, "loc", {"model": "x:cloud"})
    adm.activar(YO, "loc", True)
    ollama.tags = {"models": [{"name": "propio", "remote_model": "x"}]}         # el alias se creó después
    with pytest.raises(DestinoNoPermitido):
        adm.construir(evaluacion=NO)
    ollama.tags = {"error": "?"}
    assert alta("loc2", "propio")["avisos"] == [AVISO_OLLAMA]
    assert alta("pasarela", "m", "openai_compatible")["avisos"] == [AVISO_PASARELA]
    assert ollama.peticiones == []


def test_hay_que_decir_si_es_una_evaluacion(adm, ollama, monkeypatch):
    _listo(adm, ollama.url)
    adm.seleccionar(YO, {f: ["ext"] for f in GENERATIVAS})
    with pytest.raises(TypeError):
        adm.construir()
    for valor in (None, "", "H9"):
        with pytest.raises(ConfiguracionInvalida):
            adm.construir(evaluacion=valor)
    vivo = adm.construir(evaluacion=NO).generation
    for valor in ("", " ", "h1", "otra"):                # presente pero vacía o desconocida: bloquea
        monkeypatch.setenv(VARIABLE_EVALUACION, valor)
        with pytest.raises(EnvioNoPermitido):
            vivo.generate(_req())
    assert ollama.peticiones == []


def test_registro_de_quien_cambio_que(adm, ollama, monkeypatch):
    _externo(adm, ollama.url)
    adm.editar(YO, "ext", {"params": {**PRECIOS, "coste_max_eur": 2.0}})
    ult = adm.auditoria()[0]
    assert (ult["actor"], ult["accion"], ult["proveedor"]) == (YO, "edicion", "ext")
    antes, despues = ult["detalle"]["cambios"]["params"]
    assert antes["coste_max_eur"] == 1.0 and despues["coste_max_eur"] == 2.0
    with pytest.raises(ConfiguracionInvalida):
        adm.permitir_externos(" ", True)

    def lleno(_):
        raise OSError("disco lleno")
    monkeypatch.setattr(adm, "_anotar", lleno)
    with pytest.raises(OSError):                         # sin registro no hay cambio
        adm.permitir_externos(YO, True)
    with pytest.raises(OSError):
        adm.guardar_credencial(YO, "ext", CLAVE)
    assert not adm.ajustes()["externos_permitidos"] and not adm.credenciales.existe("proveedor-ext")


def test_direcciones_en_el_alta(adm, red_estricta):
    for url in ("http://servicio.example/v1", "https://127.0.0.1/v1", "https://u:c@servicio.example", "file:///etc/x"):
        with pytest.raises(ErrorIntegracion):
            _externo(adm, url)
    adm.alta(YO, {"provider_id": "propio", "kind": "openai_compatible", "local": True, "capabilities": ["generacion"],
                  "model": "m"}, base_url="http://127.0.0.1:8000/v1")          # servidor compatible propio: sí
    for i, (nombre, perfil) in enumerate(PERFILES.items()):
        if perfil["base_url"]:
            assert not _externo(adm, perfil["base_url"], f"p{i}", **perfil["params"])["enabled"], nombre


# ------------------------------------------------------------------ embeddings que declara la instalación
@pytest.fixture
def e5(tmp_path, monkeypatch):
    """`S9K_E5_DIR` con un modelo simulado; devuelve las cargas hechas (rutas)."""
    import sentence_transformers

    cargas = []

    def cargar(ruta, **kw):
        cargas.append(ruta)
        return SentenceTransformerSimulado()
    d = tmp_path / "e5"
    d.mkdir()
    (d / "modules.json").write_text("[]")
    monkeypatch.setenv("S9K_E5_DIR", str(d))
    monkeypatch.setenv("S9K_E5_REVISION", "rev-de-prueba")
    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", cargar)
    return cargas


def test_los_embeddings_de_la_instalacion_se_cargan_al_usarlos(adm, ollama, e5):
    _local(adm, ollama.url)
    ps = adm.construir(evaluacion=NO)
    assert ps.embeddings is not None and e5 == []        # construir no carga nada
    v = ps.embeddings.embed(["un nombre"], R)            # y la configuración guardada no lo rechaza por no tener ficha
    assert v.dimension == 64 and v.model.digest == "rev-de-prueba"
    recurso = ps.embeddings.recurso("x")
    assert (recurso.license, recurso.revision, recurso.model) == ("MIT", "rev-de-prueba", "intfloat/multilingual-e5-small")
    assert len(e5) == 1
    ps.liberar_modelos()
    ps.liberar_modelos()                                 # sin modelo cargado no hace nada
    ps.embeddings.embed(["otro"], R)
    assert len(e5) == 2


def test_quien_elige_otros_embeddings_no_recibe_los_de_la_instalacion(adm, ollama, e5, tmp_path):
    _local(adm, ollama.url)
    adm.alta(YO, {"provider_id": "propios", "kind": "openai_compatible", "local": True, "capabilities": ["embeddings"],
                  "model": "modelo-e", "params": {"timeout_s": 5}}, base_url=ollama.url)
    adm.activar(YO, "propios", True)
    assert adm.construir(evaluacion=NO).embeddings.proveedor.provider_id == "propios"
    # Los de la instalación ni se miran: que falten no impide trabajar con los que alguien eligió.
    (tmp_path / "e5" / "modules.json").unlink()
    assert adm.construir(evaluacion=NO).embeddings.proveedor.provider_id == "propios" and e5 == []
    (tmp_path / "e5" / "modules.json").write_text("[]")
    adm.activar(YO, "propios", False)
    adm.alta(YO, {"provider_id": "st-local", "kind": "local_en_proceso", "local": True, "capabilities": ["embeddings"],
                  "model": "intfloat/multilingual-e5-small", "params": {}})
    # Dado de alta y apagado: no se confunde con el de la instalación; encendido, usa sus pesos.
    assert adm.construir(evaluacion=NO).embeddings.proveedor.provider_id == "st-local-e5"
    adm.activar(YO, "st-local", True)
    ps = adm.construir(evaluacion=NO)
    assert ps.embeddings.proveedor.provider_id == "st-local" and ps.embeddings.embed(["x"], P).dimension == 64


def test_embeddings_declarados_que_no_cargan_paran_con_su_motivo(adm, ollama, e5, monkeypatch, tmp_path):
    import sentence_transformers

    _local(adm, ollama.url)
    ps = adm.construir(evaluacion=NO)
    (tmp_path / "e5" / "modules.json").unlink()
    with pytest.raises(ParadaFinal, match="embeddings_no_disponibles.*modules.json") as e:
        adm.construir(evaluacion=NO)
    assert str(tmp_path) not in str(e.value)             # el motivo se ve en la web: sin rutas

    def roto(ruta, **kw):
        raise ValueError(f"pesos dañados en {ruta}")
    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", roto)
    with pytest.raises(ParadaFinal, match="embeddings_no_disponibles.*ValueError") as e:
        ps.embeddings.vectores(["x"])
    assert str(tmp_path) not in str(e.value)
