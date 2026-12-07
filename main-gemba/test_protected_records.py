"""The deploy check on the board container: a deploy may change the schema, not the production records
(tools/board-host/protected-records.py, docs/autopilot-factory.md section 5)."""
import importlib.util
import sqlite3
from pathlib import Path

path = Path(__file__).resolve().parent.parent / "tools" / "board-host" / "protected-records.py"
spec = importlib.util.spec_from_file_location("protected_records", path)
protected_records = importlib.util.module_from_spec(spec)
spec.loader.exec_module(protected_records)


def make_state(tmp_path):
    with sqlite3.connect(tmp_path / "work.sqlite") as db:
        db.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, work_id INTEGER, actor TEXT, kind TEXT)")
        db.execute("CREATE TABLE commands(id INTEGER PRIMARY KEY, body TEXT)")
        db.execute("CREATE TABLE work(id INTEGER PRIMARY KEY, state TEXT)")
        db.execute("CREATE TABLE actions(id INTEGER PRIMARY KEY, work_id INTEGER, state TEXT)")
        db.execute("INSERT INTO events(work_id, actor, kind) VALUES (1, 'owner', 'approve'), (2, 'gf-1', 'report')")
        db.execute("INSERT INTO work(id, state) VALUES (1, 'review'), (2, 'build')")
        db.execute("INSERT INTO actions(work_id, state) VALUES (1, 'open')")
    with sqlite3.connect(tmp_path / "access.sqlite") as db:
        for table in ("grants", "grant_changes", "policies", "delegations"):
            db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, value TEXT)")
    return tmp_path


def test_new_columns_and_new_rows_are_allowed(tmp_path):
    state = make_state(tmp_path)
    before = protected_records.snapshot(state)
    with sqlite3.connect(state / "work.sqlite") as db:
        db.execute("ALTER TABLE events ADD COLUMN note TEXT DEFAULT 'x'")
        db.execute("INSERT INTO events(actor, kind) VALUES ('gf-2', 'report')")

    assert protected_records.compare(state, before) == []


def test_a_changed_or_removed_record_fails_the_deploy(tmp_path):
    state = make_state(tmp_path)
    before = protected_records.snapshot(state)
    with sqlite3.connect(state / "work.sqlite") as db:
        db.execute("UPDATE events SET actor = 'owner' WHERE actor = 'gf-1'")
        db.execute("DELETE FROM events WHERE id = 1")

    assert protected_records.compare(state, before) == ["work.sqlite:events: 1 rows removed, 1 rows changed (rowids ['1', '2'])"]


def test_an_item_that_the_board_changed_with_an_audit_event_passes(tmp_path):
    state = make_state(tmp_path)
    before = protected_records.snapshot(state)
    with sqlite3.connect(state / "work.sqlite") as db:
        db.execute("UPDATE work SET state = 'done' WHERE id = 2")
        db.execute("INSERT INTO events(work_id, actor, kind) VALUES (2, 'gf-1', 'done')")

    assert protected_records.compare(state, before) == []


def test_a_closed_my_action_without_an_audit_event_fails_the_deploy(tmp_path):
    state = make_state(tmp_path)
    before = protected_records.snapshot(state)
    with sqlite3.connect(state / "work.sqlite") as db:
        db.execute("UPDATE actions SET state = 'done' WHERE work_id = 1")
        db.execute("INSERT INTO events(work_id, actor, kind) VALUES (2, 'gf-1', 'report')")

    assert protected_records.compare(state, before) == ["work.sqlite:actions: 0 rows removed, 1 rows changed (rowids ['1'])"]
