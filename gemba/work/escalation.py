"""Exceptions on a department case (PRD 101). A department keeps its case in its backlog and raises a policy, priority
or customer exception to the owner through Planning: one action for the project's Planning steward, who brings it to
the owner. A Workspace owner may choose to receive exceptions directly instead.

Each route change is a recorded ledger command and the latest one is in force, so its history needs no table of its own.
"""
import json

from gemba.work.ledger import LedgerConflict, LedgerInvalid, _row, _text
from gemba.work.workflow_v2 import _project

COMMAND = "escalation_route"
KINDS = ("policy", "priority", "customer")


def current(db, project):
    """The owner who chose to receive exceptions directly, or None when they go through Planning (the default)."""
    row = db.execute("SELECT payload FROM events WHERE project=? AND command=? ORDER BY id DESC LIMIT 1",
                     (project, COMMAND)).fetchone()
    return json.loads(row[0])["direct_to"] if row else None


def record(ledger, project, actor, key, *, direct):
    """The owner sends exceptions directly to themself, or back through Planning."""
    route = dict(direct_to=actor if direct else None)
    return ledger._command(project, actor, key, COMMAND, route, lambda db, now: (None, route))


def escalate(ledger, project, actor, key, work_id, *, kind, note):
    """Open one exception action on a backlog case. The case keeps its state and owner while the decision is made."""
    if kind not in KINDS:
        raise LedgerInvalid("Choose a policy, priority or customer exception")
    _text(note, "exception", limit=2000)
    payload = dict(id=work_id, kind=kind, note=note)

    def apply(db, now):
        if _row(db, "work", project, work_id)["state"] != "backlog":
            raise LedgerConflict("Only a case in a department backlog raises an exception here")
        if db.execute("SELECT 1 FROM actions WHERE project=? AND work_id=? AND kind='exception' AND state='open'",
                      (project, work_id)).fetchone():
            raise LedgerConflict("This case already has an open exception")
        direct_to = current(db, project)
        if direct_to:
            owner, body = direct_to, f"Decide the {kind} exception: {note}"
        else:
            owner, body = _project(db, project)["steward"], f"Bring this {kind} exception to the owner: {note}"
        action_id = db.execute(
            "INSERT INTO actions(project,work_id,kind,owner,body,resume_when,state,version,created_at,updated_at) "
            "VALUES (?,?,'exception',?,?,'The owner''s decision is recorded as the completion evidence','open',1,?,?)",
            (project, work_id, owner, body, now, now)).lastrowid
        db.execute("INSERT INTO outbox(action_id,project,created_at) VALUES (?,?,?)", (action_id, project, now))
        return work_id, dict(action_id=action_id, owner=owner)

    return ledger._command(project, actor, key, "escalate_exception", payload, apply)
