"""Runs on the board machine around every upgrade:
    python3 -I protected-records.py snapshot <old release's state dir> > before.json
    python3 -I protected-records.py compare <new release's state dir> < before.json
A deploy may change the database schema (new tables, new columns), but it must not change the records
that are already in production: the audit log, the commands, the access grants and policies, the items and
My actions. So "compare" fails when any row from the snapshot is missing or has a different value in a column
it had then. New rows and new columns are allowed. Each database is opened read only.
The board changes items and My actions while it runs, and the new release runs a few seconds before "compare".
So a changed item or action passes when a new audit event names its item: the board made that change, not the deploy.
"""
import hashlib, json, sqlite3, sys
from pathlib import Path

PROTECTED = {
    "work.sqlite": ["events", "commands", "work", "actions"],
    "access.sqlite": ["grants", "grant_changes", "policies", "delegations"],
}
AUDITED = {"work": "id", "actions": "work_id"}  # the column that names the item of each row


def rows(state, database, table, columns=None):
    """{rowid: digest of the row} for the given columns (default: the table's columns now), and those columns."""
    db = sqlite3.connect(f"file:{Path(state) / database}?mode=ro", uri=True)
    try:
        columns = columns or [c[1] for c in db.execute(f'PRAGMA table_info("{table}")')]
        names = ", ".join(f'"{c}"' for c in columns)
        found = {str(rowid): hashlib.sha256(repr(values).encode()).hexdigest()
                 for rowid, *values in db.execute(f'SELECT rowid, {names} FROM "{table}"')}
        return found, columns
    finally:
        db.close()


def snapshot(state):
    out = {}
    for database, tables in PROTECTED.items():
        for table in tables:
            found, columns = rows(state, database, table)
            out[f"{database}:{table}"] = {"columns": columns, "rows": found}
    return out


def items_changed_by_the_board(state, before):
    """The items that have an audit event newer than the snapshot."""
    last = max(map(int, before["work.sqlite:events"]["rows"]), default=0)
    with sqlite3.connect(f"file:{Path(state) / 'work.sqlite'}?mode=ro", uri=True) as db:
        return {r[0] for r in db.execute("SELECT work_id FROM events WHERE id > ?", (last,))}


def item_of(state, table, rowid):
    with sqlite3.connect(f"file:{Path(state) / 'work.sqlite'}?mode=ro", uri=True) as db:
        return db.execute(f'SELECT "{AUDITED[table]}" FROM "{table}" WHERE rowid = ?', (int(rowid),)).fetchone()[0]


def compare(state, before):
    problems = []
    for key, old in before.items():
        database, table = key.split(":")
        try:
            now, _ = rows(state, database, table, old["columns"])
        except sqlite3.Error as exc:
            problems.append(f"{key}: {exc}")
            continue
        missing = [r for r in old["rows"] if r not in now]
        changed = [r for r in old["rows"] if r in now and now[r] != old["rows"][r]]
        if table in AUDITED and changed:
            by_the_board = items_changed_by_the_board(state, before)
            changed = [r for r in changed if item_of(state, table, r) not in by_the_board]
        if missing or changed:
            problems.append(f"{key}: {len(missing)} rows removed, {len(changed)} rows changed (rowids {(missing + changed)[:5]})")
    return problems


if __name__ == "__main__":
    verb, state = sys.argv[1], sys.argv[2]
    if verb == "snapshot":
        json.dump(snapshot(state), sys.stdout)
    elif verb == "compare":
        problems = compare(state, json.load(sys.stdin))
        if problems:
            sys.exit("FAILED: the deploy changed production records; tell the owner\n" + "\n".join(problems))
        print("production records are the same")
    else:
        sys.exit("usage: protected-records.py snapshot|compare <state dir>")
