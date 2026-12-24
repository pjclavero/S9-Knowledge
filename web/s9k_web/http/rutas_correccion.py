"""Corregir lo publicado (editar, retirar, fusionar, separar) y pasar un documento a otro ámbito.

De lo publicado, por ahora, solo se enseña lo que cambiaría: es la propia orden sin su huella, que no escribe nada. No se puede confirmar
desde aquí hasta que el escritor compruebe la revisión. Un documento se ensaya primero y se pasa después, con la huella del ensayo."""
from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from s9k_contrato.comun import ElementoRef, Etiqueta, TipoElemento as T
from s9k_contrato.conocimiento import Modality, Polarity

from ..errores import AmbitoNoDisponible, OrdenNoAplicable, PeticionInvalida
from ..vistas import CambiosView
from .nucleo import Boveda, Web, falta_motivo, formulario, ir
from .rutas_boveda import BASE
from .rutas_ordenes import como_se_lee, elemento, nivel_valido
from .sesion import Formulario

#: Qué se corrige de cada clase, y cómo se dice.
QUE = {T.entidad: {"nombre": "Cambiar su nombre", "tipo": "Cambiar su tipo", "fusion": "Es la misma que otra", "retirar": "Retirarla"},
       T.afirmacion: {"polaridad": "Se afirma o se niega", "modalidad": "Es un hecho o no", "sentido": "Está del revés", "retirar": "Retirarla"},
       T.equivalencia_identidad: {"retirar": "No son la misma: separarlas"}}
SIMULACRO = "Consulta de lo que cambiaría"


def registrar(app: FastAPI, web: Web) -> None:
    CORREGIR, MOVER = BASE + "/corregir/{tipo}/{elemento_id}", BASE + "/documentos/{document_id}/ambito"

    def ensayar(b: Boveda, e: ElementoRef, que: str, valor: str) -> CambiosView:
        """Sin huella, las órdenes solo dicen qué cambiaría."""
        if que not in QUE[e.tipo]:
            raise PeticionInvalida
        if que == "retirar":
            return b.ordenar("retirar", e.id, SIMULACRO)
        if que == "fusion":
            return b.ordenar("fusionar", e.id, [valor], SIMULACRO)
        if que == "nombre":
            return b.ordenar("editar_entidad", e.id, SIMULACRO, nombre=valor)
        if que == "tipo":
            tipo = next((Etiqueta(code=n.key, label_es=n.label_es) for n in b.q.arbol() if n.key == valor), None)
            if tipo is None:
                raise PeticionInvalida
            return b.ordenar("editar_entidad", e.id, SIMULACRO, tipo=tipo)
        c = b.q.afirmacion(e.id)
        if que == "sentido":
            if c.object_entity_id is None:
                raise PeticionInvalida
            cambios: dict[str, Any] = {"subject_id": c.object_entity_id, "object_entity_id": c.subject_id}
        else:
            campo, opciones = ("polarity", Polarity) if que == "polaridad" else ("modality", Modality)
            if valor not in {x.value for x in opciones}:
                raise PeticionInvalida
            cambios = {campo: valor}
        return b.ordenar("editar_afirmacion", e.id, cambios, SIMULACRO)

    @app.get(CORREGIR, response_model=None)
    def que_cambiaria(request: Request, vault_id: str, tipo: str, elemento_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        b.exigir_dirigir()                                    # antes de mirar qué se pide
        e, estado = elemento(request, tipo, elemento_id, tuple(QUE)), 200
        texto, _, volver = como_se_lee(request, b, e)
        que, valor = (request.query_params.get(k) or "" for k in ("que", "valor"))
        busca, v, hallados, avisos = (request.query_params.get("busca") or "").strip(), None, [], []
        if que == "fusion" and not valor:
            hallados = [x for x in b.q.autocompletar(busca[:200], 20) if x.entity_id != e.id] if busca else []
        elif que and (valor or que in ("retirar", "sentido")):
            try:
                v = ensayar(b, e, que, valor)
            except OrdenNoAplicable as x:
                estado, avisos = x.estado, [x.mensaje_es]
        c = b.q.afirmacion(e.id) if e.tipo == T.afirmacion else None
        return web.pagina(request, "corregir.html", estado, boveda=b, e=e, texto=texto, volver=volver, que=que, valor=valor, busca=busca, v=v,
                          opciones={k: t for k, t in QUE[e.tipo].items() if k != "sentido" or (c is not None and c.object_entity_id)},
                          c=c, hallados=hallados, tipos=b.q.arbol() if e.tipo == T.entidad else [], otra=b.nombrar(valor) if que == "fusion" else None,
                          polaridades=list(Polarity), modalidades=list(Modality), errores=avisos)

    # ------------------------------------------------------------- pasar un documento a otro ámbito
    def moviendo(request: Request, b: Boveda, document_id: str, estado: int = 200, errores: list[str] | None = None, informe: Any = None,
                 f: Formulario | None = None) -> Response:
        d = b.q.documento(document_id).documento
        aqui = d.ambito_id == b.activo
        return web.pagina(request, "mover.html", estado, boveda=b, d=d, aqui=aqui, destinos=b.ordenar("destinos") if aqui else [], inf=informe,
                          puesto={k: f.texto(k) if f else "" for k in ("destino", "nivel", "motivo")}, errores=errores or [])

    @app.get(MOVER, response_model=None)
    def mover(request: Request, vault_id: str, document_id: str) -> Response:
        b = Boveda(web, request, vault_id)
        b.exigir_clasificar()
        return moviendo(request, b, document_id)

    @app.post(MOVER, response_model=None)
    def pasar(request: Request, vault_id: str, document_id: str) -> Response:
        """Sin huella se ensaya. No es un GET porque el ensayo consta en el registro."""
        b, f = Boveda(web, request, vault_id), formulario(request)
        b.exigir_clasificar()
        d = b.q.documento(document_id).documento
        motivo, huella = f.texto("motivo"), f.texto("huella") or None
        nivel = nivel_valido(f.texto("nivel")).value if f.texto("nivel") else None
        if errores := falta_motivo(motivo):
            return moviendo(request, b, document_id, PeticionInvalida.estado, errores, f=f)
        try:
            inf = b.ordenar("reclasificar_documento", document_id, f.texto("destino"), motivo, nivel=nivel, huella_simulada=huella)
        except (OrdenNoAplicable, AmbitoNoDisponible) as e:
            return moviendo(request, Boveda(web, request, vault_id), document_id, e.estado, [e.mensaje_es], f=f)
        if huella is None:
            return moviendo(request, b, document_id, informe=inf, f=f)
        b.al_dia()
        return web.pagina(request, "movido.html", boveda=b, d=d, inf=inf, destino=f.texto("destino"))
