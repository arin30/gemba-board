"""Intake through the board and the admin command: receipts that link to their source, upstream issues, RFCs and
pull requests and service submissions. A synthetic board; no network and no real data."""
import json
import sys
import time

import pytest
from starlette.testclient import TestClient

from gemba.accounts.access import password_hash
from gemba.pages.web import COOKIE, create_app

ORIGIN = "https://board.example.test"
PASSWORD = "synthetic intake password"


@pytest.fixture
def board(tmp_path):
    app = create_app(root=tmp_path/"state", project="Demo", origin=ORIGIN)
    app.state.workflow.register_project("Demo", "owner", "enroll", revision=1, steward="owner",
                                        repos=["example/project"], hosts=[])
    stored = password_hash(PASSWORD)
    for name, role in (("owner", "owner"), ("mia", "maintainer"), ("vic", "viewer")):
        app.state.access.enroll(name, stored, "Demo", role, int(time.time())+600)
    return app


def signed_in(app, name):
    """A client signed in as `name`, and a post function that sends that session's form token."""
    client = TestClient(app, base_url=ORIGIN)
    assert client.post("/login", data={"name": name, "password": PASSWORD}, headers={"Origin": ORIGIN}).status_code == 200
    csrf = app.state.access.session(client.cookies[COOKIE])["csrf"]

    def post(path, **fields):
        return client.post(path, data={"csrf": csrf, **fields}, headers={"Origin": ORIGIN}, follow_redirects=False)
    return client, post


def test_a_request_from_the_form_needs_its_planned_days_and_a_to_do_does_not(board):
    client, post = signed_in(board, "owner")

    no_days = post("/work", key="c1", kind="request", title="Fix tokenizer crash")
    wrong_order = post("/work", key="c2", kind="request", title="Fix tokenizer crash", start="2026-12-10", target="2026-12-08")
    request = post("/work", key="c3", kind="request", title="Fix tokenizer crash", start="2026-12-08", target="2026-12-10")
    todo = post("/work", key="c4", kind="todo", title="Call the supplier")

    assert (no_days.status_code, wrong_order.status_code) == (400, 400)
    assert todo.status_code == 303
    # The refused posts made no request: the saved request is the only one, with the days of its author.
    ledger = board.state.ledger
    work_id = int(request.headers["location"].removeprefix("/work/"))
    assert [w["id"] for w in ledger.list_work("Demo") if w["kind"] == "request"] == [work_id]
    assert ledger.work_dates("Demo") == {work_id: {"start": "2026-12-08", "target": "2026-12-10", "version": 1}}
    assert ledger.scheduled_by("Demo") == {work_id: "owner"}


def test_a_capture_receipt_names_its_source_and_links_to_it(board):
    client, post = signed_in(board, "owner")

    captured = post("/work", key="c1", kind="request",start="2026-12-08",target="2026-12-10",title="Fix tokenizer crash").headers["location"]

    def source(item):
        return [(row["text"], row["href"]) for row in client.get("/api"+item).json()["facts"][0]["rows"]
                if row["label"] == "Source"]
    assert source(captured) == [("board", captured)]


def test_an_upstream_issue_rfc_or_pull_request_enters_triage_by_its_link(board):
    client, post = signed_in(board, "mia")
    link = "https://github.com/example/project/issues/12"
    assert client.get("/api/work?view=triage").json()["can_add"]  # the page then has the form for a GitHub link

    rfc = post("/work/upstream", key="u1", kind="rfc", link=link, start="2026-12-08", target="2026-12-10", title="RFC: streaming tokenizer")
    again = post("/work/upstream", key="u2", kind="rfc", link=link, start="2026-12-08", target="2026-12-10", title="The same RFC again")

    # The same link returns the same receipt. The item keeps its public ID, and its review stays upstream.
    assert rfc.status_code == 303 and again.headers["location"] == rfc.headers["location"]
    record = client.get("/api"+rfc.headers["location"]).json()["facts"][0]["rows"]
    assert {"label": "Source", "text": "upstream RFC example/project#12", "href": link, "block": False} in record
    row, = client.get("/api/work?view=triage").json()["work"]
    assert (row["title"], row["upstream"], row["upstream_href"]) == ("RFC: streaming tokenizer", "RFC example/project#12", link)
    # Only a link of the chosen kind, in a repository enrolled in this project, enters private intake.
    refused = {"issue": "https://github.com/someone/else/issues/3",
               "pull": "https://github.com/example/project/issues/4",
               "rfc": "https://example.com/example/project/issues/5"}
    for kind, other in refused.items():
        assert post("/work/upstream", key="no-"+kind, kind=kind, link=other, start="2026-12-08", target="2026-12-10", title="Refused").status_code == 422
    assert [w["title"] for w in board.state.ledger.list_work("Demo")] == ["RFC: streaming tokenizer"]
    viewer, viewer_post = signed_in(board, "vic")
    assert viewer_post("/work/upstream", key="v", kind="issue", link=link, start="2026-12-08", target="2026-12-10", title="Viewer").status_code == 403


def test_a_contributors_pull_request_stays_visible_without_a_factory_assignment(board):
    client, post = signed_in(board, "mia")
    link = "https://github.com/example/project/pull/40"

    item = post("/work/upstream", key="pr", kind="pull", link=link, start="2026-12-08", target="2026-12-10", title="Faster tokenizer").headers["location"]

    [receipt] = [row["text"] for row in client.get("/api"+item).json()["facts"][0]["rows"] if row["label"] == "Receipt"]
    assert receipt.endswith("The pull request stays under review upstream and needs no factory assignment")
    row, = client.get("/api/work?view=triage").json()["work"]
    assert (row["upstream"], row["upstream_href"]) == ("pull request example/project#40", link)
    assert board.state.ledger.get_work("Demo", int(item.split("/")[-1]))["state"] == "needs_triage"
    assert board.state.ledger.list_actions("Demo") == []  # nobody was assigned anything to keep it visible


def test_a_service_submits_a_request_with_the_admin_command(board, tmp_path, monkeypatch, capsys):
    from gemba.accounts import manage
    command = ["gemba-admin", "submit", "--data-root", str(tmp_path/"state"), "--project", "Demo",
               "--name", "mia", "--source", "qa", "--key", "nightly-2026-11-07", "--title", "Nightly suite failed",
               "--link", "https://ci.example.test/runs/7"]

    monkeypatch.setattr(sys, "argv", command)
    manage.main()
    first = json.loads(capsys.readouterr().out)
    manage.main()
    again = json.loads(capsys.readouterr().out)

    assert first == again == {"id": first["id"], "destination": "Work → New requests", "owner": "mia",
                              "next_step": "A steward decides on the request", "source": "qa",
                              "source_link": "https://ci.example.test/runs/7"}
    client, _ = signed_in(board, "owner")
    assert [w["title"] for w in client.get("/api/work?view=triage").json()["work"]] == ["Nightly suite failed"]
    # A viewer cannot submit work, and only a known service is a source.
    monkeypatch.setattr(sys, "argv", [*command[:6], "vic", *command[7:]])
    with pytest.raises(SystemExit):
        manage.main()
    monkeypatch.setattr(sys, "argv", [*command[:8], "chat", *command[9:]])
    with pytest.raises(SystemExit):
        manage.main()


def test_triage_routes_a_request_to_a_department_backlog_shown_on_the_floor(board):
    board.state.workflow.set_capacity("Demo", "owner", "docs-department", "docs", 1)
    client, post = signed_in(board, "mia")
    item = post("/work", key="r1", kind="request",start="2026-12-08",target="2026-12-10",title="Document the tokenizer").headers["location"]
    number = int(item.split("/")[-1])
    choices = {field["name"]: field["options"] for field in client.get("/api"+item).json()["decide"]["fields"]}
    assert {"value": "backlog", "label": "Waiting · in the list of its department"} in choices["state"]
    assert choices["department"] == [{"value": "docs", "label": "docs"}]

    unknown = post(f"{item}/triage", key="t0", version="1", state="backlog", department="legal")
    routed = post(f"{item}/triage", key="t1", version="1", state="backlog", department="docs")

    assert unknown.status_code == 409
    assert routed.status_code == 303
    assert board.state.ledger.get_work("Demo", number)["state"] == "backlog"
    backlog = {d["role"]: d["backlog"] for d in client.get("/api/floor").json()["floor"]}
    assert backlog["docs"] == [number]
    # It leaves the backlog the way it came: a steward returns it to triage.
    assert post(f"{item}/triage", key="t2", version="2", state="needs_triage").status_code == 303
    assert board.state.workflow.floor("Demo")[0]["backlog"] == []


def test_a_department_closes_routine_work_against_its_agreed_criteria(board):
    board.state.workflow.set_capacity("Demo", "owner", "docs-department", "docs", 1)
    client, post = signed_in(board, "mia")
    item = post("/work", key="r1", kind="request",start="2026-12-08",target="2026-12-10",title="Update the install guide").headers["location"]
    number = int(item.split("/")[-1])
    assert post(f"{item}/triage", key="t1", version="1", state="backlog", department="docs").status_code == 303
    [route] = [form for form in client.get("/api"+item).json()["forms"] if form["title"] == "Plan or route work"]
    [decision] = [field for field in route["fields"] if field["name"] == "state"]
    assert {"value": "done", "label": "Completed · criteria met"} in decision["options"]

    unchecked = post(f"{item}/triage", key="t2", version="2", state="done")
    closed = post(f"{item}/triage", key="t3", version="2", state="done", acceptance="The guide names the new flag")

    assert unchecked.status_code == 400
    assert closed.status_code == 303
    work = board.state.ledger.get_work("Demo", number)
    assert (work["state"], work["acceptance"]) == ("done", "The guide names the new flag")


def test_a_department_opens_linked_engineering_work_and_keeps_its_case(board):
    board.state.workflow.set_capacity("Demo", "owner", "support-department", "support", 1)
    client, post = signed_in(board, "mia")
    case = post("/work", key="c1", kind="request",start="2026-12-08",target="2026-12-10",title="Customer export fails").headers["location"]
    case_number = int(case.split("/")[-1])
    assert post(f"{case}/triage", key="t1", version="1", state="backlog", department="support").status_code == 303

    opened = post(f"{case}/linked", key="l1", title="Fix the CSV export", detail="One customer sees it")
    again = post(f"{case}/linked", key="l2", title="Fix the CSV export again")

    assert opened.status_code == 303 and again.headers["location"] == opened.headers["location"]
    linked = opened.headers["location"]
    record = client.get("/api"+linked).json()["facts"][0]["rows"]
    assert {"label": "Source", "text": "department case", "href": case, "block": False} in record
    assert board.state.ledger.get_work("Demo", int(linked.split("/")[-1]))["state"] == "needs_triage"
    # Support keeps its case, and the case links to the Engineering work.
    kept = board.state.ledger.get_work("Demo", case_number)
    assert (kept["state"], kept["owner"]) == ("backlog", "mia")
    record = client.get("/api"+case).json()["facts"][0]["rows"]
    assert [row["href"] for row in record if row["label"] == "Linked Engineering work"] == [linked]


def test_an_exception_reaches_the_owner_through_planning_or_directly(board):
    board.state.workflow.register_project("Demo", "owner", "enroll-2", revision=2, steward="mia",
                                          repos=["example/project"], hosts=[])
    board.state.workflow.set_capacity("Demo", "owner", "support-department", "support", 1)
    client, post = signed_in(board, "mia")
    case = post("/work", key="c1", kind="request",start="2026-12-08",target="2026-12-10",title="Customer asks for a refund").headers["location"]
    number = int(case.split("/")[-1])
    assert post(f"{case}/triage", key="t1", version="1", state="backlog", department="support").status_code == 303

    # By default an exception goes to Planning: its steward, mia, brings it to the owner.
    assert post(f"{case}/exception", key="e1", kind="customer", note="Refund outside the window").status_code == 303
    assert post(f"{case}/exception", key="e2", kind="policy", note="A second one").status_code == 409
    [planning] = board.state.ledger.list_actions("Demo", "mia")
    assert (planning["kind"], planning["body"]) == ("exception", "Bring this customer exception to the owner: "
                                                                 "Refund outside the window")
    done = post(f"{case}/actions/{planning['id']}/complete", key="d1", version="1", evidence="Owner: refund it")
    assert done.status_code == 303

    # The owner chooses direct escalation in Operations settings; the next exception comes straight to them.
    owner, owner_post = signed_in(board, "owner")
    assert owner_post("/operations/escalation", key="s1", route="direct").status_code == 303
    assert "Directly to owner" in owner.get("/api/operations").text
    assert post(f"{case}/exception", key="e3", kind="priority", note="Move it ahead of the release").status_code == 303
    [direct] = board.state.ledger.list_actions("Demo", "owner")
    assert direct["body"] == "Decide the priority exception: Move it ahead of the release"
    assert board.state.ledger.get_work("Demo", number)["state"] == "backlog"
    # Only an owner sets the route.
    assert post("/operations/escalation", key="s2", route="planning").status_code == 403
