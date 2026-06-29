"""JSON-lines RPC for the SQLDB engine (used by the Rust web UI)."""
from __future__ import annotations

import json
import secrets
import sys
import traceback
from pathlib import Path
from typing import Dict, Optional

from sqldb.engine import Database


# session_id -> (username, role value) applied on each request via bind
_sessions: Dict[str, tuple] = {}


def _json_default(o):
    if o is None:
        return None
    if isinstance(o, (str, int, float, bool)):
        return o
    return str(o)


def row_to_json(row):
    return [_json_default(v) for v in row]


def _apply_session(db: Database, session_id: Optional[str]):
    db.logout()
    if not session_id:
        return
    info = _sessions.get(session_id)
    if not info:
        return
    username, role = info
    # Restore session without re-checking password (session already authenticated)
    from sqldb.auth import Role
    rec = db.users.get(username)
    if rec is None:
        _sessions.pop(session_id, None)
        return
    db._auth_user = rec.username
    db._auth_role = rec.role


def handle(db: Database, req: dict) -> dict:
    cmd = req.get("cmd")
    session_id = req.get("session")
    _apply_session(db, session_id)

    if cmd == "ping":
        return {"ok": True, "pong": True}
    if cmd == "login":
        username = req.get("username") or ""
        password = req.get("password") or ""
        try:
            role = db.login(username, password)
            sid = secrets.token_urlsafe(24)
            _sessions[sid] = (db.current_user, role.value)
            return {
                "ok": True,
                "session": sid,
                "username": db.current_user,
                "role": role.value,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}
    if cmd == "logout":
        if session_id:
            _sessions.pop(session_id, None)
        db.logout()
        return {"ok": True}
    if cmd == "whoami":
        return {
            "ok": True,
            "authenticated": db.current_user is not None,
            "username": db.current_user,
            "role": db.current_role.value if db.current_role else None,
        }
    if cmd == "execute":
        sql = req.get("sql") or ""
        try:
            result = db.execute(sql)
            return {
                "ok": True,
                "columns": result.columns,
                "rows": [row_to_json(r) for r in result.rows],
                "rowcount": result.rowcount,
                "message": result.message,
                "plan": result.plan,
                "username": db.current_user,
                "role": db.current_role.value if db.current_role else None,
            }
        except Exception as e:
            return {"ok": False, "error": str(e), "trace": traceback.format_exc()}
    if cmd == "tables":
        if db.current_user is None and db.require_auth:
            return {"ok": False, "error": "not authenticated"}
        tables = []
        for name, t in sorted(db.catalog.tables.items()):
            tables.append(
                {
                    "name": name,
                    "columns": [
                        {
                            "name": c.name,
                            "type": c.sql_type.name,
                            "nullable": c.nullable,
                            "primary_key": c.primary_key,
                        }
                        for c in t.schema.columns
                    ],
                    "indexes": list(t.indexes.keys()),
                    "foreign_keys": [
                        {
                            "columns": fk.columns,
                            "ref_table": fk.ref_table,
                            "ref_columns": fk.ref_columns,
                            "on_delete": fk.on_delete,
                            "on_update": fk.on_update,
                        }
                        for fk in t.foreign_keys
                    ],
                }
            )
        if db.current_role and db.current_role.value == "admin":
            tables.insert(
                0,
                {
                    "name": "users",
                    "columns": [
                        {"name": "username", "type": "TEXT", "nullable": False, "primary_key": True},
                        {"name": "password_hash", "type": "TEXT", "nullable": False, "primary_key": False},
                        {"name": "role", "type": "TEXT", "nullable": False, "primary_key": False},
                    ],
                    "indexes": [],
                    "foreign_keys": [],
                },
            )
        return {
            "ok": True,
            "tables": tables,
            "username": db.current_user,
            "role": db.current_role.value if db.current_role else None,
        }
    if cmd == "close":
        db.close()
        return {"ok": True}
    return {"ok": False, "error": f"unknown cmd: {cmd}"}


def main(argv=None):
    argv = argv or sys.argv[1:]
    data_dir = argv[0] if argv else "./sqldb_data"
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    db = Database(data_dir)
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as e:
                sys.stdout.write(json.dumps({"ok": False, "error": f"bad json: {e}"}) + "\n")
                sys.stdout.flush()
                continue
            resp = handle(db, req)
            sys.stdout.write(json.dumps(resp, default=_json_default) + "\n")
            sys.stdout.flush()
            if req.get("cmd") == "close":
                break
    finally:
        try:
            db.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
