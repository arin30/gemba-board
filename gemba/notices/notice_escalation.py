"""A project maintainer's notice escalation settings (F-52): whether a backup owner is ever pinged, and how long a sent
ping may go unacknowledged before the backup is pinged. The notice timer (notices.py) applies them.
An older record can also hold reminder_hours, a setting of the removed improvement trials; nothing reads it.

Each change is a recorded ledger command and the latest one is in force, so its history needs no table of its own.
"""
import json

from gemba.work.ledger import LedgerInvalid

COMMAND = "notice_escalation"
# The defaults keep the behaviour from before these settings: a backup is pinged only when the owner's ping fails.
DEFAULT = dict(backup=True, ack_minutes=None)
MAX_ACK_MINUTES = 7 * 24 * 60


def current(db, project):
    """The settings in force for the project: the latest recorded ones, or DEFAULT when none were set."""
    row = db.execute("SELECT payload FROM events WHERE project=? AND command=? ORDER BY id DESC LIMIT 1",
                     (project, COMMAND)).fetchone()
    return json.loads(row[0]) if row else dict(DEFAULT)


def record(ledger, project, actor, key, *, backup, ack_minutes):
    if type(backup) is not bool:
        raise LedgerInvalid("Choose whether a backup owner is pinged.")
    if ack_minutes is not None and (type(ack_minutes) is not int or not 1 <= ack_minutes <= MAX_ACK_MINUTES):
        raise LedgerInvalid(f"Enter the acknowledgement deadline as whole minutes from 1 to {MAX_ACK_MINUTES}, or leave it blank.")
    if ack_minutes is not None and not backup:
        raise LedgerInvalid("An acknowledgement deadline pings the backup owner, so it needs backup escalation on.")
    settings = dict(backup=backup, ack_minutes=ack_minutes)
    return ledger._command(project, actor, key, COMMAND, settings, lambda db, now: (None, settings))
