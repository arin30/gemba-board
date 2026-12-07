"""The usage limit: the share of a tool account's usage window that the factory may use, and the share at which
Usage shows a warning. One limit holds for the whole factory, because the work of each project spends the same
accounts.

The table keeps its first name, so that a board that has a saved limit keeps it.
"""
from gemba.work.ledger import LedgerInvalid, identity

# The factory uses at most 90% of a provider account's usage window.
USAGE_CEILING_DEFAULT = 90
# Below the ceiling, a reading at the warning shows a warning on Usage; it holds nothing.
USAGE_WARNING_DEFAULT = 80

_SCHEMA = """CREATE TABLE IF NOT EXISTS dispatch_usage_ceiling(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1),percent INTEGER NOT NULL,warning INTEGER
)"""


def _saved(db):
    """The saved limit, or None before the first change. The first change creates the table."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dispatch_usage_ceiling'").fetchone():
        return None
    return db.execute("SELECT percent,warning FROM dispatch_usage_ceiling").fetchone()


def usage_ceiling(db):
    """The share of a provider account's usage window the factory may use, in percent."""
    row = _saved(db)
    return row["percent"] if row else USAGE_CEILING_DEFAULT


def usage_warning(db):
    """The share of a provider account's usage window at which Usage shows a warning, in percent."""
    row = _saved(db)
    return row["warning"] if row and row["warning"] is not None else USAGE_WARNING_DEFAULT


def _percent(value, minimum):
    if type(value) is not int or value < minimum:
        raise LedgerInvalid("Expected an integer in range")
    return value


def set_usage_ceiling(ledger, project, actor, key, percent, warning=None):
    """Save the ceiling. The warning, also in percent, sits below it; left out, the current warning stays."""
    identity(project)
    if not 1 <= _percent(percent, 0) <= 100:
        raise LedgerInvalid("The usage ceiling is 1 to 100 percent")

    def apply(db, now):
        kept = usage_warning(db) if warning is None else _percent(warning, 1)
        if kept >= percent:
            raise LedgerInvalid(f"The warning, {kept}%, must be below the ceiling")
        db.execute(_SCHEMA)
        db.execute(
            "INSERT INTO dispatch_usage_ceiling(singleton,percent,warning) VALUES(1,?,?) "
            "ON CONFLICT(singleton) DO UPDATE SET percent=excluded.percent,warning=excluded.warning",
            (percent, kept),
        )
        return None, dict(percent=percent, warning=kept)

    payload = dict(percent=percent) if warning is None else dict(percent=percent, warning=warning)
    return ledger._command(project, actor, key, "set_usage_ceiling", payload, apply)
