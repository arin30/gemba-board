"""The floor opens with where things stand: what the agents do, in plain words. test_autopilot_pages.py has the plan."""
from contextlib import closing
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from gemba.accounts.access import password_hash
from gemba.pages.web import create_app


def test_the_floor_names_the_work_now_the_last_report_and_what_comes_next(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="Demo", origin=origin)
    ledger = app.state.ledger
    app.state.access.enroll("owner", password_hash("long test password"), "Demo", "owner")
    planning = ledger.capture("Demo", "owner", "c1", "Split the proxy package", kind="request")["id"]
    built = ledger.capture("Demo", "owner", "c2", "Move the library docs", kind="request")["id"]
    waiting = ledger.capture("Demo", "owner", "c3", "Sort the config loader", kind="request")["id"]
    merged = ledger.capture("Demo", "owner", "c4", "Rename the proxy module", kind="request")["id"]
    started = (datetime.now(timezone.utc) - timedelta(minutes=12, seconds=30)).isoformat()
    with closing(ledger._connect()) as db, db:
        db.execute("INSERT INTO agent_sessions(project,work_id,name,purpose,tool,state,started_at,updated_at) "
                   "VALUES ('Demo',?,'gf-1-plan','plan','claude','working',?,'t')", (planning, started))
        db.execute("INSERT INTO agent_sessions(project,work_id,name,purpose,tool,state,report,report_status,report_at,"
                   "started_at,updated_at) VALUES ('Demo',?,'gf-2-build','build','codex','closed',"
                   "'Moved the docs into one folder.','done',1762700000,'t','t')", (built,))
        # The merge comes after the report, so "Finished last" shows it first.
        db.execute("INSERT INTO events(project,work_id,actor,command,payload,created_at) VALUES ('Demo',?,'autopilot',"
                   "'transition',?,'2025-11-09T16:00:00+00:00')",
                   (merged, '{"reason":"Merged as https://github.com/example/project/pull/1054. Built by claude."}'))
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})

    floor = client.get("/api/floor").json()

    assert floor["stages"] == []  # the owner wrote no plan in Settings
    assert floor["working"] == [{"doing": "planning", "work_id": planning, "title": "Split the proxy package",
                                 "tool": "Claude", "working_for": "12 min"}]
    # The merge is newer than the report, so it comes first.
    assert [(f["doing"], f["work_id"], f["title"], f["note"], f["url"]) for f in floor["finished"]] == [
        ("merged", merged, "Rename the proxy module", "pull request #1054", "https://github.com/example/project/pull/1054"),
        ("building", built, "Move the library docs", "Moved the docs into one folder.", None)]
    assert (waiting, "Sort the config loader", "planning") in [(n["work_id"], n["title"], n["doing"]) for n in floor["next"]]
    # The report and the merge are older than one day, so the count of the last 24 hours is 0.
    assert floor["finished_day"] == 0 and floor["autopilot_on"] is False


