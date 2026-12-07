"""Work journeys on the board: each refusal says why, and each action leaves a receipt and a next step."""
from datetime import datetime, timedelta, timezone
import time
from contextlib import closing

from fastapi.testclient import TestClient

from gemba.accounts.access import password_hash
from gemba.pages.web import COOKIE, create_app

ORIGIN = "https://board.example.test"
BROWSER = {"origin": ORIGIN, "accept": "text/html"}
# The item page sends its forms with this header. The board then gives the reason for a refusal as data, and the
# page shows the reason next to the form, which keeps the typed text.
ITEM_PAGE = {"origin": ORIGIN, "accept": "application/json"}


def test_later_in_triage_needs_the_date_the_request_comes_back(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    app.state.ledger.capture("P", "owner", "capture-1", "Request to triage")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)
    csrf = app.state.access.session(client.cookies[COOKIE])["csrf"]
    decide = client.get("/api/work/1").json()["decide"]
    assert "parked" not in [o["value"] for f in decide["fields"] if f["name"] == "state" for o in f["options"]]
    assert next(f["label"] for f in decide["fields"] if f["name"] == "until") == (
        "Date it comes back, for the decision Later (YYYY-MM-DD)")
    form = dict(csrf=csrf, key="later-1", version="1", state="deferred")

    refused = client.post("/work/1/triage", data=form, headers=ITEM_PAGE, follow_redirects=False)
    assert refused.status_code == 400
    assert refused.json() == {"detail": "Later needs the date it comes back, and only Later has one"}

    until = (datetime.now(timezone.utc).date() + timedelta(days=7)).isoformat()
    saved = client.post("/work/1/triage", data={**form, "until": until}, headers=BROWSER, follow_redirects=False)
    assert saved.headers["location"] == "/?view=triage&saved=1"  # no Undo: it would lose the date
    assert app.state.ledger.deferred_until("P") == {1: until}


def test_refused_triage_names_the_reason(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    request = app.state.ledger.capture("P", "planner", "capture-1", "Request to triage")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)
    csrf = app.state.access.session(client.cookies[COOKIE])["csrf"]
    form = dict(csrf=csrf, key="triage-1", version="1", state="deferred", owner="planner",
                reason="Typed reason survives", acceptance="Typed criteria survive")

    # The form suggests the viewer, not a requester who cannot read the project.
    decide = client.get("/api/work/1").json()["decide"]
    assert next(f["value"] for f in decide["fields"] if f["name"] == "owner") == "owner"

    # A typed owner who cannot read the project: the refusal names the Owner field.
    refused = client.post("/work/1/triage", data=form, headers=ITEM_PAGE, follow_redirects=False)
    assert refused.status_code == 422
    assert refused.json() == {"detail": "Owner planner cannot read this project. Choose someone enrolled in it."}

    # A ledger refusal shows the ledger's own reason, not a generic "reload and retry".
    refused = client.post("/work/1/triage", data={**form, "state": "ready", "owner": "owner"}, headers=ITEM_PAGE,
                          follow_redirects=False)
    assert refused.status_code == 400 and refused.json() == {"detail": "Missing recipient"}
    assert app.state.ledger.get_work("P", request["id"])["state"] == "needs_triage"

    # Away from a work item, the error page shows the reason too.
    refused = client.post("/work", data=dict(csrf=csrf, key="capture-2", kind="todo", title=" "), headers=BROWSER)
    assert refused.status_code == 400 and '<p class="error">Missing title</p>' in refused.text


def test_a_steward_blocks_a_request_and_assigns_its_resolver_next_action_and_resume_condition(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    app.state.access.enroll("dana", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    app.state.access.enroll("vic", password_hash("long test password"), "P", "viewer", int(time.time()) + 600)
    app.state.ledger.capture("P", "owner", "capture-1", "Request held by a broken check", kind="request")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)
    csrf = app.state.access.session(client.cookies[COOKIE])["csrf"]
    offered = [f["title"] for f in client.get("/api/work/1").json()["forms"]]
    assert "Block and assign a resolver" in offered and "Plan delivery" in offered and "Add child work" in offered
    form = dict(csrf=csrf, key="block-1", version="1", resolver="vic", next_action="Check the CI logs",
                resume_when="CI passes on main", due="2099-01-01T09:00")

    # A viewer cannot take an action, so the block is refused with its reason.
    refused = client.post("/work/1/block", data=form, headers=ITEM_PAGE, follow_redirects=False)
    assert refused.status_code == 422
    assert refused.json() == {"detail": "The resolver must be someone enrolled in this project who can take actions."}

    blocked = client.post("/work/1/block", data={**form, "resolver": "dana"}, headers=BROWSER, follow_redirects=False)
    assert blocked.status_code == 303
    assert app.state.ledger.get_work("P", 1)["state"] == "blocked"
    action = app.state.ledger.list_actions("P", "dana")[0]
    assert (action["kind"], action["body"], action["resume_when"], action["due_at"]) == (
        "blocker", "Check the CI logs", "CI passes on main", "2099-01-01T09:00:00.000000+00:00")
    offered = [f["title"] for f in client.get("/api/work/1").json()["forms"]]
    assert "Block and assign a resolver" not in offered
    # The workflow takes a delivery plan or child only before execution, so a blocked request offers neither (CONTROLS-07).
    assert "Plan delivery" not in offered and "Add child work" not in offered

    # Only a steward blocks work: a member signed in on their own session is refused.
    member = TestClient(app, base_url=ORIGIN)
    member.post("/login", data={"name": "dana", "password": "long test password"}, headers=BROWSER)
    member_csrf = app.state.access.session(member.cookies[COOKIE])["csrf"]
    app.state.ledger.capture("P", "owner", "capture-2", "Another request", kind="request")
    assert "Block and assign a resolver" not in [f["title"] for f in member.get("/api/work/2").json()["forms"]]
    refused = member.post("/work/2/block", data={**form, "csrf": member_csrf, "key": "block-2", "resolver": "dana"},
                          headers=BROWSER, follow_redirects=False)
    assert refused.status_code == 403


def test_the_floor_shows_blocked_handoffs(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    app.state.access.enroll("dana", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    app.state.ledger.capture("P", "owner", "capture-1", "Request held by a broken check", kind="request")
    app.state.ledger.block("P", "owner", "block-1", 1, 1, "dana", "Check the CI logs", "CI passes on main",
                           "2099-01-01T09:00:00+00:00")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)

    floor = client.get("/api/floor").json()

    # The blocked request names its next action, who owns it, when it is due and when it continues (U-50).
    assert [(w["id"], w["state"], w["next"]) for w in floor["work"]] == [
        (1, "blocked", {"body": "Check the CI logs", "owner": "dana", "due": "2099 Jan 1, 9:00 AM UTC",
                        "overdue": False, "resume_when": "CI passes on main"})]


def test_the_floor_names_and_marks_a_department_at_or_over_its_wip_limit(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    for n in range(1, 5):
        app.state.ledger.capture("P", "owner", f"capture-{n}", f"Job {n}")
    with closing(app.state.ledger._connect()) as db, db:
        db.executemany("INSERT INTO dispatch_roles VALUES (?,?,?)",
                       [("P", "engineering", 2), ("P", "qa", 1), ("P", "planning", 3)])
        # These rows stand in for the sessions that the autopilot started; test_autopilot has the flow.
        db.executemany("INSERT INTO agent_sessions(project,work_id,name,purpose,tool,state,started_at,updated_at) "
                       "VALUES ('P',?,?,?,'codex','working','2026-11-07T09:00:00+00:00','2026-11-07T09:00:00+00:00')",
                       [(1, "gf-1", "build"), (2, "gf-2", "build"), (3, "gf-3", "review"), (4, "gf-4", "review")])
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)

    floor = client.get("/api/floor").json()["floor"]

    # The page marks a department from these two numbers: "Full" at its limit and "Over the limit" above it (B-65, U-49).
    assert {d["role"]: (d["active"], d["slots"]) for d in floor} == {"engineering": (2, 2), "qa": (2, 1), "planning": (0, 3)}


def test_the_daily_gemba_walk_filters_the_floor_by_department_and_opens_the_blocked_handoff(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    app.state.access.enroll("dana", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    with closing(app.state.ledger._connect()) as db, db:
        db.executemany("INSERT INTO dispatch_roles VALUES (?,?,?)", [("P", "Engineering", 2), ("P", "QA", 1)])
    app.state.ledger.capture("P", "owner", "capture-1", "Request held by a broken check", kind="request")
    app.state.ledger.block("P", "owner", "block-1", 1, 1, "dana", "Check the CI logs", "CI passes on main",
                           "2099-01-01T09:00:00+00:00")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)

    # Unfiltered, the floor lists every department.
    floor = client.get("/api/floor").json()
    assert sorted(d["role"] for d in floor["floor"]) == ["Engineering", "QA"] and floor["department"] == ""

    # Filtered to QA, the floor keeps the choice in its URL, so Back and reload return to it (AF-037).
    qa = client.get("/api/floor?department=QA").json()
    assert [d["role"] for d in qa["floor"]] == ["QA"] and qa["department"] == "QA"
    assert sorted(qa["departments"]) == ["Engineering", "QA"]  # the filter still offers each department

    # From the floor the walker opens the blocked item and reads its resolver, next action and resume condition.
    assert [w["id"] for w in qa["work"] if w["state"] == "blocked"] == [1]
    action = client.get("/api/work/1").json()["actions"][0]
    assert (action["body"], action["owner"], action["due"]) == ("Check the CI logs", "dana", "2099 Jan 1, 9:00 AM UTC")
    assert action["note"] == "Done when: CI passes on main"

    # A department no longer on the floor, as from an old link, says so and offers the way out.
    gone = client.get("/api/floor?department=Marketing").json()
    assert gone["floor"] == [] and gone["department"] == "Marketing"


def test_the_mine_filter_shows_my_work(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("dana", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    ledger = app.state.ledger
    ledger.capture("P", "owner", "capture-1", "Owned by dana", kind="request", owner="dana")
    ledger.capture("P", "owner", "capture-2", "Owned by someone else", kind="request", owner="erin")
    ledger.capture("P", "owner", "capture-3", "Blocked on an action dana holds", kind="request")
    ledger.block("P", "owner", "block-3", 3, 1, "dana", "Check the CI logs", "CI passes on main", "2099-01-01T09:00:00+00:00")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "dana", "password": "long test password"}, headers=BROWSER)

    floor = client.get("/api/floor").json()
    assert not floor["mine"] and len(floor["work"]) == 3

    mine = client.get("/api/floor?mine=1").json()
    assert mine["mine"]
    work = {w["id"]: w for w in mine["work"]}
    assert {id: w["title"] for id, w in work.items()} == {1: "Owned by dana", 3: "Blocked on an action dana holds"}
    assert (work[3]["next"]["body"], work[3]["next"]["owner"], work[3]["next"]["due"]) == ("Check the CI logs", "dana", "2099 Jan 1, 9:00 AM UTC")


def test_a_work_item_and_its_parent_link_to_each_other(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    ledger = app.state.ledger
    parent = ledger.capture("P", "owner", "capture-1", "Ship the retry budget", kind="request")["id"]
    child = ledger.capture("P", "owner", "capture-2", "Measure retries", kind="request")["id"]
    app.state.workflow.add_child("P", "owner", "child", parent, child, required=True, outcome="retries measured")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)

    # Parent and child open each other (F-07).
    parent_facts = [row for group in client.get(f"/api/work/{parent}").json()["facts"] for row in group["rows"]]
    assert {"label": f"Child GF-{child}", "text": "retries measured · required · pending · revision none · no evidence",
            "href": f"/work/{child}", "block": False} in parent_facts
    child_facts = [row for group in client.get(f"/api/work/{child}").json()["facts"] for row in group["rows"]]
    assert {"label": "Child of", "text": f"GF-{parent}", "href": f"/work/{parent}", "block": False} in child_facts


def test_each_triage_decision_leaves_a_receipt_and_opens_the_next_request(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    app.state.ledger.capture("P", "owner", "capture-1", "First request", kind="request")
    app.state.ledger.capture("P", "owner", "capture-2", "Second request", kind="request")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)
    csrf = app.state.access.session(client.cookies[COOKIE])["csrf"]

    # The decision list offers only what a request awaiting triage can become, by name.
    decide = client.get("/api/work/1").json()["decide"]
    decisions = next(f["options"] for f in decide["fields"] if f["name"] == "state")
    assert {"value": "declined", "label": "Decline"} in decisions
    assert "needs_triage" not in [d["value"] for d in decisions]

    first = client.post("/work/1/triage", data=dict(csrf=csrf, key="triage-1", version="1", state="declined", owner="owner"),
                        headers=BROWSER, follow_redirects=False)
    assert first.headers["location"] == "/work/2?saved=1&undo=needs_triage"
    # The page reads its data with the same query as its address.
    saved = client.get("/api/work/2?saved=1&undo=needs_triage").json()["saved"]
    assert (saved["work_id"], saved["title"]) == (1, "First request")
    assert saved["text"] == "Declined · Next step: None · a steward can send it back to New requests"

    # With no request left to triage, the receipt shows on the empty Needs triage list.
    last = client.post("/work/2/triage", data=dict(csrf=csrf, key="triage-2", version="1", state="discovery", owner="owner"),
                       headers=BROWSER, follow_redirects=False)
    assert last.headers["location"] == "/?view=triage&saved=2&undo=needs_triage"
    triage = client.get("/api/work?view=triage&saved=2&undo=needs_triage").json()  # the data of that page
    assert (triage["saved"]["work_id"], triage["saved"]["title"], triage["saved"]["state"]) == (2, "Second request", "discovery")
    assert triage["work"] == []


def test_a_triage_move_that_changed_only_the_state_can_be_undone_from_its_receipt(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    app.state.ledger.capture("P", "owner", "capture-1", "Sent for a look by mistake", kind="request", owner="owner")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)
    csrf = app.state.access.session(client.cookies[COOKIE])["csrf"]

    moved = client.post("/work/1/triage", data=dict(csrf=csrf, key="look-1", version="1", state="discovery"),
                        headers=BROWSER, follow_redirects=False)
    assert moved.headers["location"] == "/?view=triage&saved=1&undo=needs_triage"
    receipt = client.get("/api/work?view=triage&saved=1&undo=needs_triage").json()["saved"]  # the data of that page
    assert (receipt["title"], receipt["state"]) == ("Sent for a look by mistake", "discovery")
    assert receipt["undo"] == {"route": "/work/1/triage", "before": "needs_triage", "fields": [
        {"name": "version", "value": "2"}, {"name": "state", "value": "needs_triage"},
        {"name": "acceptance", "value": ""}, {"name": "reason", "value": "Undo"}]}

    # Undo is the same triage form with the recorded previous state, so it lands like any triage move.
    undone = client.post("/work/1/triage", data=dict(csrf=csrf, key="undo-1", version="2", state="needs_triage",
                                                     acceptance="", reason="Undo"), headers=BROWSER, follow_redirects=False)
    assert undone.status_code == 303
    assert app.state.ledger.get_work("P", 1)["state"] == "needs_triage"
    # A stale Undo, after someone else moved the item, is refused by its version.
    assert client.post("/work/1/triage", data=dict(csrf=csrf, key="undo-stale", version="2", state="needs_triage"),
                       headers=BROWSER, follow_redirects=False).status_code == 409

    # A decline that also changed the owner offers no Undo, and its receipt says why (AF-159).
    app.state.access.enroll("dana", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    declined = client.post("/work/1/triage", data=dict(csrf=csrf, key="decline-1", version="3", state="declined", owner="dana"),
                           headers=BROWSER, follow_redirects=False)
    assert declined.headers["location"] == "/?view=triage&saved=1&no_undo=1"
    receipt = client.get("/api/work?view=triage&saved=1&no_undo=1").json()["saved"]
    assert (receipt["state"], receipt["next_step"]) == ("declined", "None · a steward can send it back to New requests")
    assert (receipt["no_undo"], receipt["undo"]) == (True, None)  # the page then says why there is no Undo

    # A link that names a state the item cannot return to offers no Undo.
    assert client.get("/api/work?view=triage&saved=1&undo=ready").json()["saved"]["undo"] is None


def test_a_request_shows_its_stage_on_the_delivery_line(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    app.state.ledger.capture("P", "owner", "capture-1", "First request", kind="request")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)
    csrf = app.state.access.session(client.cookies[COOKIE])["csrf"]

    # A captured request is at the first stage, "New" (U-02).
    new = client.get("/api/work/1").json()
    assert (new["stage"], new["where"]) == (0, "New request")

    # Sent to discovery, it has passed "New" and is at "Plan".
    client.post("/work/1/triage", data=dict(csrf=csrf, key="triage-1", version="1", state="discovery", owner="owner"),
                headers=BROWSER)
    planned = client.get("/api/work/1").json()
    assert (planned["stage"], planned["where"]) == (1, "Needs a look first")


def test_a_recorded_result_leaves_a_receipt_and_opens_my_next_action_by_due_time(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    ledger = app.state.ledger
    ledger.capture("P", "owner", "capture-1", "Due later", kind="request")
    ledger.capture("P", "owner", "capture-2", "Due sooner", kind="request")
    ledger.block("P", "owner", "block-1", 1, 1, "owner", "Check the cache", "Cache warm", "2099-02-01T00:00:00+00:00")
    ledger.block("P", "owner", "block-2", 2, 1, "owner", "Check the logs", "CI passes", "2099-01-01T00:00:00+00:00")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)
    csrf = app.state.access.session(client.cookies[COOKIE])["csrf"]
    sooner, later = (next(a for a in ledger.list_actions("P", "owner") if a["work_id"] == w) for w in (2, 1))

    # My actions lists the action due sooner first, though it was assigned last.
    # A blocked item with its blocker open cannot return to triage yet, so the page offers no decision.
    assert "Plan or route work" not in [f["title"] for f in client.get("/api/work/2").json()["forms"]]
    mine = client.get("/api/work?view=actions").json()["actions"]
    assert [a["body"] for a in mine] == ["Check the logs", "Check the cache"]

    done = client.post(f"/work/2/actions/{sooner['id']}/complete",
                       data=dict(csrf=csrf, key="result-1", version=str(sooner["version"]), evidence="Logs clean"),
                       headers=BROWSER, follow_redirects=False)
    assert done.headers["location"] == f"/work/1?saved=2&action={sooner['id']}"
    saved = client.get(f"/api/work/1?saved=2&action={sooner['id']}").json()["saved"]
    assert (saved["work_id"], saved["title"]) == (2, "Due sooner")
    assert saved["text"].startswith("Stopped · Check the logs: done · Next step: ")
    # With its blocker done, the item offers only its way back to New requests.
    decide = next(f for f in client.get("/api/work/2").json()["forms"] if f["title"] == "Plan or route work")
    assert next(f["options"] for f in decide["fields"] if f["name"] == "state") == [
        {"value": "needs_triage", "label": "Send back to New requests"}]

    last = client.post(f"/work/1/actions/{later['id']}/complete",
                       data=dict(csrf=csrf, key="result-2", version=str(later["version"]), evidence="Cache warm"),
                       headers=BROWSER, follow_redirects=False)
    assert last.headers["location"] == f"/?view=actions&saved=1&action={later['id']}"
    receipt = client.get(f"/api/work?view=actions&saved=1&action={later['id']}").json()["saved"]  # the data of that page
    assert receipt["result"] == "Check the cache: done"


def test_an_action_past_its_due_time_is_marked_overdue(tmp_path):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    app.state.ledger.capture("P", "owner", "capture-1", "Missed check", kind="request")
    app.state.ledger.capture("P", "owner", "capture-2", "Future check", kind="request")
    app.state.ledger.block("P", "owner", "block-1", 1, 1, "owner", "Check the logs", "CI passes", "2020-01-01T09:00:00Z")
    app.state.ledger.block("P", "owner", "block-2", 2, 1, "owner", "Check the cache", "Cache warm", "2099-01-01T09:00:00Z")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers=BROWSER)

    # The missed due time is marked on the floor, in My actions and on the work item; the future one is not.
    decisions = client.get("/api/floor").json()["decisions"]
    assert {d["due"]: d["overdue"] for d in decisions} == {"2020 Jan 1, 9:00 AM UTC": True, "2099 Jan 1, 9:00 AM UTC": False}
    missed, future = (client.get(f"/api/work/{n}").json()["actions"][0] for n in (1, 2))
    assert (missed["due"], missed["overdue"]) == ("2020 Jan 1, 9:00 AM UTC", True)
    assert (future["due"], future["overdue"]) == ("2099 Jan 1, 9:00 AM UTC", False)
    mine = client.get("/api/work?view=actions").json()["actions"]
    assert {a["due"]: a["overdue"] for a in mine} == {"2020 Jan 1, 9:00 AM UTC": True, "2099 Jan 1, 9:00 AM UTC": False}
