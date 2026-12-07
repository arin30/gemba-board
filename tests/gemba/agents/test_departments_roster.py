"""Operations > Departments shows each agent's session identity to owners only, with the autopilot's sessions in the
same departments. React draws the page (ui/src/Departments.tsx) from the data of
GET /api/departments, so the tests read that data."""
from contextlib import closing
import time

from fastapi.testclient import TestClient

from gemba.accounts.access import password_hash
from gemba.agents.autopilot import Autopilot
from gemba.pages.web import create_app


def test_departments_show_session_identity_to_owners_only(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    workflow, access = app.state.workflow, app.state.access
    workflow.register_project("P", "admin", "register", revision=1, steward="steward", repos=["repo/test"], hosts=["host"])
    workflow.set_capacity("P", "admin", "capacity", "Eng", 2)
    workflow.enroll_agent("P", "admin", "enroll-maker", "maker", role="Eng", provider="fixture", account="acct-1",
                          session="session/maker", sponsor="maker")
    workflow.enroll_agent("P", "admin", "enroll-idle", "idle", role="Eng", provider="fixture", account="acct-1",
                          session="session/idle", sponsor="idle")
    access.enroll("owner", password_hash("long test password"), "P", "owner")
    access.enroll("viewer", password_hash("long test password"), "P", "viewer", int(time.time()) + 600)

    owner = TestClient(app, base_url=origin)
    owner.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})
    agents = owner.get("/api/departments").json()["agents"]
    assert agents == [
        {"department": "Eng", "name": "idle", "identity": "fixture · acct-1 · session/idle", "state": "enrolled",
         "work_id": None, "work_href": None, "stage": None},
        {"department": "Eng", "name": "maker", "identity": "fixture · acct-1 · session/maker", "state": "enrolled",
         "work_id": None, "work_href": None, "stage": None},
    ]

    viewer = TestClient(app, base_url=origin)
    viewer.post("/login", data={"name": "viewer", "password": "long test password"}, headers={"origin": origin})
    answer = viewer.get("/api/departments")
    assert answer.json()["agents"][1] == {"department": "Eng", "name": None, "identity": None, "state": "enrolled",
                                          "work_id": None, "work_href": None, "stage": None}
    assert "acct-1" not in answer.text and "session/maker" not in answer.text and "maker" not in answer.text


def test_departments_list_the_autopilots_sessions_with_the_enrolled_agents_and_show_usage_to_owners(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    ledger, workflow, access = app.state.ledger, app.state.workflow, app.state.access
    workflow.register_project("P", "admin", "register", revision=1, steward="steward", repos=["repo/test"], hosts=["host"])
    workflow.set_capacity("P", "admin", "capacity", "engineering", 2)
    work = ledger.capture("P", "planner", "capture", "Build it")["id"]
    autopilot = Autopilot(ledger)
    # These rows stand in for a build session the autopilot started and a usage reading it took; test_autopilot has the flow.
    with closing(ledger._connect()) as db, db:
        db.execute("INSERT INTO agent_sessions(project,work_id,name,purpose,tool,state,started_at,updated_at) "
                   "VALUES ('P',?,?,'build','codex','working','t','t')", (work, f"gf-{work}"))
    autopilot._record_usage({"claude": {"at": time.time(), "five_hour": {"used_percentage": 93, "resets_at": time.time() + 600}},
                             "codex": None})
    autopilot._record_tools({"codex": dict(installed=True, version="codex-cli 0.172.0", signed_in=False)})
    access.enroll("owner", password_hash("long test password"), "P", "owner")
    access.enroll("viewer", password_hash("long test password"), "P", "viewer", int(time.time()) + 600)

    owner = TestClient(app, base_url=origin)
    owner.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})
    data = owner.get("/api/departments").json()
    assert {"role": "engineering", "holds": 1, "waiting": 0, "slots": 2, "approved": 2, "request": None, "note": "",
            "noted_at": ""} in data["departments"]
    assert data["agents"] == [{"department": "engineering", "name": "Autopilot",
                               "identity": f"Codex · agent container · gf-{work}", "state": "Working",
                               "work_id": work, "work_href": f"/work/{work}#agent", "stage": "build"}]
    assert data["tools"] == [
        {"tool": "Codex", "version": "codex-cli 0.172.0", "status": "Not signed in", "last_update": "", "update_failed": False,
         "next_step": "Sign in: run codex on the machine that runs the agents."}]
    # The board's last update of Codex failed: the page then warns that a person must update the tool.
    with closing(ledger._connect()) as db, db:
        db.execute("INSERT INTO agent_tool_updates VALUES ('codex',?,'Failed: npm error code EACCES')", (time.time(),))
    [tool] = owner.get("/api/departments").json()["tools"]
    assert tool["update_failed"] and tool["last_update"].startswith("Failed: npm error code EACCES, ")
    reading = data["usage"]["readings"][0]
    assert (reading["tool"], reading["window_minutes"], reading["used_percent"], reading["limited"]) == ("claude", 300, 93, True)
    # Measures · Usage shows the same readings, and the agent runs of each tool.
    usage = owner.get("/api/measures/usage").json()
    assert usage["headline"].startswith("Claude (5 hours) is at its plan limit.")
    plans, runs = usage["bars"][0]["bars"], usage["bars"][1]["bars"]
    assert [(b["name"], b["value"], b["tone"]) for b in plans] == [("Claude · 5 hours", 93, "danger")]
    assert [(b["name"], b["text"]) for b in runs] == [("Codex", "1 run")]

    viewer = TestClient(app, base_url=origin)
    viewer.post("/login", data={"name": "viewer", "password": "long test password"}, headers={"origin": origin})
    data = viewer.get("/api/departments").json()
    assert data["agents"] == [{"department": "engineering", "name": None, "identity": None, "state": "Working",
                               "work_id": work, "work_href": f"/work/{work}#agent", "stage": "build"}]
    assert data["usage"] is None and data["tools"] == []
    assert [chart["title"] for chart in viewer.get("/api/measures/usage").json()["bars"]] == [
        "Agent runs by tool, last 14 days"]


def test_the_item_page_shows_the_reports_first_paragraph_and_folds_its_details(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    ledger, workflow, access = app.state.ledger, app.state.workflow, app.state.access
    workflow.register_project("P", "admin", "register", revision=1, steward="steward", repos=["repo/test"], hosts=["host"])
    work = ledger.capture("P", "planner", "capture", "Build it")["id"]
    with closing(ledger._connect()) as db, db:
        db.execute("INSERT INTO agent_sessions(project,work_id,name,purpose,tool,state,started_at,updated_at,report,report_status) "
                   "VALUES ('P',?,?,'build','codex','needs_you',?,?,?,'blocked')",
                   (work, f"gf-{work}", "2026-11-27T00:00:00+00:00", "2026-11-27T00:00:00+00:00",
                    "Reply yes to rerun the check; I then merge it.\n\nCommit abc1 changed the tests."))
    access.enroll("owner", password_hash("long test password"), "P", "owner")

    owner = TestClient(app, base_url=origin)
    owner.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})
    agent = owner.get(f"/api/work/{work}").json()["agent"]
    assert (agent["report"], agent["report_more"]) == ("Reply yes to rerun the check; I then merge it.", "Commit abc1 changed the tests.")
