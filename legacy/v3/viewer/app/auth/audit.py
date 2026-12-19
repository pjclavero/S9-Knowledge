"""Eventos de auditoría — append-only, no editables desde UI."""
from __future__ import annotations

import sqlite3
from typing import Optional

from app.auth import db as auth_db

# ---------------------------------------------------------------------------
# Tipos de evento
# ---------------------------------------------------------------------------

LOGIN_SUCCESS = "LOGIN_SUCCESS"
LOGIN_FAILURE = "LOGIN_FAILURE"
ACCOUNT_LOCKED = "ACCOUNT_LOCKED"
LOGOUT = "LOGOUT"
SESSION_EXPIRED = "SESSION_EXPIRED"
PASSWORD_CHANGED = "PASSWORD_CHANGED"
USER_CREATED = "USER_CREATED"
USER_UPDATED = "USER_UPDATED"
USER_DISABLED = "USER_DISABLED"
USER_ENABLED = "USER_ENABLED"
ROLE_CHANGED = "ROLE_CHANGED"
SESSIONS_REVOKED = "SESSIONS_REVOKED"
ACCESS_DENIED = "ACCESS_DENIED"
# Fallo del backend de auth (DB/sesión). Cuando la propia DB está caída no puede
# persistirse; en ese caso el middleware lo registra por logging estructurado.
AUTH_BACKEND_ERROR = "AUTH_BACKEND_ERROR"
# M5a — selector de partida y gestión de asignaciones (docs/v3/49 §2.6).
PARTIDA_SELECTED = "PARTIDA_SELECTED"
PARTIDA_ACCESS_GRANTED = "PARTIDA_ACCESS_GRANTED"
PARTIDA_ACCESS_REVOKED = "PARTIDA_ACCESS_REVOKED"
# CORTE 6B-2 — edición del nombre humano de un workspace desde la web. Tipo
# NUEVO, distinto de `PARTIDA_ACCESS_GRANTED/REVOKED`: cambiar quién ve una
# partida y cambiar cómo se llama un contexto son dos hechos distintos (C3).
CONTEXT_LABEL_UPDATED = "CONTEXT_LABEL_UPDATED"

ALL_EVENT_TYPES = [
    LOGIN_SUCCESS, LOGIN_FAILURE, ACCOUNT_LOCKED, LOGOUT, SESSION_EXPIRED,
    PASSWORD_CHANGED, USER_CREATED, USER_UPDATED, USER_DISABLED, USER_ENABLED,
    ROLE_CHANGED, SESSIONS_REVOKED, ACCESS_DENIED, AUTH_BACKEND_ERROR,
    PARTIDA_SELECTED, PARTIDA_ACCESS_GRANTED, PARTIDA_ACCESS_REVOKED,
    CONTEXT_LABEL_UPDATED,
]

# P3 (A12/A47) — el juego y su glosario, administrados desde la web. Cuatro
# hechos distintos con su propio tipo: dar de alta un juego, cambiar su perfil,
# cambiar su catálogo (glosario) y decidir sobre un candidato de la revisión.
GAME_REGISTERED = "GAME_REGISTERED"
GAME_PROFILE_UPDATED = "GAME_PROFILE_UPDATED"
GLOSSARY_UPDATED = "GLOSSARY_UPDATED"
GLOSSARY_CANDIDATE_PROMOTED = "GLOSSARY_CANDIDATE_PROMOTED"
GLOSSARY_CANDIDATE_DISCARDED = "GLOSSARY_CANDIDATE_DISCARDED"

ALL_EVENT_TYPES += [
    GAME_REGISTERED, GAME_PROFILE_UPDATED, GLOSSARY_UPDATED,
    GLOSSARY_CANDIDATE_PROMOTED, GLOSSARY_CANDIDATE_DISCARDED,
]

# R-2 — el rol de una persona en una partida cambió (jugador <-> narrador).
# Nombre del evento de USR §8 (`workspace_permission_changed`), en el formato
# de los demás tipos. Distinto de PARTIDA_ACCESS_GRANTED/REVOKED: dar acceso a
# una partida y cambiar lo que esa persona ve dentro de ella son dos hechos.
# Lleva siempre el rol anterior y el nuevo.
WORKSPACE_PERMISSION_CHANGED = "WORKSPACE_PERMISSION_CHANGED"

ALL_EVENT_TYPES += [WORKSPACE_PERMISSION_CHANGED]

# M-2/M-3 (varios juegos): elegir el juego activo, y conceder o retirar un
# juego a un usuario. Tres hechos distintos de los de partida: quien ve un
# juego y quien ve una mesa dentro de el no son la misma decision.
WORKSPACE_SELECTED = "WORKSPACE_SELECTED"
WORKSPACE_ACCESS_GRANTED = "WORKSPACE_ACCESS_GRANTED"
WORKSPACE_ACCESS_REVOKED = "WORKSPACE_ACCESS_REVOKED"

ALL_EVENT_TYPES += [
    WORKSPACE_SELECTED, WORKSPACE_ACCESS_GRANTED, WORKSPACE_ACCESS_REVOKED,
]

# J-1 / G-1 — acciones de operaciones desde la web o la API: reintentar,
# cancelar o ignorar un trabajo, y deshacer un apply. El resultado dice si se
# hizo (`success`) o se rechazo por el estado (`rejected`, con su codigo); los
# rechazos por rol o CSRF van como `ACCESS_DENIED` (`app.auditoria_operaciones`).
JOB_ACTION = "JOB_ACTION"
APPLY_ROLLBACK = "APPLY_ROLLBACK"

ALL_EVENT_TYPES += [JOB_ACTION, APPLY_ROLLBACK]

# Encargo D — proveedores de IA administrados desde la web. Ningún evento lleva
# la credencial: sólo si cambió («cambiada», «borrada», «sin cambios»).
AI_PROVIDER_SAVED = "AI_PROVIDER_SAVED"
AI_PROVIDER_STATE_CHANGED = "AI_PROVIDER_STATE_CHANGED"
AI_PROVIDER_DELETED = "AI_PROVIDER_DELETED"
AI_FUNCTION_ASSIGNED = "AI_FUNCTION_ASSIGNED"
AI_POLICY_UPDATED = "AI_POLICY_UPDATED"
AI_PROVIDER_TESTED = "AI_PROVIDER_TESTED"

ALL_EVENT_TYPES += [
    AI_PROVIDER_SAVED, AI_PROVIDER_STATE_CHANGED, AI_PROVIDER_DELETED,
    AI_FUNCTION_ASSIGNED, AI_POLICY_UPDATED, AI_PROVIDER_TESTED,
]

# Carril E — corregir desde la web conocimiento ya aplicado: editar, retractar,
# fusionar y cambiar la visibilidad (EXPLICIT_VISIBILITY_OVERRIDE). Cada uno es
# un plan sellado; el evento lleva la accion, el objetivo y el `apply_id` para
# deshacerlo, nunca el contenido.
KNOWLEDGE_CORRECTION = "KNOWLEDGE_CORRECTION"

ALL_EVENT_TYPES += [KNOWLEDGE_CORRECTION]

# «Procesar todo el juego» desde /panel/operations: encola la ingesta de cada
# documento nuevo de un juego. El evento lleva el juego, cuantos trabajos y sus
# ids, y cuantas fuentes se omitieron y por que; nunca rutas.
GAME_INGEST_REQUESTED = "GAME_INGEST_REQUESTED"

ALL_EVENT_TYPES += [GAME_INGEST_REQUESTED]

# ---------------------------------------------------------------------------
# Helpers de registro
# ---------------------------------------------------------------------------

def log(
    conn: sqlite3.Connection,
    event_type: str,
    result: str,
    *,
    user_id: Optional[int] = None,
    username_snapshot: Optional[str] = None,
    route: Optional[str] = None,
    method: Optional[str] = None,
    ip_hash: Optional[str] = None,
    user_agent_hash: Optional[str] = None,
    metadata: Optional[dict] = None,
) -> None:
    """Registra un evento de auditoría. Append-only."""
    auth_db.log_audit_event(
        conn,
        event_type=event_type,
        result=result,
        user_id=user_id,
        username_snapshot=username_snapshot,
        route=route,
        method=method,
        ip_hash=ip_hash,
        user_agent_hash=user_agent_hash,
        metadata=metadata,
    )
