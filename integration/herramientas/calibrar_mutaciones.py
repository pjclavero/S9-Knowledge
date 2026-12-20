"""Calibración de las garantías de la ronda 2 con mutaciones (no forma parte de la suite).

Copia `integration/` y `contracts/` a un directorio temporal, aplica UNA
mutación cada vez sobre la copia (el árbol del repositorio no se toca), ejecuta
solo las pruebas que deben detectarla y exige que se pongan rojas. La línea
base (sin mutación) debe estar verde. Uso:

    python integration/herramientas/calibrar_mutaciones.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
T_PRIV = "tests/test_privacidad_multiproveedor.py"
T_PRES = "tests/test_presupuesto_comprobacion.py"
T_ORIG = "tests/test_origenes.py"
T_OCR = "tests/test_ocr.py"

# La regla «sin caída automática a externos» vive en ProveedorTrazado (P4); el
# filtro equivalente de construir_proveedores solo anota y evita instanciar: su
# mutación no cambia el comportamiento observable y no se calibra (comprobado).
# (id, garantía, fichero, texto original, texto mutado, pruebas que deben fallar)
MUTACIONES = [
    ("P1", "externos no habilitados no reciben datos", "politica.py",
     "        if not self.externos_permitidos:\n            return \"externos_no_habilitados_en_el_despliegue\"\n", "", T_PRIV),
    ("P2", "privado exige autorización expresa", "politica.py",
     "and cfg.provider_id not in self.privado_autorizado", "and False", T_PRIV),
    ("P3", "reservado nunca a externos (contrato)", "politica.py",
     "        if not puede_enviar(privacy, cfg):", "        if not cfg.enabled:", T_PRIV),
    ("P4", "sin caída automática a externos", "trazas.py",
     "[o for o in resto if o.cfg.local]", "list(resto)", T_PRIV),
    ("P5", "el externo aplica la política antes de conectar", "externos.py",
     "        self._comprobar(request.privacy)\n", "", T_PRIV),
    ("P6", "la carga con credencial no sale", "seguridad.py",
     "    if n:\n        raise SecretoEnCarga", "    if False:\n        raise SecretoEnCarga", T_PRIV),
    ("P7", "el lookup recorta contexto más restrictivo", "busqueda.py",
     "        if not self.filtrar_privacidad:\n            return c, False", "        return c, False", T_PRIV),
    ("P8", "credencial cifrada con dato asociado", "credenciales.py",
     "asociado.encode(\"utf-8\"))\n    return _PREFIJO", "b\"\")\n    return _PREFIJO", T_PRIV),
    ("C1", "una fase con llamadas rechazadas por presupuesto nunca queda completa", "comprobacion.py",
     "    if rechazadas_por_presupuesto:\n        defectos = []", "    if False:\n        defectos = []", T_PRES),
    ("C2", "el rechazo por presupuesto es distinguible y reintentable", "errores.py",
     '    codigo = "presupuesto_agotado"\n    retryable = True', '    codigo = "presupuesto_agotado"\n    retryable = False',
     T_PRES),
    ("B1", "al agotarse no se envía la llamada", "trazas.py",
     "            if self.agotado or self.consumido_s >= self.tope_s or estimado > self.restante_s:",
     "            if False:", T_PRES),
    ("B2", "la carga en frío no cuenta como inferencia", "trazas.py",
     "            self.consumido_s += max(0.0, inferencia_s)", "            self.consumido_s += max(0.0, inferencia_s + carga_s)", T_PRES),
    ("B3", "inferencia = prompt_eval + eval (no total)", "generacion.py",
     "inferencia = prefill + salida if (prefill or salida) else max(0.0, total - carga)", "inferencia = total", T_PRES),
    ("B4", "num_ctx 8192 fijo en la comprobación", "comprobacion.py", "NUM_CTX = 8192", "NUM_CTX = 4096", T_PRES),
    ("I1", "el id del documento no depende de la raíz", "origenes.py",
     "id_documento(vault_id, rel)", "id_documento(vault_id, str(b.carpeta / rel))", T_ORIG),
    ("I2", "desconexión no es borrado", "origenes.py",
     "Cambio(vault, d, r, EstadoDocumento.no_disponible", "Cambio(vault, d, r, EstadoDocumento.borrado", T_ORIG),
    # Ronda 3 (OCR)
    ("O1", "página sin texto nativo = escaneada", "paginas_pdf.py",
     "    if m.caracteres_nativos < MIN_CARACTERES_NATIVOS:\n", "    if False:\n", T_OCR),
    ("O2", "imagen apreciable en página con texto = mixta", "paginas_pdf.py",
     "            regiones.append(c)", "            pequenas += 1", T_OCR),
    ("O3", "fondo a página completa bajo texto abundante no es mixta", "paginas_pdf.py",
     "        elif c.area >= COBERTURA_DE_FONDO and m.caracteres_nativos > TEXTO_RESIDUAL_MAX:", "        elif False:", T_OCR),
    ("O4", "la línea OCR conserva su página", "documentos.py",
     "self.tramos.append(TramoPagina(base + a, base + b, pagina, ocr=True,",
     "self.tramos.append(TramoPagina(base + a, base + b, None, ocr=True,", T_OCR),
    ("O5", "caja de la región proyectada sobre la página", "ocr.py",
     "caja = Caja(region.x + x / ancho * region.w, region.y + y / alto * region.h,",
     "caja = Caja(x / ancho * region.w, y / alto * region.h,", T_OCR),
    ("O6", "caja de imagen en coordenadas de pantalla (y hacia abajo)", "paginas_pdf.py",
     "    return u, 1.0 - v\n", "    return u, v\n", T_OCR),
    ("O7", "mixta: el OCR solo añade lo que no está en el texto nativo", "documentos.py",
     "                lineas = filtrado.conservadas\n", "", T_OCR),
    ("O8", "no duplicación geométrica (línea OCR sobre palabras nativas)", "paginas_pdf.py",
     "if (cajas and solapada_con_nativo(linea.caja, cajas)) or", "if False or", T_OCR),
    ("O9", "no duplicación textual (línea entera con erratas)", "paginas_pdf.py",
     "or (nativas and linea_repetida(linea.texto, nativas)):", "or False:", T_OCR),
    ("O10", "un fragmento no mezcla texto nativo y OCR", "fragmentacion.py",
     " and not cruza:", ":", T_OCR),
    ("O11", "el offset_map enlaza cada línea con su región", "fragmentacion.py",
     "region_id=(regiones or {}).get(region) if region else None,", "region_id=None,", T_OCR),
    ("O12", "suelo de confianza por línea", "ocr.py",
     " or conf < confianza_minima:", ":", T_OCR),
    ("O13", "reanudación por página", "ocr.py",
     "        if self.dir is None:\n            return None\n        f = self.dir",
     "        if True:\n            return None\n        f = self.dir", T_OCR),
]


def _pytest(dest: Path, prueba: str) -> int:
    env = {"PYTHONPATH": f"{dest / 'contracts'}:{dest / 'integration'}", "PATH": "/usr/bin:/bin",
           "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", prueba],
                       cwd=dest / "integration", env=env, capture_output=True, text=True, timeout=600)
    return r.returncode


def main() -> int:
    fallos = 0
    with tempfile.TemporaryDirectory(prefix="mut-b-") as tmp:
        base = Path(tmp) / "base"
        for d in ("integration", "contracts"):
            shutil.copytree(RAIZ / d, base / d, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
        for prueba in sorted({m[5] for m in MUTACIONES}):
            rc = _pytest(base, prueba)
            print(f"BASE {prueba}: rc={rc} {'OK' if rc == 0 else 'FALLO (la base debe estar verde)'}")
            fallos += rc != 0
        for mid, garantia, fichero, orig, mut, prueba in MUTACIONES:
            dest = Path(tmp) / mid
            shutil.copytree(base, dest)
            f = dest / "integration" / "s9k_integracion" / fichero
            texto = f.read_text(encoding="utf-8")
            if texto.count(orig) != 1:
                print(f"{mid}: el texto original no aparece exactamente una vez en {fichero}: mutación no aplicable")
                fallos += 1
                continue
            f.write_text(texto.replace(orig, mut), encoding="utf-8")
            rc = _pytest(dest, prueba)
            detectada = rc != 0
            fallos += not detectada
            print(f"{mid} [{garantia}] {fichero}: rc={rc} -> {'DETECTADA' if detectada else 'NO DETECTADA'}")
    print(f"RESULTADO: {'todas detectadas' if fallos == 0 else f'{fallos} problema(s)'}")
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
