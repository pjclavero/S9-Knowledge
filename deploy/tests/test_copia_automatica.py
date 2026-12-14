"""Copia AUTOMÁTICA instalada por el despliegue (`deploy/backup/`, `deploy/scripts/backup.sh`).

Lo que se sujeta, por EFECTO y con el texto real de los guiones:

* la copia que produce `backup.sh` la da por buena el control de salud
  (`check_backups` → HEALTHY): `auth.db`/`jobs.db` consistentes, `SHA256SUMS`
  que cuadra, sin `-wal`, dueño el usuario de servicio, 0700/0600;
* las bases se abren COMO EL USUARIO DE SERVICIO (`runuser`), no como root;
* el dump de Neo4j se comprueba por efecto: sin `neo4j.dump` no se publica nada;
* un fallo a medias no deja nada que parezca una copia;
* el timer cae fuera de la ventana 01:30-03:45 (copia del hipervisor);
* el paso 16a de `deploy.sh` instala y HABILITA el timer, y sin raíz declarada
  no instala nada y lo dice.

Fuera de root, `runuser` se sustituye por un doble que comprueba la forma
`-u <usuario> --` y ejecuta el resto, y la autoridad de identidad por una que
devuelve el usuario del test: lo demás (`install -o`, `chown`, `flock`,
`sha256sum`) es el de verdad.
"""
from __future__ import annotations

import fcntl
import grp
import json
import os
import pwd
import shlex
import re
import sqlite3
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
SCRIPTS = RAIZ / "deploy" / "scripts"
BACKUP_SH = SCRIPTS / "backup.sh"
DEPLOY_SH = SCRIPTS / "deploy.sh"
LIB_SH = SCRIPTS / "lib.sh"
VALIDATE_SH = SCRIPTS / "validate_deploy.sh"
UNIDADES = RAIZ / "deploy" / "backup"
TIMER = UNIDADES / "s9-knowledge-backup.timer"

USUARIO = pwd.getpwuid(os.getuid()).pw_name
GRUPO = grp.getgrgid(os.getgid()).gr_name

INICIO_PASO = "# Paso 16a: COPIA AUTOMÁTICA."
FIN_PASO = "# --- fin del paso 16a ---"


# ---------------------------------------------------------------------------
# Utillaje
# ---------------------------------------------------------------------------

def _ejecutable(ruta: Path, texto: str) -> Path:
    ruta.write_text(texto, encoding="utf-8")
    ruta.chmod(0o755)
    return ruta


def _base_viva(ruta: Path, filas: int) -> sqlite3.Connection:
    """Base en WAL con filas SIN consolidar y la conexión abierta, como la del servicio."""
    ruta.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(ruta))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    con.executemany("INSERT INTO t (v) VALUES (?)", [("x%d" % i,) for i in range(filas)])
    con.commit()
    return con


class Escenario:
    def __init__(self, tmp: Path, *, review: bool = True):
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.raiz = tmp / "copias"
        self.raiz.mkdir(mode=0o750)
        self.datos = tmp / "state"
        self.runuser_log = tmp / "runuser.log"
        self.neo4j_log = tmp / "neo4j.log"
        self.conexiones = [_base_viva(self.datos / "auth" / "auth.db", 3),
                           _base_viva(self.datos / "jobs" / "jobs.db", 5)]
        lineas = ["S9K_BACKUP_ROOT=%s" % self.raiz,
                  "S9K_AUTH_DB_PATH=%s" % (self.datos / "auth" / "auth.db"),
                  "S9K_JOBS_DB=%s" % (self.datos / "jobs" / "jobs.db"),
                  "S9K_SESSION_SECRET=no-se-copia"]
        if review:
            self.conexiones.append(_base_viva(self.datos / "reviews-v3" / "review.sqlite3", 2))
            lineas.append("S9K_V3_REVIEW_DATABASE_PATH=%s" % (self.datos / "reviews-v3" / "review.sqlite3"))
        self.viewer_env = tmp / "viewer.env"
        self.viewer_env.write_text("\n".join(lineas) + "\n", encoding="utf-8")
        _ejecutable(self.bin / "runuser",
                    "#!/usr/bin/env bash\n"
                    "[ \"$1\" = -u ] && [ -n \"$2\" ] && [ \"$3\" = -- ] || { echo \"runuser mal formado: $*\" >&2; exit 97; }\n"
                    "echo \"$2|${*:4}\" >> %s\n"
                    "shift 3\nexec \"$@\"\n" % self.runuser_log)
        self.autoridad = _ejecutable(tmp / "service_state_doble.py",
                                     "import sys\n"
                                     "print({'service_user': %r, 'service_group': %r}[sys.argv[2]])\n"
                                     % (USUARIO, GRUPO))
        self.neo4j_sh = _ejecutable(tmp / "neo4j-backup-doble.sh",
                                    "#!/usr/bin/env bash\nset -eu\n"
                                    "echo \"parada y dump en $NEO4J_BACKUP_DIR\" >> %s\n"
                                    "d=\"$NEO4J_BACKUP_DIR/neo4j-20260101-043000\"\nmkdir -p \"$d\"\nchmod 777 \"$d\"\n"
                                    "case \"${DOBLE_NEO4J:-ok}\" in\n"
                                    "  ok) printf 'DUMP-NEO4J' > \"$d/neo4j.dump\"; chmod 644 \"$d/neo4j.dump\" ;;\n"
                                    "  vacio) : > \"$d/neo4j.dump\" ;;\n"
                                    "  sin_dump) : ;;\n"
                                    "  falla) exit 3 ;;\n"
                                    "esac\nexit 0\n" % self.neo4j_log)

    def cerrar(self):
        for c in self.conexiones:
            c.close()

    def env(self, **extra) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("S9K_", "NEO4J_", "DOBLE_"))}
        env.update({"PATH": "%s:%s" % (self.bin, os.environ.get("PATH", "/usr/bin:/bin")),
                    "S9K_BACKUP_VIEWER_ENV": str(self.viewer_env),
                    "S9K_SERVICE_STATE_PY": str(self.autoridad),
                    "S9K_BACKUP_NEO4J_SH": str(self.neo4j_sh),
                    "S9K_BACKUP_MIN_FREE_MB": "1"})
        env.update(extra)
        return env

    def correr(self, **extra) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(BACKUP_SH)], capture_output=True, text=True,
                              env=self.env(**extra), timeout=120)

    def publicadas(self) -> list:
        return sorted(p for p in self.raiz.iterdir() if p.is_dir() and p.name.startswith("auto-"))

    def restos(self) -> list:
        return sorted(p.name for p in self.raiz.iterdir() if p.name.startswith(".tmp-"))


@pytest.fixture
def esc(tmp_path):
    e = Escenario(tmp_path)
    yield e
    e.cerrar()


def _salud(raiz: Path) -> dict:
    """`check_backups` REAL, en su propio proceso (paquete `app` del visor)."""
    codigo = ("import json, sys\n"
              "from app.health import checks\n"
              "r = checks.check_backups(backup_root=sys.argv[1])\n"
              "print(json.dumps({'status': r.status.value, 'message': r.message,"
              " 'details': r.details}, default=str))\n")
    r = subprocess.run([sys.executable, "-c", codigo, str(raiz)], cwd=RAIZ / "viewer",
                       capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def _salida(r) -> str:
    return "rc=%s\n--- stdout\n%s\n--- stderr\n%s" % (r.returncode, r.stdout, r.stderr)


# ---------------------------------------------------------------------------
# 1. La copia que produce es la que el control de salud da por buena
# ---------------------------------------------------------------------------

def test_la_copia_publicada_la_da_por_buena_el_control_de_salud(esc):
    r = esc.correr()
    assert r.returncode == 0, _salida(r)
    [copia] = esc.publicadas()
    assert re.fullmatch(r"auto-\d{8}-\d{6}", copia.name)
    salud = _salud(esc.raiz)
    assert salud["status"] == "HEALTHY", "COPIA NO VALIDA PARA EL CONTROL DE SALUD: %r" % salud
    assert salud["details"]["latest"] == copia.name
    assert sorted(salud["details"]["dbs"]) == ["auth.db", "jobs.db", "review.db"]


def test_las_bases_copiadas_tienen_lo_que_habia_sin_consolidar(esc):
    """La API `backup` incluye lo que solo estaba en el `-wal`; un `cp` del fichero no."""
    assert esc.correr().returncode == 0
    [copia] = esc.publicadas()
    for nombre, filas in (("auth.db", 3), ("jobs.db", 5), ("review.db", 2)):
        con = sqlite3.connect("file:%s?mode=ro" % (copia / nombre), uri=True)
        try:
            assert con.execute("SELECT count(*) FROM t").fetchone()[0] == filas, nombre
            assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete", nombre
        finally:
            con.close()
    assert not list(copia.glob("*-wal")) and not list(copia.glob("*-shm"))


def test_dueno_el_usuario_de_servicio_directorios_0700_y_ficheros_0600(esc):
    assert esc.correr().returncode == 0
    [copia] = esc.publicadas()
    for p in [copia, *copia.rglob("*")]:
        st = p.lstat()
        assert not stat.S_ISLNK(st.st_mode), p
        assert st.st_uid == os.getuid(), p
        esperado = 0o700 if p.is_dir() else 0o600
        assert stat.S_IMODE(st.st_mode) == esperado, (
            "PERMISOS DE LA COPIA: %s es %o, se esperaba %o" % (p, stat.S_IMODE(st.st_mode), esperado))


def test_sha256sums_cubre_cada_fichero_y_cuadra(esc):
    assert esc.correr().returncode == 0
    [copia] = esc.publicadas()
    listados = sorted(l.split(None, 1)[1] for l in (copia / "SHA256SUMS").read_text().splitlines())
    reales = sorted(p.relative_to(copia).as_posix() for p in copia.rglob("*")
                    if p.is_file() and p.name != "SHA256SUMS")
    assert listados == reales
    assert "neo4j/neo4j.dump" in listados and "meta/despliegue.txt" in listados
    r = subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=copia,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_las_bases_las_abre_el_usuario_de_servicio(esc):
    """TD-H06-01: cada base viva se copia por `runuser -u <usuario> --`, ninguna como root."""
    assert esc.correr().returncode == 0
    llamadas = esc.runuser_log.read_text().splitlines() if esc.runuser_log.exists() else []
    origenes = sorted(re.search(r"--origen (\S+)", l).group(1) for l in llamadas)
    assert origenes == sorted(str(esc.datos / p) for p in
                              ("auth/auth.db", "jobs/jobs.db", "reviews-v3/review.sqlite3")), (
        "BASES COPIADAS SIN RUNUSER: %r" % llamadas)
    assert all(l.split("|", 1)[0] == USUARIO for l in llamadas), llamadas


def test_los_metadatos_declaran_lo_incluido_y_ningun_secreto(esc):
    assert esc.correr().returncode == 0
    [copia] = esc.publicadas()
    meta = (copia / "meta" / "despliegue.txt").read_text()
    assert "neo4j=INCLUIDA" in meta
    assert "boveda_externa=NO_INCLUIDA" in meta
    assert "sqlite_review=INCLUIDA" in meta
    for p in copia.rglob("*"):
        if p.is_file():
            assert b"no-se-copia" not in p.read_bytes(), "SECRETO EN LA COPIA: %s" % p


# ---------------------------------------------------------------------------
# 2. Neo4j: por efecto, y sin dump no se publica nada
# ---------------------------------------------------------------------------

def test_el_dump_de_neo4j_va_dentro_de_la_copia(esc):
    assert esc.correr().returncode == 0
    [copia] = esc.publicadas()
    assert (copia / "neo4j" / "neo4j.dump").read_bytes() == b"DUMP-NEO4J"
    assert not (copia / ".neo4j-trabajo").exists()
    assert esc.neo4j_log.read_text().count("parada y dump") == 1


@pytest.mark.parametrize("modo", ["vacio", "sin_dump", "falla"])
def test_sin_dump_de_neo4j_no_se_publica_nada(esc, modo):
    """neo4j-backup.sh sale 0 aunque no haya dump: se mira el EFECTO."""
    r = esc.correr(DOBLE_NEO4J=modo)
    assert r.returncode != 0, "COPIA SIN NEO4J PUBLICADA COMO COMPLETA:\n" + _salida(r)
    assert esc.publicadas() == [], "COPIA SIN NEO4J PUBLICADA COMO COMPLETA"
    assert esc.restos() == [], "TEMPORAL ABANDONADO: %r" % esc.restos()


def test_sin_neo4j_por_decision_se_declara_en_los_metadatos(esc):
    r = esc.correr(S9K_BACKUP_NEO4J="no")
    assert r.returncode == 0, _salida(r)
    [copia] = esc.publicadas()
    assert not (copia / "neo4j").exists()
    assert "neo4j=NO_INCLUIDA" in (copia / "meta" / "despliegue.txt").read_text()
    assert not esc.neo4j_log.exists(), "se paró Neo4j con S9K_BACKUP_NEO4J=no"
    assert _salud(esc.raiz)["status"] == "HEALTHY"


def test_un_valor_de_neo4j_desconocido_no_copia(esc):
    r = esc.correr(S9K_BACKUP_NEO4J="quizas")
    assert r.returncode != 0 and esc.publicadas() == []


# ---------------------------------------------------------------------------
# 3. Fallos limpios
# ---------------------------------------------------------------------------

def test_sin_raiz_declarada_falla_y_lo_dice(esc):
    esc.viewer_env.write_text("\n".join(l for l in esc.viewer_env.read_text().splitlines()
                                        if not l.startswith("S9K_BACKUP_")) + "\n")
    r = esc.correr()
    assert r.returncode != 0
    assert "S9K_BACKUP_ROOT" in r.stdout + r.stderr


def test_una_base_corrupta_no_publica_nada(esc):
    esc.conexiones[1].close()
    jobs = esc.datos / "jobs" / "jobs.db"
    for sufijo in ("-wal", "-shm"):
        Path(str(jobs) + sufijo).unlink(missing_ok=True)
    jobs.write_bytes(b"esto no es sqlite" * 64)
    esc.conexiones[1] = sqlite3.connect(":memory:")
    r = esc.correr()
    assert r.returncode != 0, _salida(r)
    assert esc.publicadas() == [] and esc.restos() == []


def test_espacio_insuficiente_falla_antes_de_copiar(esc):
    r = esc.correr(S9K_BACKUP_MIN_FREE_MB=str(10 ** 12))
    assert r.returncode != 0
    assert "espacio insuficiente" in r.stdout + r.stderr
    assert esc.publicadas() == [] and esc.restos() == []
    assert not esc.runuser_log.exists()


def test_con_otra_copia_en_curso_no_hace_nada(esc):
    """El cerrojo lo tiene ESTE proceso (flock de verdad sobre el mismo fichero)."""
    cerrojo = esc.raiz / ".backup.lock"
    with open(cerrojo, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            r = esc.correr()
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
    assert r.returncode == 0, _salida(r)
    assert "otra copia en curso" in r.stdout
    assert esc.publicadas() == [] and not esc.runuser_log.exists()


def test_los_temporales_de_una_corrida_interrumpida_se_descartan(esc):
    viejo = esc.raiz / ".tmp-auto-20260101-043000"
    viejo.mkdir()
    (viejo / "auth.db").write_bytes(b"a medias")
    assert esc.correr().returncode == 0
    assert esc.restos() == []
    assert len(esc.publicadas()) == 1


# ---------------------------------------------------------------------------
# 4. Retención: después de publicar, acotada, nunca la nueva
# ---------------------------------------------------------------------------

def _copia_antigua(raiz: Path, cuando: datetime) -> Path:
    d = raiz / cuando.strftime("auto-%Y%m%d-%H%M%S")
    d.mkdir(mode=0o700)
    (d / "SHA256SUMS").write_text("0" * 64 + "  auth.db\n")
    return d


def test_la_retencion_poda_las_viejas_y_conserva_la_nueva(esc):
    hoy = datetime.now(timezone.utc).replace(tzinfo=None)
    viejas = [_copia_antigua(esc.raiz, hoy - timedelta(days=d)) for d in range(1, 6)]
    ajena = esc.raiz / "pre-deploy-20250101-000000"
    ajena.mkdir()
    r = esc.correr(S9K_BACKUP_DIARIAS="2", S9K_BACKUP_SEMANALES="0", S9K_BACKUP_MENSUALES="0")
    assert r.returncode == 0, _salida(r)
    quedan = esc.publicadas()
    assert len(quedan) == 2, quedan
    assert viejas[0] in quedan
    assert ajena.is_dir(), "LA RETENCION BORRO UNA COPIA AJENA"
    assert _salud(esc.raiz)["status"] == "HEALTHY"


def test_una_cuota_absurda_falla_sin_borrar_y_con_la_copia_publicada(esc):
    hoy = datetime.now(timezone.utc).replace(tzinfo=None)
    viejas = [_copia_antigua(esc.raiz, hoy - timedelta(days=d)) for d in range(1, 4)]
    r = esc.correr(S9K_BACKUP_DIARIAS="5000")
    assert r.returncode != 0, "RETENCION SIN COTA:\n" + _salida(r)
    assert all(v.is_dir() for v in viejas), "RETENCION SIN COTA"
    assert len(esc.publicadas()) == 4


# ---------------------------------------------------------------------------
# 5. El timer: fuera de la ventana 01:30-03:45, a diario, persistente
# ---------------------------------------------------------------------------

def _clave(texto: str, clave: str) -> list:
    return [l.split("=", 1)[1].strip() for l in texto.splitlines() if l.startswith(clave + "=")]


def _minutos(hhmm: str) -> int:
    h, m = hhmm.split(":")[:2]
    return int(h) * 60 + int(m)


def test_el_timer_cae_fuera_de_la_ventana_del_hipervisor():
    texto = TIMER.read_text(encoding="utf-8")
    [cuando] = _clave(texto, "OnCalendar")
    m = re.fullmatch(r"\*-\*-\* (\d{2}:\d{2}):00 Europe/Madrid", cuando)
    assert m, "TIMER EN LA VENTANA: OnCalendar inesperado %r (diario, con zona Europe/Madrid)" % cuando
    [retraso] = _clave(texto, "RandomizedDelaySec")
    mr = re.fullmatch(r"(\d+)m", retraso)
    assert mr, retraso
    inicio = _minutos(m.group(1))
    fin = inicio + int(mr.group(1))
    ventana = (_minutos("01:30"), _minutos("03:45"))
    assert fin < ventana[0] or inicio > ventana[1], (
        "TIMER EN LA VENTANA: %s (+%s) solapa 01:30-03:45" % (m.group(1), retraso))
    assert _clave(texto, "Persistent") == ["true"]
    assert _clave(texto, "Unit") == ["s9-knowledge-backup.service"]


def test_la_unidad_ejecuta_el_guion_de_la_release_activa():
    texto = (UNIDADES / "s9-knowledge-backup.service").read_text(encoding="utf-8")
    assert _clave(texto, "ExecStart") == ["/opt/s9-knowledge/current/deploy/scripts/backup.sh"]
    assert _clave(texto, "Type") == ["oneshot"]
    assert "[Install]" not in texto, "la unidad la arranca el timer, no el arranque de la máquina"


# ---------------------------------------------------------------------------
# 6. Paso 16a de deploy.sh: instala y HABILITA el timer, comprobado por efecto
# ---------------------------------------------------------------------------

def _tramo() -> str:
    texto = DEPLOY_SH.read_text(encoding="utf-8")
    for marca in (INICIO_PASO, FIN_PASO):
        assert texto.count(marca) == 1, "DETECTOR ROTO: %r aparece %d veces" % (marca, texto.count(marca))
    a = texto.index(INICIO_PASO)
    return texto[a:texto.index(FIN_PASO, a) + len(FIN_PASO)]


def _paso_16a(tmp: Path, raiz: str, *, habilitado: bool = True):
    systemd = tmp / "systemd"
    systemd.mkdir()
    fbin = tmp / "fbin"
    fbin.mkdir()
    registro = tmp / "systemctl.log"
    _ejecutable(fbin / "systemctl",
                "#!/usr/bin/env bash\necho \"$*\" >> %s\n"
                "case \"$1\" in is-enabled) exit %d ;; esac\nexit 0\n" % (registro, 0 if habilitado else 1))
    release = tmp / "release"
    (release / "deploy").mkdir(parents=True)
    (release / "deploy" / "backup").symlink_to(UNIDADES, target_is_directory=True)
    guion = ("set -Eeuo pipefail\nsource %s\nsource %s\nRELEASE_DIR=%s\n_backup_dir=%s\n%s\n"
             "echo TRAMO_SUPERADO\n" % (LIB_SH, VALIDATE_SH, shlex.quote(str(release)), shlex.quote(raiz), _tramo()))
    env = {k: v for k, v in os.environ.items() if not k.startswith("S9K_")}
    env.update({"PATH": "%s:%s" % (fbin, os.environ.get("PATH", "/usr/bin:/bin")),
                "BACKUP_SYSTEMD_DIR": str(systemd)})
    r = subprocess.run(["bash", "-c", guion], capture_output=True, text=True, env=env, timeout=120)
    llamadas = registro.read_text().splitlines() if registro.exists() else []
    return r, systemd, llamadas


def test_el_despliegue_instala_y_habilita_el_timer(tmp_path):
    r, systemd, llamadas = _paso_16a(tmp_path, str(tmp_path / "copias"))
    assert r.returncode == 0 and "TRAMO_SUPERADO" in r.stdout, _salida(r)
    for u in ("s9-knowledge-backup.service", "s9-knowledge-backup.timer"):
        assert (systemd / u).read_bytes() == (UNIDADES / u).read_bytes(), u
    assert "daemon-reload" in llamadas
    assert "enable --now s9-knowledge-backup.timer" in llamadas, (
        "TIMER NO HABILITADO: %r" % llamadas)
    assert "is-enabled --quiet s9-knowledge-backup.timer" in llamadas


def test_sin_raiz_declarada_el_despliegue_no_instala_y_avisa(tmp_path):
    r, systemd, llamadas = _paso_16a(tmp_path, "")
    assert r.returncode == 0 and "TRAMO_SUPERADO" in r.stdout, _salida(r)
    assert list(systemd.iterdir()) == []
    assert llamadas == []
    assert "copia automática NO instalada" in r.stdout + r.stderr


def test_un_timer_que_no_queda_habilitado_hace_fallar_el_despliegue(tmp_path):
    r, _systemd, _ = _paso_16a(tmp_path, str(tmp_path / "copias"), habilitado=False)
    assert r.returncode != 0 and "TRAMO_SUPERADO" not in r.stdout, (
        "TIMER NO HABILITADO DADO POR BUENO:\n" + _salida(r))
    assert "no quedó habilitado" in r.stdout + r.stderr


def test_el_dry_run_anuncia_la_copia_automatica():
    texto = DEPLOY_SH.read_text(encoding="utf-8")
    plan = texto[:texto.index("=== DRY-RUN completado")]
    assert "16a. Copia automática" in plan
