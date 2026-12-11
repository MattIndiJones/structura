"""The Admin password set from this PC for published access: hashed, closes the
open sessions, chained in the audit trail; nothing changes on a refusal."""
import json

import bcrypt
import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.db.audit_integrity import verify_chain
from backend.app.db.models import AuditEvent, Entity, User
from backend.app.hybrid.admin_password import set_admin_password, workspace_database

GENERATED = "secret-genere-scelle-par-windows-0123456789"


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "installation.json").write_text(json.dumps({"service": "admin_workbench", "key": "admin-workbench"}),
                                                encoding="utf-8")
    engine = create_engine(f"sqlite:///{tmp_path / 'structura.db'}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        entity = Entity(name="Structura — développement Admin")
        session.add(entity)
        session.flush()
        session.add(User(username="admin", email="admin@structura.local", role="admin", entity_id=entity.id,
                         password_hash=bcrypt.hashpw(GENERATED.encode(), bcrypt.gensalt()).decode()))
        session.commit()
    engine.dispose()
    return tmp_path


def admin(directory):
    engine = create_engine(f"sqlite:///{directory / 'structura.db'}")
    try:
        with Session(engine) as session:
            user = session.exec(select(User).where(User.username == "admin")).one()
            events = session.exec(select(AuditEvent).where(AuditEvent.action == "PASSWORD_CHANGE")).all()
            return user, events, verify_chain(session.connection())
    finally:
        engine.dispose()


def test_password_is_hashed_sessions_closed_and_change_audited(workspace):
    user_id = set_admin_password(workspace_database(workspace), "présentation décembre 2026")
    user, events, chain = admin(workspace)
    assert user.id == user_id and user.auth_version == 1 and not user.password_change_required
    assert bcrypt.checkpw("présentation décembre 2026".encode(), user.password_hash.encode())
    assert not bcrypt.checkpw(GENERATED.encode(), user.password_hash.encode())
    assert "présentation" not in user.password_hash
    assert len(events) == 1 and events[0].actor_user_id == user_id and events[0].result == "SUCCESS"
    assert json.loads(events[0].metadata_json) == {"channel": "LOCAL_SCRIPT", "username": "admin"}
    assert chain["ok"] and chain["checked"] == 1


def test_short_password_changes_nothing(workspace):
    with pytest.raises(ValueError, match="12 caractères"):
        set_admin_password(workspace_database(workspace), "court")
    user, events, _ = admin(workspace)
    assert bcrypt.checkpw(GENERATED.encode(), user.password_hash.encode()) and user.auth_version == 0 and not events


def test_only_an_admin_workspace_is_accepted(tmp_path):
    (tmp_path / "installation.json").write_text(json.dumps({"service": "application", "key": "bnp-paribas"}),
                                                encoding="utf-8")
    with pytest.raises(ValueError, match="n'est pas un workspace Admin"):
        workspace_database(tmp_path)
    (tmp_path / "installation.json").write_text(json.dumps({"service": "admin_workbench", "key": "admin-workbench"}),
                                                encoding="utf-8")
    with pytest.raises(ValueError, match="introuvable"):
        workspace_database(tmp_path)
