"""Importación de la configuración de proveedores de la V3 (`providers.env`, `nvidia.env`).

Copiado y adaptado de `legacy/v3/data-engine/app/knowledge_v3/proveedores_ia.py@v3-archivada`
(`semilla_de_entorno`, `DEFECTO_ENDPOINT_NVIDIA`, `DEFECTO_MODELO_NVIDIA`,
`DEFECTO_MODELO_OLLAMA`) y de los nombres de clave de
`legacy/v3/data-engine/app/external_ai/registry.py@v3-archivada` (`nvidia_config`).

La V3 sembraba la base de datos de proveedores desde `S9K_OLLAMA_*` y `S9K_NVIDIA_*`.
Aquí la misma semilla produce `ProviderConfig` del contrato:

- Ollama (`S9K_OLLAMA_URL`): proveedor local de generación y verificación;
- NVIDIA (`S9K_NVIDIA_*`): proveedor `openai_compatible` externo, **importado
  siempre deshabilitado** (`enabled=False`) aunque la V3 dijera
  `S9K_NVIDIA_ENABLED=true`: se conserva como proveedor configurable y se habilita
  desde la web; nunca se usa automáticamente. Tampoco hereda
  `S9K_EXTERNAL_AI_ALLOW_PRIVATE_CONTENT`: `allows_private_data=False`.
- La clave (`S9K_NVIDIA_API_KEY`) **no** entra en la configuración: el proveedor
  lleva `secret_ref` y, si se da un almacén, el valor se guarda cifrado en él
  (AES-GCM, `credenciales.py`). El resumen solo lista NOMBRES de clave.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from s9k_contrato.proveedores import ProviderConfig

from .credenciales import AlmacenCredenciales
from .externos import validar_url_base

DEFECTO_ENDPOINT_NVIDIA = "https://integrate.api.nvidia.com/v1"
DEFECTO_MODELO_NVIDIA = "meta/llama-3.3-70b-instruct"
DEFECTO_MODELO_OLLAMA = "qwen2.5:7b"
ID_OLLAMA = "ollama-v3"
ID_NVIDIA = "nvidia-v3"
REF_CLAVE_NVIDIA = "nvidia-v3-api-key"

#: Claves de la V3 que se reconocen. Ninguna otra se interpreta.
CLAVES_OLLAMA = ("S9K_OLLAMA_URL", "S9K_OLLAMA_MODEL", "S9K_OLLAMA_TIMEOUT", "S9K_OLLAMA_RETRIES")
CLAVES_NVIDIA = ("S9K_NVIDIA_ENABLED", "S9K_NVIDIA_BASE_URL", "S9K_NVIDIA_API_KEY", "S9K_NVIDIA_REVIEW_MODELS",
                 "S9K_NVIDIA_ADJUDICATOR_MODEL", "S9K_NVIDIA_TIMEOUT_SECONDS", "S9K_NVIDIA_MAX_RETRIES",
                 "S9K_NVIDIA_MAX_CONCURRENCY", "S9K_NVIDIA_CACHE_ENABLED")
CLAVES_IGNORADAS = ("S9K_EXTERNAL_AI_ALLOW_PRIVATE_CONTENT", "S9K_V3_EXTERNAL_ENABLED", "S9K_EXTERNAL_AI_CACHE_DIR")
SECRETAS = frozenset({"S9K_NVIDIA_API_KEY"})


def leer_fichero_env(ruta: Path | str) -> dict[str, str]:
    """`CLAVE=valor` por línea (admite `export`, comentarios y comillas). No ejecuta nada."""
    out: dict[str, str] = {}
    for linea in Path(ruta).read_text(encoding="utf-8").splitlines():
        t = linea.strip()
        if not t or t.startswith("#") or "=" not in t:
            continue
        if t.startswith("export "):
            t = t[len("export "):].strip()
        clave, _, valor = t.partition("=")
        valor = valor.strip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in "'\"":
            valor = valor[1:-1]
        out[clave.strip()] = valor
    return out


def _entero(v: str | None, defecto: int) -> int:
    try:
        return int(float(v)) if v not in (None, "") else defecto
    except ValueError:
        return defecto


@dataclass
class ImportacionV3:
    configs: list[ProviderConfig] = field(default_factory=list)
    endpoints: dict[str, str] = field(default_factory=dict)
    notas: list[str] = field(default_factory=list)
    claves_reconocidas: list[str] = field(default_factory=list)
    claves_ignoradas: list[str] = field(default_factory=list)
    claves_desconocidas: list[str] = field(default_factory=list)
    credencial_guardada: bool = False

    def __repr__(self) -> str:  # nunca valores
        return (f"ImportacionV3(proveedores={[c.provider_id for c in self.configs]}, "
                f"claves={self.claves_reconocidas})")

    def resumen(self) -> dict:
        """Solo nombres de clave, ids y decisiones: ningún valor del fichero."""
        return {"proveedores": [{"provider_id": c.provider_id, "kind": c.kind.value, "local": c.local,
                                 "enabled": c.enabled, "model": c.model, "secret_ref": c.secret_ref}
                                for c in self.configs],
                "claves_reconocidas": self.claves_reconocidas, "claves_ignoradas": self.claves_ignoradas,
                "claves_desconocidas": self.claves_desconocidas, "credencial_guardada": self.credencial_guardada,
                "notas": self.notas}


def proveedores_desde_v3(entorno: Mapping[str, str], *, almacen: AlmacenCredenciales | None = None) -> ImportacionV3:
    imp = ImportacionV3()
    e = {k: str(v).strip() for k, v in entorno.items()}
    for k in sorted(e):
        if k in CLAVES_OLLAMA or k in CLAVES_NVIDIA:
            imp.claves_reconocidas.append(k)
        elif k in CLAVES_IGNORADAS:
            imp.claves_ignoradas.append(k)
        elif k.startswith("S9K_"):
            imp.claves_desconocidas.append(k)
    url = e.get("S9K_OLLAMA_URL", "")
    if url:
        imp.endpoints[ID_OLLAMA] = validar_url_base(url)
        imp.configs.append(ProviderConfig(
            provider_id=ID_OLLAMA, kind="ollama", local=True, capabilities=["generacion", "verificacion"],
            model=e.get("S9K_OLLAMA_MODEL") or DEFECTO_MODELO_OLLAMA, priority=10,
            params={"timeout_s": _entero(e.get("S9K_OLLAMA_TIMEOUT"), 900),
                    "max_retries": _entero(e.get("S9K_OLLAMA_RETRIES"), 1)}))
    if any(e.get(k) for k in CLAVES_NVIDIA):
        modelos = [m.strip() for m in e.get("S9K_NVIDIA_REVIEW_MODELS", "").split(",") if m.strip()]
        imp.endpoints[ID_NVIDIA] = validar_url_base(e.get("S9K_NVIDIA_BASE_URL") or DEFECTO_ENDPOINT_NVIDIA)
        imp.configs.append(ProviderConfig(
            provider_id=ID_NVIDIA, kind="openai_compatible", local=False, enabled=False,
            capabilities=["generacion", "verificacion"], model=modelos[0] if modelos else DEFECTO_MODELO_NVIDIA,
            priority=200, allows_private_data=False, secret_ref=REF_CLAVE_NVIDIA,
            params={"timeout_s": _entero(e.get("S9K_NVIDIA_TIMEOUT_SECONDS"), 180),
                    "max_retries": _entero(e.get("S9K_NVIDIA_MAX_RETRIES"), 3),
                    "max_concurrency": _entero(e.get("S9K_NVIDIA_MAX_CONCURRENCY"), 2),
                    "modelos_revision": modelos,
                    "modelo_adjudicador": e.get("S9K_NVIDIA_ADJUDICATOR_MODEL") or None}))
        estado_v3 = e.get("S9K_NVIDIA_ENABLED", "").lower() == "true"
        imp.notas.append(f"{ID_NVIDIA}: importado deshabilitado (en la V3 S9K_NVIDIA_ENABLED="
                         f"{'true' if estado_v3 else 'false'}); se habilita desde la web; nunca se usa automáticamente")
        clave = e.get("S9K_NVIDIA_API_KEY", "")
        if clave and almacen is not None:
            almacen.guardar(REF_CLAVE_NVIDIA, clave, imp.endpoints[ID_NVIDIA])
            imp.credencial_guardada = True
        elif clave:
            imp.notas.append(f"{ID_NVIDIA}: hay credencial en el fichero, pero no se dio almacén cifrado: no se importa")
        else:
            imp.notas.append(f"{ID_NVIDIA}: sin credencial en el fichero")
    if imp.claves_ignoradas:
        imp.notas.append("claves de la V3 que no amplían nada aquí (la política la decide el despliegue): "
                         + ", ".join(imp.claves_ignoradas))
    return imp
