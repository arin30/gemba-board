"""The access policy is stored data: validated on every load, previewed before a change, and shadowed before it is enforced.
An unchanged built-in table follows the release; a policy an owner applied changes only by another Apply."""
import json
import sqlite3
import sys
import time
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from gemba.accounts.access import (POLICY_VERSION, RELEASED_POLICY_VERSIONS, ROLE_ACTIONS, Access, PolicyError, checked_policy,
                    password_hash, policy_version, store_builtin_policy)
from gemba.accounts import manage
from gemba.pages.web import create_app


def test_a_damaged_stored_policy_refuses_every_check_and_names_the_fault(tmp_path):
    access = Access(tmp_path/"access.sqlite")
    access.enroll("riley", password_hash("long test password"), "Demo", "owner")
    assert access.allows("riley", "Demo", "operate")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db, db:
        db.execute("UPDATE policies SET roles=json_set(roles,'$.viewer',json('[\"read\",\"write\"]')) WHERE state='active'")
    with pytest.raises(PolicyError, match="does not match its stored content"):
        access.allows("riley", "Demo", "operate")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db, db:
        db.execute("UPDATE policies SET roles='not a role table' WHERE state='active'")
    with pytest.raises(PolicyError, match="is invalid"):
        access.allows("riley", "Demo", "read")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db, db:
        db.execute("DELETE FROM policies")
    with pytest.raises(PolicyError, match="no active policy is stored"):
        access.readable_projects("riley")


def test_the_board_answers_a_policy_fault_with_503_and_the_reason(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="Demo", origin=origin)
    app.state.access.enroll("riley", password_hash("long test password"), "Demo", "owner")
    client = TestClient(app, base_url=origin)
    assert client.post("/login", data={"name": "riley", "password": "long test password"}, headers={"origin": origin}).url.path == "/"
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db, db:
        db.execute("DELETE FROM policies")
    response = client.get("/")
    assert response.status_code == 503
    assert response.text == "Access policy unavailable: no active policy is stored"
    assert response.headers["cache-control"] == "no-store"


def test_preview_shows_the_change_against_the_active_policy_and_the_grants_it_affects(tmp_path):
    access = Access(tmp_path/"access.sqlite")
    stored = password_hash("long test password")
    access.enroll("riley", stored, "Demo", "owner")
    access.enroll("mia", stored, "Demo", "maintainer", int(time.time())+600)
    proposed = {role: sorted(actions) for role, actions in ROLE_ACTIONS.items()}
    proposed["maintainer"] = ["history", "own_action", "read", "triage", "write"]
    proposed["member"] = ["own_action", "read", "triage"]

    preview = access.preview_policy(proposed)

    assert preview["current"] == access.active_policy_version()
    assert preview["proposed"] == policy_version(proposed)
    assert preview["changes"] == {"maintainer": {"added": [], "removed": ["tune"]},
                                  "member": {"added": ["triage"], "removed": []}}
    assert preview["affected"] == [{"name": "mia", "project": "Demo", "role": "maintainer"}]
    assert preview["shadow"] == []


def test_preview_refuses_a_role_table_that_is_not_valid(tmp_path):
    access = Access(tmp_path/"access.sqlite")
    valid = {role: sorted(actions) for role, actions in ROLE_ACTIONS.items()}
    with pytest.raises(ValueError, match="unknown actions: deploy"):
        access.preview_policy({**valid, "maintainer": ["read", "deploy"]})
    with pytest.raises(ValueError, match="exactly these roles"):
        access.preview_policy({**valid, "auditor": ["read"]})
    with pytest.raises(ValueError, match="owner role keeps operate"):
        access.preview_policy({**valid, "owner": ["read"]})
    with pytest.raises(ValueError, match="distinct action names"):
        access.preview_policy({**valid, "viewer": ["read", "read"]})


def test_apply_refuses_a_stale_preview_and_every_process_enforces_the_new_version_at_once(tmp_path):
    board = Access(tmp_path/"access.sqlite")
    board.enroll("mia", password_hash("long test password"), "Demo", "maintainer", int(time.time())+600)
    admin = Access(tmp_path/"access.sqlite")
    proposed = {role: sorted(actions) for role, actions in ROLE_ACTIONS.items()}
    proposed["maintainer"] = ["history", "own_action", "read", "triage", "write"]
    previewed = admin.preview_policy(proposed)["current"]
    assert board.allows("mia", "Demo", "tune")

    with pytest.raises(ValueError, match="needs a reason"):
        admin.change_policy(proposed, previewed, "riley", " ", "active")
    with pytest.raises(ValueError, match="Preview the change again"):
        admin.change_policy(proposed, "0000000000000000", "riley", "Maintainers stop tuning", "active")
    applied = admin.change_policy(proposed, previewed, "riley", "Maintainers stop tuning", "active")

    assert applied == policy_version(proposed) == board.active_policy_version()
    assert not board.allows("mia", "Demo", "tune")
    assert board.allows("mia", "Demo", "triage")
    with pytest.raises(ValueError, match="Preview the change again"):
        admin.change_policy({r: sorted(a) for r, a in ROLE_ACTIONS.items()}, previewed, "riley", "Undo", "active")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db:
        assert db.execute("SELECT version,state,actor,reason FROM policies ORDER BY id").fetchall() == [
            (previewed, "retired", "system", "Built-in role table"),
            (applied, "active", "riley", "Maintainers stop tuning")]


def test_a_grant_change_after_an_apply_records_the_applied_policy_version(tmp_path):
    access = Access(tmp_path/"access.sqlite")
    proposed = {role: sorted(actions) for role, actions in ROLE_ACTIONS.items()}
    proposed["maintainer"] = ["history", "own_action", "read", "triage", "write"]
    access.change_policy(proposed, access.active_policy_version(), "riley", "Maintainers stop tuning", "active")

    access.enroll("mia", password_hash("long test password"), "Demo", "maintainer", int(time.time())+600, "Take the Demo to-dos")

    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db:
        assert db.execute("SELECT action,name,policy FROM grant_changes").fetchall() == [
            ("grant", "mia", policy_version(proposed))]


def test_a_shadow_policy_records_what_it_would_decide_without_enforcing_it(tmp_path):
    access = Access(tmp_path/"access.sqlite")
    access.enroll("mia", password_hash("long test password"), "Demo", "maintainer", int(time.time())+600)
    active = access.active_policy_version()
    candidate = {role: sorted(actions) for role, actions in ROLE_ACTIONS.items()}
    candidate["maintainer"] = ["own_action", "read", "triage", "write"]
    shadow = access.change_policy(candidate, active, "riley", "Try maintainers without tune", "shadow")

    assert access.allows("mia", "Demo", "tune")
    assert access.allows("mia", "Demo", "tune")
    assert access.allows("mia", "Demo", "read")

    assert access.active_policy_version() == active
    decisions = access.preview_policy(candidate)["shadow"]
    assert [(d["role"], d["action"], d["active"], d["shadow"], d["seen"]) for d in decisions] == [
        ("maintainer", "read", 1, 1, 1), ("maintainer", "tune", 1, 0, 2)]
    shadow_file = tmp_path/"access-shadow.sqlite"
    assert shadow_file.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(shadow_file)) as db:
        assert {row[0] for row in db.execute("SELECT version FROM shadow_decisions")} == {shadow}


def test_the_policy_command_needs_the_password_of_a_current_owner(tmp_path, monkeypatch, capsys):
    access = Access(tmp_path/"access.sqlite")
    stored = password_hash("long test password")
    access.enroll("riley", stored, "Demo", "owner")
    access.enroll("mia", stored, "Demo", "maintainer", int(time.time())+600)
    proposed = {role: sorted(actions) for role, actions in ROLE_ACTIONS.items()}
    proposed["maintainer"] = ["history", "own_action", "read", "triage", "write"]
    (tmp_path/"policy.json").write_text(json.dumps(proposed))
    active = access.active_policy_version()
    command = ["gemba-admin", "policy-apply", "--data-root", str(tmp_path), "--policy", str(tmp_path/"policy.json"),
               "--expect", active, "--reason", "Maintainers stop tuning"]

    monkeypatch.setattr(sys, "argv", command+["--name", "mia"])
    monkeypatch.setattr(manage.getpass, "getpass", lambda *args: "long test password")
    with pytest.raises(SystemExit):
        manage.main()
    assert "current owner of every project" in capsys.readouterr().err
    monkeypatch.setattr(sys, "argv", command+["--name", "riley"])
    monkeypatch.setattr(manage.getpass, "getpass", lambda *args: "wrong password")
    with pytest.raises(SystemExit):
        manage.main()
    assert access.active_policy_version() == active

    monkeypatch.setattr(manage.getpass, "getpass", lambda *args: "long test password")
    manage.main()

    assert capsys.readouterr().out.strip() == "Active policy " + policy_version(proposed)
    assert not access.allows("mia", "Demo", "tune")


def test_a_release_moves_an_unchanged_built_in_policy_to_its_new_table_and_records_the_system_as_actor(tmp_path):
    access = Access(tmp_path/"access.sqlite")
    access.enroll("vic", password_hash("long test password"), "Demo", "member", int(time.time())+600)
    earlier = access.active_policy_version()
    candidate = {role: sorted(actions) for role, actions in ROLE_ACTIONS.items()}
    candidate["maintainer"] = ["own_action", "read", "triage", "write"]
    shadow = access.change_policy(candidate, earlier, "riley", "Try maintainers without tune", "shadow")
    # The next release's built-in table gives members triage.
    newer = {role: sorted(actions) for role, actions in ROLE_ACTIONS.items()}
    newer["member"] = ["own_action", "read", "triage"]
    assert not access.allows("vic", "Demo", "triage")

    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db, db:
        store_builtin_policy(db, (earlier, policy_version(newer)), newer)

    assert access.active_policy_version() == policy_version(newer)
    assert access.allows("vic", "Demo", "triage")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db:
        assert db.execute("SELECT version,state,actor,reason FROM policies ORDER BY id").fetchall() == [
            (earlier, "retired", "system", "Built-in role table"),
            (shadow, "retired", "riley", "Try maintainers without tune"),
            (policy_version(newer), "active", "system", "Release upgrade from built-in role table " + earlier)]


def test_a_release_leaves_an_owner_applied_policy_alone_so_an_action_no_role_holds_stays_denied(tmp_path):
    access = Access(tmp_path/"access.sqlite")
    access.enroll("riley", password_hash("long test password"), "Demo", "owner")
    builtin = access.active_policy_version()
    # The owner's policy predates the history action, so no role in it holds history.
    owners = {role: sorted(actions - {"history"}) for role, actions in ROLE_ACTIONS.items()}
    applied = access.change_policy(owners, builtin, "riley", "Our own role table", "active")
    newer = {role: sorted(actions) for role, actions in ROLE_ACTIONS.items()}
    newer["member"] = ["own_action", "read", "triage"]

    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db, db:
        store_builtin_policy(db, (builtin, policy_version(newer)), newer)

    assert access.active_policy_version() == applied
    assert not access.allows("riley", "Demo", "history")
    assert access.unassigned_actions() == ["history"]


def test_the_operations_page_tells_an_owner_which_actions_no_role_holds(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="Demo", origin=origin)
    access = app.state.access
    stored = password_hash("long test password")
    access.enroll("riley", stored, "Demo", "owner")
    access.enroll("mia", stored, "Demo", "maintainer", int(time.time())+600)
    owner = TestClient(app, base_url=origin)
    maintainer = TestClient(app, base_url=origin)
    for client, name in ((owner, "riley"), (maintainer, "mia")):
        assert client.post("/login", data={"name": name, "password": "long test password"}, headers={"origin": origin}).url.path == "/"
    assert "gives no role these actions" not in owner.get("/api/operations").text

    owners = {role: sorted(actions - {"history"}) for role, actions in ROLE_ACTIONS.items()}
    access.change_policy(owners, access.active_policy_version(), "riley", "Our own role table", "active")

    assert ("The active access policy gives no role these actions, so they stay denied: history. "
            "Give them to a role with the form below.") in owner.get("/api/operations").text
    assert "gives no role these actions" not in maintainer.get("/api/operations").text


def test_every_released_built_in_role_table_still_loads():
    # The built-in role table of each release, by version. A board may still store any of them, and a stored table
    # that no longer loads refuses every permission check. So an action may be added but never removed or renamed,
    # and the roles stay the same, unless a migration rewrites the stored policy.
    released = {
        "379f3d201d86a939": {
            "owner": ["history", "operate", "own_action", "read", "triage", "tune", "write"],
            "maintainer": ["history", "own_action", "read", "triage", "tune", "write"],
            "member": ["own_action", "read"],
            "viewer": ["history", "read"],
        },
    }
    assert set(released) == set(RELEASED_POLICY_VERSIONS), "Record here the built-in role table of each released version"
    for version, table in released.items():
        assert policy_version(table) == version, f"The table recorded here is not the built-in table of release {version}"
        try:
            checked_policy(table)
        except ValueError as error:
            pytest.fail(f"A board that stored the built-in role table of release {version} would refuse every permission "
                        f"check: {error}. Keep the old action name, or write a migration of the stored policy.")


def test_the_current_built_in_role_table_is_listed_as_released():
    assert POLICY_VERSION in RELEASED_POLICY_VERSIONS, (
        f"ROLE_ACTIONS changed, so the built-in role table is now version {POLICY_VERSION}. Append it to "
        "RELEASED_POLICY_VERSIONS in access.py, so a board still on an earlier built-in table moves to it at start, "
        "and record the table in test_every_released_built_in_role_table_still_loads.")


def test_a_rollback_after_a_release_upgrade_makes_the_older_built_in_table_active_again(tmp_path):
    older = {"owner": ["operate", "read"], "maintainer": ["read"], "member": ["read"], "viewer": ["read"]}
    # The newer release added an action, audit, that the older code does not know.
    newer = {"owner": ["audit", "operate", "read"], "maintainer": ["read"], "member": ["read"],
             "viewer": ["read"]}
    older_version, newer_version = policy_version(older), policy_version(newer)
    access = Access(tmp_path/"access.sqlite")
    access.enroll("riley", password_hash("long test password"), "Demo", "owner")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db:
        db.execute("DELETE FROM policies")  # This board's policy history starts on the older release.
        db.commit()
        store_builtin_policy(db, (older_version,), older)
        db.commit()
        store_builtin_policy(db, (older_version, newer_version), newer)
        db.commit()
    with pytest.raises(PolicyError, match="unknown actions: audit"):
        access.allows("riley", "Demo", "operate")

    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db, db:
        store_builtin_policy(db, (older_version,), older)

    assert access.allows("riley", "Demo", "operate")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db:
        assert db.execute("SELECT version,state,actor,reason FROM policies ORDER BY id").fetchall() == [
            (older_version, "retired", "system", "Built-in role table"),
            (newer_version, "retired", "system", "Release upgrade from built-in role table " + older_version),
            (older_version, "active", "system", "Release rollback to built-in role table " + older_version)]


def test_a_rollback_leaves_an_owner_applied_policy_alone(tmp_path):
    older = {"owner": ["operate", "read"], "maintainer": ["read"], "member": ["read"], "viewer": ["read"]}
    newer = {"owner": ["history", "operate", "read"], "maintainer": ["read"], "member": ["read"],
             "viewer": ["read"]}
    owners = {"owner": ["history", "operate", "read"], "maintainer": ["read", "write"], "member": ["read"], "viewer": ["read"]}
    older_version, newer_version = policy_version(older), policy_version(newer)
    access = Access(tmp_path/"access.sqlite")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db:
        db.execute("DELETE FROM policies")  # This board's policy history starts on the older release.
        db.commit()
        store_builtin_policy(db, (older_version,), older)
        db.commit()
        store_builtin_policy(db, (older_version, newer_version), newer)
        db.commit()
    applied = access.change_policy(owners, newer_version, "riley", "Maintainers write", "active")

    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db, db:
        store_builtin_policy(db, (older_version,), older)

    assert access.active_policy_version() == applied
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db:
        assert db.execute("SELECT version,state,actor,reason FROM policies ORDER BY id").fetchall() == [
            (older_version, "retired", "system", "Built-in role table"),
            (newer_version, "retired", "system", "Release upgrade from built-in role table " + older_version),
            (applied, "active", "riley", "Maintainers write")]


def test_a_second_rollback_in_a_row_also_makes_the_older_built_in_table_active_again(tmp_path):
    oldest = {"owner": ["operate", "read"], "maintainer": ["read"], "member": ["read"], "viewer": ["read"]}
    middle = {"owner": ["history", "operate", "read"], "maintainer": ["read"], "member": ["read"],
              "viewer": ["read"]}
    # The newest release added an action, audit, that the code of the two older releases does not know.
    newest = {"owner": ["audit", "history", "operate", "read"], "maintainer": ["read"], "member": ["read"], "viewer": ["read"]}
    o, m, n = policy_version(oldest), policy_version(middle), policy_version(newest)
    access = Access(tmp_path/"access.sqlite")
    access.enroll("riley", password_hash("long test password"), "Demo", "owner")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db:
        db.execute("DELETE FROM policies")  # This board's policy history starts on the oldest release.
        db.commit()
        # Each start of a release, in order: the first start, two upgrades, then two rollbacks.
        for released, builtin in [((o,), oldest), ((o, m), middle), ((o, m, n), newest), ((o, m), middle), ((o,), oldest)]:
            store_builtin_policy(db, released, builtin)
            db.commit()

    assert access.allows("riley", "Demo", "operate")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db:
        assert db.execute("SELECT version,state,actor,reason FROM policies ORDER BY id").fetchall() == [
            (o, "retired", "system", "Built-in role table"),
            (m, "retired", "system", "Release upgrade from built-in role table " + o),
            (n, "retired", "system", "Release upgrade from built-in role table " + m),
            (m, "retired", "system", "Release rollback to built-in role table " + m),
            (o, "active", "system", "Release rollback to built-in role table " + o)]


def test_a_rollback_leaves_a_damaged_policy_alone_so_every_check_keeps_refusing(tmp_path):
    older = {"owner": ["operate", "read"], "maintainer": ["read"], "member": ["read"], "viewer": ["read"]}
    newer = {"owner": ["history", "operate", "read"], "maintainer": ["read"], "member": ["read"],
             "viewer": ["read"]}
    older_version, newer_version = policy_version(older), policy_version(newer)
    access = Access(tmp_path/"access.sqlite")
    access.enroll("riley", password_hash("long test password"), "Demo", "owner")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db:
        db.execute("DELETE FROM policies")  # This board's policy history starts on the older release.
        db.commit()
        store_builtin_policy(db, (older_version,), older)
        db.commit()
        store_builtin_policy(db, (older_version, newer_version), newer)
        db.commit()
        db.execute("UPDATE policies SET roles=json_set(roles,'$.viewer',json('[\"read\",\"write\"]')) WHERE state='active'")
        db.commit()

    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db, db:
        store_builtin_policy(db, (older_version,), older)

    with pytest.raises(PolicyError, match="does not match its stored content"):
        access.allows("riley", "Demo", "operate")
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db:
        assert db.execute("SELECT version,state FROM policies ORDER BY id").fetchall() == [
            (older_version, "retired"), (newer_version, "active")]
