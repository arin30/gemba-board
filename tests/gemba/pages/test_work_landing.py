"""The Work landing names what each row waits on: its owner, last change and next action."""
from fastapi.testclient import TestClient

from gemba.accounts.access import password_hash
from gemba.pages.settings_overview import when
from gemba.pages.web import create_app


def test_work_in_progress_rows_show_owner_last_change_and_next_action(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    ledger = app.state.ledger
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    blocked = ledger.capture("P", "planner", "capture-1", "Blocked job")
    hold = ledger.block("P", "steward", "block", blocked["id"], 1, "owner", "Check logs", "CI passes on main",
                        "2099-01-01T00:00:00Z")
    waiting = ledger.capture("P", "planner", "capture-2", "Waiting job")
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})

    floor = client.get("/api/floor").json()
    work = {w["id"]: w for w in floor["work"]}
    check_logs = {"body": "Check logs", "owner": "owner", "due": "2099 Jan 1, 12:00 AM UTC", "overdue": False,
                  "resume_when": "CI passes on main"}
    assert (work[1]["state"], work[1]["owner"], work[1]["changed"], work[1]["next"]) == (
        "blocked", "planner", when(hold["updated_at"]), check_logs)
    assert (work[2]["state"], work[2]["owner"], work[2]["changed"], work[2]["next"]) == (
        "needs_triage", "planner", when(waiting["updated_at"]), None)
    # A decision names its work item, so the question has its context.
    assert [(d["body"], d["work_id"], d["title"], d["due"]) for d in floor["decisions"]] == [
        ("Check logs", 1, "Blocked job", "2099 Jan 1, 12:00 AM UTC")]

    mine, = client.get("/api/work?view=actions").json()["actions"]
    assert (mine["due"], mine["resume_when"], mine["evidence"]) == ("2099 Jan 1, 12:00 AM UTC", "CI passes on main", None)

    action = ledger.list_actions("P", "owner")[0]
    ledger.resolve_action("P", "owner", "resolve", action["id"], action["version"], "logs checked")
    floor = client.get("/api/floor").json()
    blocked = next(w for w in floor["work"] if w["id"] == 1)
    assert floor["decisions"] == [] and (blocked["state"], blocked["next"]) == ("blocked", None)


def test_sidebar_counts_work_needing_triage_and_my_open_actions(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    ledger = app.state.ledger
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    blocked = ledger.capture("P", "planner", "capture-1", "Blocked job")
    ledger.block("P", "steward", "block", blocked["id"], 1, "owner", "Check logs", "CI passes on main",
                 "2099-01-01T00:00:00Z")
    ledger.capture("P", "planner", "capture-2", "Waiting job")
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})

    # One item still needs triage (the other is blocked) and the owner has one open action, on every page.
    page = client.get("/work/999999").text
    assert '<span class="label">New requests</span><span class="count">1</span>' in page
    assert '<span class="label">My actions</span><span class="count">1</span>' in page

    action = ledger.list_actions("P", "owner")[0]
    ledger.resolve_action("P", "owner", "resolve", action["id"], action["version"], "logs checked")
    # A zero count shows no badge.
    assert '<span class="label">My actions</span></a>' in client.get("/work/999999").text


def test_a_new_to_do_is_a_card_on_my_actions_and_not_in_the_count_of_other_work(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})
    page = client.get("/api/work?view=actions").json()

    client.post("/work", data={"csrf": page["csrf"], "key": page["key"], "kind": "todo", "title": "Call the supplier"},
                headers={"origin": origin})

    # My actions draws one card for each action. It shows the other work only as a count.
    page = client.get("/api/work?view=actions").json()
    assert [(a["body"], a["do"]) for a in page["actions"]] == [("Call the supplier", "report")]
    assert page["work"] == []
