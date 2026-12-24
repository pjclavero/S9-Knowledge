"""Política de salida de datos hacia proveedores de IA (§11, REQ-18).

La decisión contractual es `s9k_contrato.proveedores.puede_enviar`. Este módulo
la aplica SIEMPRE y le añade una compuerta del despliegue que solo puede
restringir, nunca ampliar:

- `reservado` nunca sale a un proveedor externo (lo garantiza ya el contrato);
- `privado` a un externo solo con autorización expresa: el proveedor debe
  declarar `allows_private_data` **y** figurar en `privado_autorizado` (lista
  de autorizaciones del propietario, fuera del formulario del proveedor);
- `publico` a un externo solo si el despliegue habilita externos
  (`externos_permitidos`, apagado por defecto) y el proveedor está habilitado;
- los proveedores locales reciben todo;
- un externo solo recibe algo con una bóveda declarada (`uso.con_uso`) para la que está autorizado
  (`bovedas_autorizadas`; por defecto, ninguna). SIN bóveda declarada se niega (un olvido no abre la puerta),
  con dos excepciones explícitas: la prueba de conexión (`prueba_de_conexion`, solo con su texto fijo propio)
  y una evaluación para la que el propietario autorizó a ese proveedor. La caída de un local nunca abre la
  puerta a un externo: el relevo es solo hacia locales (`trazas.ProveedorTrazado`);
- en una evaluación (`modo_evaluacion`, o la variable `S9K_EVALUACION` del proceso con el nombre de la
  evaluación, `EVALUACIONES`; presente pero vacía o desconocida también cuenta) ningún externo recibe nada, salvo autorización expresa del
  propietario para ese proveedor y esa evaluación concreta.

La misma regla se aplica a lo que acompaña al texto (contexto recuperado,
evidencias y alias de candidatas): `mas_restrictiva` calcula la clase del
conjunto y `admite` dice si un dato cabe en una petición de cierta clase.
Adaptado de la idea de `visibilidades_admitidas` y `VISIBILIDADES_REMOTO_MAX`
de `legacy/v3/data-engine/app/knowledge_v3/proveedores_ia.py@v3-archivada`
(tope en el código, no una casilla del formulario).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable, Mapping

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import ProviderConfig, puede_enviar

from .uso import boveda_en_curso

#: Indicador de evaluación de todo el proceso: basta con que quien lanza la evaluación la fije.
VARIABLE_EVALUACION = "S9K_EVALUACION"
EVALUACIONES = frozenset({"B02.4", "H1", "H2"})

_ORDEN = {PrivacyClass.publico: 0, PrivacyClass.privado: 1, PrivacyClass.reservado: 2}


def mas_restrictiva(*clases: PrivacyClass | None) -> PrivacyClass:
    """La clase más restrictiva. Sin datos o con una clase desconocida: `reservado` (falla cerrado)."""
    vistas = [PrivacyClass(c) for c in clases if c is not None]
    if not vistas or len(vistas) != len(clases):
        return PrivacyClass.reservado
    return max(vistas, key=_ORDEN.__getitem__)


def admite(peticion: PrivacyClass, dato: PrivacyClass | None) -> bool:
    """¿Puede viajar un dato de clase `dato` dentro de una petición de clase `peticion`?"""
    if dato is None:
        return False
    return _ORDEN[PrivacyClass(dato)] <= _ORDEN[PrivacyClass(peticion)]


@dataclass(frozen=True)
class PoliticaSalida:
    """Compuerta del despliegue. Por defecto: ningún externo."""

    externos_permitidos: bool = False
    privado_autorizado: frozenset[str] = field(default_factory=frozenset)
    #: Evaluación local (B02.4, H1): solo proveedores locales, pase lo que pase con el resto de la
    #: configuración. Ningún externo recibe nada ni genera coste (orden del propietario, 20-12).
    modo_evaluacion: bool = False
    #: Nombre de la evaluación en curso y proveedores que el propietario autorizó expresamente para ELLA.
    evaluacion: str = ""
    autorizados_en_evaluacion: frozenset[str] = field(default_factory=frozenset)
    #: Bóvedas cuyo material puede recibir cada externo (provider_id → bóvedas). Sin entrada: ninguna.
    bovedas_autorizadas: Mapping[str, frozenset[str]] = field(default_factory=dict, hash=False)
    #: SOLO para `AdministracionProveedores.probar`: una petición con su texto fijo propio, sin material de bóveda.
    prueba_de_conexion: bool = False
    #: Consulta de la configuración VIGENTE antes de cada envío (motivo de rechazo o None). Un conjunto de
    #: proveedores vive horas: lo que se retira desde la web debe valer para la petición siguiente.
    revalidar: Callable[[PrivacyClass, ProviderConfig], str | None] | None = field(default=None, repr=False)

    def bloqueado_por_evaluacion(self, cfg: ProviderConfig) -> bool:
        """¿Hay una evaluación en curso (declarada aquí o en el proceso) que excluye a este externo?"""
        del_proceso = os.environ.get(VARIABLE_EVALUACION)
        if cfg.local or not (self.modo_evaluacion or self.evaluacion or del_proceso is not None):
            return False
        if self.evaluacion not in EVALUACIONES or (del_proceso is not None and del_proceso.strip() != self.evaluacion):
            return True
        return cfg.provider_id not in self.autorizados_en_evaluacion

    def motivo_rechazo(self, privacy: PrivacyClass, cfg: ProviderConfig) -> str | None:
        """None si se permite; si no, el motivo (sin datos del documento)."""
        privacy = PrivacyClass(privacy)
        if self.revalidar is not None:
            # La configuración GUARDADA manda (la de la web, leída en este momento, con su política completa): ni lo
            # retirado sigue valiendo, ni lo autorizado después queda tapado por la copia de cuando se construyó.
            return self.revalidar(privacy, cfg)
        if not puede_enviar(privacy, cfg):
            if not cfg.enabled:
                return "proveedor_deshabilitado"
            if privacy == PrivacyClass.reservado:
                return "reservado_nunca_a_externos"
            return "privado_sin_autorizacion_del_proveedor"
        if cfg.local:
            return None
        if self.bloqueado_por_evaluacion(cfg):
            return "modo_evaluacion_solo_local"
        if not self.externos_permitidos:
            return "externos_no_habilitados_en_el_despliegue"
        if privacy == PrivacyClass.privado and cfg.provider_id not in self.privado_autorizado:
            return "privado_sin_autorizacion_expresa"
        if self.prueba_de_conexion:
            return None
        boveda = boveda_en_curso()
        if boveda is None:
            if self.evaluacion in EVALUACIONES and cfg.provider_id in self.autorizados_en_evaluacion:
                return None                             # evaluación autorizada expresamente para este proveedor
            return "sin_boveda_declarada"
        if boveda not in self.bovedas_autorizadas.get(cfg.provider_id, frozenset()):
            return "boveda_sin_autorizacion_para_el_proveedor"
        return None

    def permite(self, privacy: PrivacyClass, cfg: ProviderConfig) -> bool:
        return self.motivo_rechazo(privacy, cfg) is None
