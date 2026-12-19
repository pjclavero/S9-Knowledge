#!/usr/bin/env python3
"""CLI de la cola de jobs: create, list, show, counts, retry, cancel, ignore.

Convención de imports del repo: `data-engine/app/` es la raíz de sys.path y
los paquetes son top-level (`jobs`, ...). Este archivo hace bootstrap de path
(igual que audio/transcribe_audio.py y cli/media_jobs.py) y se ejecuta como:

    python data-engine/app/cli/jobs.py create --type echo --workspace leyenda \
        --payload '{"message":"test"}'

(El path `app.cli.jobs` / `data_engine.app.cli.jobs` del diseño original no es
importable porque "data-engine" lleva guion; se documenta el equivalente real.)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# ── Bootstrap de path: añadir data-engine/app como raíz de imports ────────────
_APP_DIR = Path(__file__).resolve().parents[1]
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from jobs import acciones, job_store  # noqa: E402


def _db_path(args) -> str:
    path = job_store.resolve_db_path(getattr(args, "db", None))
    job_store.init_db(path)
    return path


def _truncate(text: str | None, n: int = 40) -> str:
    if not text:
        return "-"
    text = text.replace("\n", " ")
    return text if len(text) <= n else text[: n - 3] + "..."


def _print_table(rows: list[dict]) -> None:
    header = ["id", "type", "workspace", "status", "attempts", "created_at", "error"]
    print(" | ".join(header))
    print("-" * 110)
    for r in rows:
        print(" | ".join([
            str(r.get("job_id", "-"))[:12],
            str(r.get("job_type") or r.get("source_kind") or "-"),
            str(r.get("workspace", "-")),
            str(r.get("status", "-")),
            str(r.get("attempts", 0)),
            str(r.get("created_at", "-")),
            _truncate(r.get("error_message")),
        ]))


def cmd_create(args) -> int:
    db_path = _db_path(args)
    payload = json.loads(args.payload) if args.payload else None
    job_id = job_store.create_job(
        workspace=args.workspace,
        job_type=args.type,
        payload=payload,
        priority=args.priority,
        max_attempts=args.max_attempts,
        db_path=db_path,
    )
    print(f"Job creado: {job_id}")
    return 0


def cmd_list(args) -> int:
    db_path = _db_path(args)
    jobs = job_store.list_jobs(
        status=args.status, workspace=args.workspace, job_type=args.type,
        limit=args.limit, db_path=db_path,
    )
    print(f"Jobs: {len(jobs)}")
    if jobs:
        _print_table(jobs)
    return 0


def cmd_show(args) -> int:
    db_path = _db_path(args)
    job = job_store.get_job(args.id, db_path=db_path)
    if job is None:
        print(f"No se encontró el job '{args.id}'", file=sys.stderr)
        return 1
    print(json.dumps(job, ensure_ascii=False, indent=2))
    return 0


def cmd_counts(args) -> int:
    db_path = _db_path(args)
    counts = job_store.get_counts_by_status(workspace=args.workspace, db_path=db_path)
    if not counts:
        print("Sin jobs registrados.")
        return 0
    for status, n in sorted(counts.items()):
        print(f"{status}: {n}")
    return 0


def _accion(args, accion: str, **extra) -> int:
    """J-1: la MISMA logica que la web (`jobs.acciones`), con sus reglas de estado."""
    db_path = _db_path(args)
    try:
        hecho = acciones.ejecutar(accion, args.id, db_path=db_path, **extra)
    except acciones.AccionRechazada as exc:
        frase = acciones.FRASES_CONSOLA.get(exc.code, exc.code)
        estado = f" (estado actual: {exc.estado})" if exc.estado else ""
        print(f"{exc.code}: {frase}{estado}", file=sys.stderr)
        return 1
    print(f"{hecho['code']}: {acciones.FRASES_CONSOLA.get(hecho['code'], '')}")
    return 0


def cmd_retry(args) -> int:
    return _accion(args, acciones.REINTENTAR, forzar=bool(getattr(args, "forzar", False)))


def cmd_cancel(args) -> int:
    return _accion(args, acciones.CANCELAR)


def cmd_ignore(args) -> int:
    return _accion(args, acciones.IGNORAR)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="CLI de la cola de jobs S9 Knowledge (lectura y gestión básica). "
                    "No escribe en Neo4j."
    )
    parser.add_argument("--db", default=None, help="Ruta a jobs.db.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_create = sub.add_parser("create", help="Crear un job (cola genérica).")
    p_create.add_argument("--type", required=True, help="job_type (ej. echo, noop).")
    p_create.add_argument("--workspace", required=True)
    p_create.add_argument("--payload", default=None, help="JSON del payload.")
    p_create.add_argument("--priority", type=int, default=0)
    p_create.add_argument("--max-attempts", type=int, default=3)

    p_list = sub.add_parser("list", help="Listar jobs.")
    p_list.add_argument("--workspace", default=None)
    p_list.add_argument("--status", default=None)
    p_list.add_argument("--type", default=None)
    p_list.add_argument("--limit", type=int, default=50)

    p_show = sub.add_parser("show", help="Mostrar el detalle de un job.")
    p_show.add_argument("--id", required=True)

    p_counts = sub.add_parser("counts", help="Contar jobs por estado.")
    p_counts.add_argument("--workspace", default=None)

    p_retry = sub.add_parser(
        "retry", help="Reencolar un job fallido, cancelado o ignorado (pending, attempts=0).")
    p_retry.add_argument("--id", required=True)
    p_retry.add_argument("--forzar", action="store_true",
                         help="Reintentar aunque su fallo sea permanente.")

    p_cancel = sub.add_parser("cancel", help="Cancelar un job pendiente o en curso.")
    p_cancel.add_argument("--id", required=True)

    p_ignore = sub.add_parser(
        "ignore", help="Marcar un job como ignorado (visto, no se reintenta).")
    p_ignore.add_argument("--id", required=True)

    p_juego = sub.add_parser(
        "encolar-juego",
        help="Encolar la ingesta de TODOS los documentos nuevos de un juego (se procesan "
             "uno tras otro). Requiere el interprete del visor (catalogo de fuentes).")
    p_juego.add_argument("--workspace", required=True, help="El juego (su carpeta).")
    p_juego.add_argument("--partida", default=None,
                         help="Solo el material de esta partida (exige --sesion).")
    p_juego.add_argument("--sesion", type=int, default=None,
                         help="Sesion de REVELACION del material de la partida.")
    p_juego.add_argument("--simular", action="store_true",
                         help="Decir que se encolaria, sin encolar nada.")

    return parser


def cmd_encolar_juego(args) -> int:
    from jobs import cola_de_juego  # noqa: PLC0415

    if (args.partida is None) != (args.sesion is None):
        print("ERROR: --partida y --sesion van juntas (la sesion de revelacion la declara "
              "una persona).", file=sys.stderr)
        return 2
    db_path = _db_path(args)
    try:
        plan = cola_de_juego.encolar_juego(
            workspace=args.workspace, db_path=db_path, partida=args.partida,
            sesion=args.sesion, simular=bool(args.simular))
    except Exception as exc:  # noqa: BLE001 - se dice la causa, sin traza
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1
    verbo = "se encolarian" if args.simular else "encolados"
    print("%s: %d" % (verbo, len(plan.encolar)))
    for fila in plan.encolar:
        print("  + %s%s" % (fila[0], "" if args.simular else "  (%s)" % fila[2]))
    print("omitidos: %d" % len(plan.omitidas))
    for titulo, motivo in plan.omitidas:
        print("  - %s  [%s]" % (titulo, motivo))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    commands = {
        "create": cmd_create,
        "list": cmd_list,
        "show": cmd_show,
        "counts": cmd_counts,
        "retry": cmd_retry,
        "cancel": cmd_cancel,
        "ignore": cmd_ignore,
        "encolar-juego": cmd_encolar_juego,
    }
    return commands[args.command](args)


if __name__ == "__main__":
    # H-1 (ronda 2): CLI que puede crear/escribir estado del servicio -> root se rechaza
    # (rc 4 + comando canonico) ANTES de tocar nada. Gate: test_h06_h08_cli_root.py.
    from knowledge_v3.service_state import reject_root_cli  # noqa: E402
    reject_root_cli('jobs')
    sys.exit(main())
