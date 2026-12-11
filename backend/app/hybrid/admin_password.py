"""A password chosen by its owner for the Structura Admin account.

The Admin workspace is created with a generated password, sealed by Windows
and never shown: on this PC the launcher opens Admin without it, through the
local development session. A page published through the Cloudflare tunnel has
only the password form (core/published_access.py), so the account needs a
password its owner knows. The personal change route asks for the current
password, which nobody has: this module, run from the PC itself by
scripts/set_admin_password.py, sets it instead.
"""
from __future__ import annotations

import json
from pathlib import Path

import bcrypt
from sqlalchemy import update
from sqlmodel import Session, create_engine, select

from ..core.audit import record_audit_event
from ..core.session_security import validate_password
from ..db import trading_models  # noqa: F401 -- tables the models refer to, as db/database.py registers them
from ..db.models import User
from . import admin_workbench, business  # noqa: F401 -- same registrations, without opening the app's engine


def workspace_database(directory: Path) -> Path:
    """The database of an Admin workspace, after checking its manifest."""
    manifest = json.loads((Path(directory) / "installation.json").read_text(encoding="utf-8"))
    if manifest.get("service") != "admin_workbench" or manifest.get("key") != "admin-workbench":
        raise ValueError(f"{directory} n'est pas un workspace Admin.")
    database = Path(directory) / "structura.db"
    if not database.is_file():
        raise ValueError(f"Base du workspace Admin introuvable : {database}")
    return database


def set_admin_password(database: Path, password: str) -> int:
    """Hash `password` onto the Admin account, close its open sessions and
    record the change in the chained audit trail. Returns the account id."""
    validate_password(password)
    engine = create_engine(f"sqlite:///{database}")
    try:
        with Session(engine) as session:
            user = session.exec(select(User).where(User.username == "admin", User.role == "admin")).first()
            if not user or not user.is_active:
                raise ValueError("Compte Admin introuvable ou désactivé dans ce workspace.")
            user.password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
            user.password_change_required = False
            session.add(user)
            session.flush()
            # Same epoch increment as api/auth.revoke_user_sessions: every
            # session opened before the change ends with it.
            session.execute(update(User).where(User.id == user.id).values(auth_version=User.auth_version + 1))
            record_audit_event(session, action="PASSWORD_CHANGE", object_type="SESSION", object_id=user.id,
                               actor_user_id=user.id, result="SUCCESS", data_source="scripts/set_admin_password.py",
                               metadata={"username": user.username, "channel": "LOCAL_SCRIPT"})
            session.commit()
            return user.id
    finally:
        engine.dispose()
