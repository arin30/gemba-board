"""Alerts of the factory itself.

An alert tells the owner about a fault of the factory that no agent can repair in the repository: a tool whose update
failed, or agents that cannot start. An alert is not a work item and not a request on a work item, so it makes no
branch and no pull request. The autopilot opens and closes the alerts. The notice sender
(notices.py) sends one content-free ping for each new alert. The Alerts page shows them.

Each function takes an open connection to the board's database and leaves the commit to its caller.
"""
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS factory_alerts(
  id INTEGER PRIMARY KEY, key TEXT NOT NULL, text TEXT NOT NULL, opened_at TEXT NOT NULL, closed_at TEXT,
  notice TEXT NOT NULL DEFAULT 'pending', tries INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS factory_alerts_open ON factory_alerts(key) WHERE closed_at IS NULL;
"""
# How the ping of an alert stands, in the column `notice`:
#   pending  no ping was tried yet
#   sending  a ping started; if the sender stopped there, nobody knows the result, so no other ping follows
#   sent     ntfy took the ping
#   refused  ntfy refused the ping; the sender tries again, PING_TRIES times in all
#   unknown  ntfy did not answer; the ping may be out, so no other ping follows
#   held     no owner has an ntfy entry, so the alert is only on the board
PING_TRIES = 3


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def open_alert(db, key, text):
    """Open the alert `key`. While it is open, a second call changes nothing, so the owner gets one ping for one fault."""
    db.execute("INSERT OR IGNORE INTO factory_alerts(key,text,opened_at) VALUES (?,?,?)", (key, text, _now()))


def close_alert(db, key):
    """The fault is gone. The alert stays in the list as a record."""
    db.execute("UPDATE factory_alerts SET closed_at=? WHERE key=? AND closed_at IS NULL", (_now(), key))


def newest(db, limit=50):
    """The newest alerts, the open ones first."""
    return [dict(row) for row in db.execute(
        "SELECT * FROM factory_alerts ORDER BY closed_at IS NOT NULL, id DESC LIMIT ?", (limit,))]
