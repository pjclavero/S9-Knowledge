"""Tests de la retención de la copia automática (`deploy/scripts/backup_s9k.py retencion`).

La retención es la única pieza de la copia automática que BORRA. Se prueba
en aislamiento: un fallo aquí destruye copias de seguridad.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
MODULO = RAIZ / "deploy" / "scripts" / "backup_s9k.py"


def _cargar():
    spec = importlib.util.spec_from_file_location("s9k_backup_retencion", MODULO)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


RET = _cargar()


def _copia(dest: Path, nombre: str, con_manifiesto: bool = True) -> Path:
    d = dest / nombre
    d.mkdir(parents=True)
    if con_manifiesto:
        (d / "SHA256SUMS").write_text("0" * 64 + "  auth.db\n")
    return d


def test_conserva_siempre_la_copia_mas_reciente_aunque_las_cuotas_sean_cero(tmp_path):
    """Una configuración a cero no puede dejar el sistema sin ninguna copia."""
    reciente = _copia(tmp_path, "auto-20260806-030000")
    _copia(tmp_path, "auto-20260805-030000")
    conservar = RET.seleccionar(RET.copias(tmp_path), 0, 0, 0)
    assert reciente in conservar, "RETENCION BORRA LA MAS RECIENTE"


def test_ignora_temporales_y_copias_sin_manifiesto(tmp_path):
    """Sin manifiesto no se puede afirmar qué es: no se toca."""
    (tmp_path / ".tmp-auto-20260806-030000").mkdir()
    _copia(tmp_path, "auto-20260804-030000", con_manifiesto=False)
    valida = _copia(tmp_path, "auto-20260806-030000")
    encontradas = [ruta for _, ruta in RET.copias(tmp_path)]
    assert encontradas == [valida]


def test_cuota_diaria_conserva_una_por_dia(tmp_path):
    for dia in range(1, 11):
        _copia(tmp_path, f"auto-202608{dia:02d}-030000")
    conservar = RET.seleccionar(RET.copias(tmp_path), diarias=7, semanales=0, mensuales=0)
    # 7 días distintos, más la más reciente que ya está entre ellos.
    assert len(conservar) == 7
    nombres = sorted(p.name for p in conservar)
    assert nombres[-1] == "auto-20260810-030000"


def test_dos_copias_del_mismo_dia_solo_ocupan_una_cuota(tmp_path):
    _copia(tmp_path, "auto-20260806-030000")
    _copia(tmp_path, "auto-20260806-150000")
    _copia(tmp_path, "auto-20260805-030000")
    conservar = RET.seleccionar(RET.copias(tmp_path), diarias=2, semanales=0, mensuales=0)
    dias = {p.name.split("-")[1] for p in conservar}
    assert dias == {"20260806", "20260805"}


def test_las_cuotas_se_solapan_sin_duplicar(tmp_path):
    """Una misma copia puede ser la diaria y la semanal: se conserva una vez."""
    _copia(tmp_path, "auto-20260806-030000")
    conservar = RET.seleccionar(RET.copias(tmp_path), diarias=7, semanales=4, mensuales=3)
    assert len(conservar) == 1


def test_conserva_copias_manuales_igual_que_las_automaticas(tmp_path):
    manual = _copia(tmp_path, "manual-20260806-181324")
    assert manual in {ruta for _, ruta in RET.copias(tmp_path)}


def _retencion(raiz: Path, *extra: str) -> int:
    return RET.main(["retencion", "--raiz", str(raiz), *extra])


def test_la_simulacion_no_borra_nada(tmp_path, capsys):
    for dia in range(1, 6):
        _copia(tmp_path, f"auto-202608{dia:02d}-030000")
    assert _retencion(tmp_path, "--diarias", "1", "--semanales", "0", "--mensuales", "0",
                      "--simular") == 0
    salida = capsys.readouterr().out
    assert "BORRARIA" in salida
    assert "BORRADA" not in salida
    assert len(list(tmp_path.iterdir())) == 5, "la simulación no puede borrar"


def test_el_borrado_real_respeta_la_seleccion(tmp_path):
    for dia in range(1, 6):
        _copia(tmp_path, f"auto-202608{dia:02d}-030000")
    assert _retencion(tmp_path, "--diarias", "2", "--semanales", "0", "--mensuales", "0") == 0
    quedan = sorted(p.name for p in tmp_path.iterdir())
    assert quedan == ["auto-20260804-030000", "auto-20260805-030000"]


def test_nombre_no_reconocido_no_se_borra_jamas(tmp_path):
    """Cualquier cosa que no encaje con el patrón se deja en paz."""
    for nombre in ("no-es-un-backup", "pre-deploy-20260801-030000"):
        ajeno = tmp_path / nombre
        ajeno.mkdir()
        (ajeno / "SHA256SUMS").write_text("x\n")
    assert [ruta for _, ruta in RET.copias(tmp_path)] == []


@pytest.mark.parametrize("cuota", ["--diarias", "--semanales", "--mensuales"])
@pytest.mark.parametrize("valor", ["-1", "61", "100000"])
def test_una_cuota_fuera_de_rango_no_borra_nada(tmp_path, capsys, cuota, valor):
    """RETENCION ACOTADA: una cifra absurda es un error de configuración, no una política."""
    for dia in range(1, 6):
        _copia(tmp_path, f"auto-202608{dia:02d}-030000")
    assert _retencion(tmp_path, cuota, valor) == 2, "RETENCION SIN COTA"
    assert "RETENCION RECHAZADA" in capsys.readouterr().out
    assert len(list(tmp_path.iterdir())) == 5, "RETENCION SIN COTA: borró con una cuota inválida"


def test_un_enlace_con_nombre_de_copia_no_se_cuenta_ni_se_sigue(tmp_path):
    """Un enlace `auto-*` a otro sitio no es una copia: ni cuenta ni se borra a través de él."""
    fuera = tmp_path / "fuera"
    fuera.mkdir()
    (fuera / "SHA256SUMS").write_text("x\n")
    raiz = tmp_path / "raiz"
    raiz.mkdir()
    (raiz / "auto-20260101-030000").symlink_to(fuera, target_is_directory=True)
    valida = _copia(raiz, "auto-20260806-030000")
    assert [ruta for _, ruta in RET.copias(raiz)] == [valida]
    assert _retencion(raiz, "--diarias", "0", "--semanales", "0", "--mensuales", "0") == 0
    assert (fuera / "SHA256SUMS").is_file(), "LA RETENCION SIGUIO UN ENLACE"
