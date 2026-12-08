"""The settings of a project that the owner changes on the Settings page.

KEYS is the full list. Each setting is a whole number with a default and a range. The table `settings` holds only
the values that an owner changed; a setting with no row has its default.
"""
from gemba.work.ledger import LedgerInvalid

SCHEMA = """CREATE TABLE IF NOT EXISTS settings(
 project TEXT NOT NULL, key TEXT NOT NULL, value INTEGER NOT NULL, PRIMARY KEY(project, key)
);
"""
# (key, label for people, default, lowest, highest)
KEYS = (
    ("review_rounds", "Reviews that can ask for changes before the owner decides", 3, 1, 10),
    ("merge_tries", "Approved reviews without a merge before the owner gets an alert", 3, 1, 10),
    ("merge_stop", "Approved reviews without a merge before the board stops the work on the item", 5, 1, 20),
    ("no_check_minutes", "Minutes that a pull request can have no check before the board starts its checks again", 10, 0, 1440),
    ("department_short_minutes", "Minutes that work waits for a full department before it asks for one more agent", 60, 1, 1440),
    ("department_idle_hours", "Hours with no waiting work before a department asks to remove one agent", 24, 1, 720),
    ("size_declined_days", "Days with no new size request after the owner declined one", 7, 0, 90),
    ("ci_setup", "Agents add automatic checks (CI) to a repository that has none: on (1) or off (0)", 1, 0, 1),
    ("qa_agent", "Factory QA Agent on (1) or off (0). It repairs the board itself: it can open pull requests to the "
                 "repository of Gemba Board with your GitHub account", 0, 0, 1),
)
DEFAULTS = {key: default for key, _, default, _, _ in KEYS}


def get(db, project, key):
    """The value of one setting of the project: the saved value, or the default."""
    row = db.execute("SELECT value FROM settings WHERE project=? AND key=?", (project, key)).fetchone()
    return row["value"] if row else DEFAULTS[key]


def all_values(db, project):
    """Each setting of the project with its value now, in the order of KEYS."""
    saved = {row["key"]: row["value"] for row in db.execute("SELECT key,value FROM settings WHERE project=?", (project,))}
    return {key: saved.get(key, DEFAULTS[key]) for key in DEFAULTS}


def set_values(ledger, project, actor, command_key, values):
    """Save the given settings of the project as one recorded change. `values` is {key: whole number}."""
    for key, label, _, lowest, highest in KEYS:
        if key in values and (type(values[key]) is not int or not lowest <= values[key] <= highest):
            raise LedgerInvalid(f"{label}: give a whole number from {lowest} to {highest}")
    unknown = set(values) - set(DEFAULTS)
    if unknown or not values:
        raise LedgerInvalid("Give one or more of the settings: " + ", ".join(DEFAULTS))

    def apply(db, now):
        db.execute(SCHEMA)
        db.executemany("INSERT INTO settings(project,key,value) VALUES(?,?,?) ON CONFLICT(project,key) DO UPDATE SET "
                       "value=excluded.value", [(project, key, value) for key, value in values.items()])
        return None, dict(values)

    return ledger._command(project, actor, command_key, "set_settings", dict(values), apply)


def on_in_any_project(db, key):
    """True when one project or more has the value 1 for this setting."""
    return db.execute("SELECT 1 FROM settings WHERE key=? AND value=1", (key,)).fetchone() is not None
