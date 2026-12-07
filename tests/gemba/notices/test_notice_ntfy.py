"""The notice job pings ntfy only for accounts with a phone in Settings, rechecks access first and holds every other notice on the board."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from gemba.measures import feeds
from gemba.notices import notices
from gemba.work import workflow_v2
import gemba.work.ledger as ledger_module
from gemba.accounts.access import password_hash
from gemba.agents.autopilot import Autopilot
from gemba.work.ledger import LedgerNotFound
from gemba.pages.settings_overview import when
from gemba.pages.web import create_app

ORIGIN = "https://board.example.test"

SCOPE = feeds.Scope("Demo", "example/project", "dev", 1, "example_project", "read-v1")


def set_clock(monkeypatch, at):
    """The board's clock, for the ledger and for the sender's back-off check."""
    stamp = at.isoformat(timespec="microseconds")
    monkeypatch.setattr(ledger_module, "_timestamp", lambda: stamp)
    monkeypatch.setattr(workflow_v2, "_timestamp", lambda: stamp)


@pytest.fixture
def ntfy(monkeypatch):
    """A local stand-in for ntfy. Each publish gets the next scripted reply: an HTTP status, or "hang" to answer too late."""
    replies, received = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            received.append({"path": self.path, "authorization": self.headers["Authorization"],
                             "title": self.headers["Title"], "body": body})
            reply = replies.pop(0)
            if reply == "hang":
                time.sleep(1)
                return
            answer = json.dumps({"id": f"msg{len(received)}"} if reply == 200 else {"error": "refused"}).encode()
            self.send_response(reply)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(notices, "TIMEOUT", 0.3)
    yield SimpleNamespace(url=url, replies=replies, received=received)
    server.shutdown()
    server.server_close()


def test_a_due_action_is_pinged_with_no_item_content(tmp_path, monkeypatch, ntfy, capsys):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Secret launch plan")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "riley", "Call the supplier", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    monkeypatch.setenv("GEMBA_V2_ORIGIN", ORIGIN)
    ntfy.replies.append(200)

    notices.main(["--send"])

    assert ntfy.received == [{"path": "/riley-actions", "authorization": "Bearer tk_fixturetoken", "title": None,
                              "body": f"You have a Gemba action; open the board\n{ORIGIN}"}]
    [notice] = app.state.workflow.notice_status("P", action)
    assert (notice["status"], notice["receipt"]) == ("sent", "msg1")
    assert "tk_fixturetoken" not in capsys.readouterr().out
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "riley", "password": "long test password"}, headers={"origin": ORIGIN})
    assert f"Sent to ntfy · {when(notice['last_at'])}" in client.get(f"/api/work/{work}").json()["actions"][0]["note"]
    assert f"Sent to ntfy · {when(notice['last_at'])}" in client.get("/api/work?view=actions").json()["actions"][0]["notice"]


def test_a_new_factory_alert_is_pinged_one_time_with_no_text_of_the_alert(tmp_path, monkeypatch, ntfy):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "owner")
    autopilot = Autopilot(app.state.ledger)
    autopilot.save_settings("P", "riley", "s1", True, 2)
    autopilot._open_alert("update/opencode", "Opencode needs an update by hand.")
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    monkeypatch.setenv("GEMBA_V2_ORIGIN", ORIGIN)
    ntfy.replies.extend([503, 200])

    notices.main(["--send"])  # ntfy refuses the first ping, so the next run tries again
    notices.main(["--send"])
    notices.main(["--send"])  # the ping is out: this run sends nothing

    assert [(ping["path"], ping["body"]) for ping in ntfy.received] == [
        ("/riley-actions", f"The Gemba factory has an alert; open the board\n{ORIGIN}")] * 2
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "riley", "password": "long test password"}, headers={"origin": ORIGIN})
    assert client.get("/api/shell").json()["alerts"] == 1
    [alert] = client.get("/api/alerts").json()["alerts"]
    assert (alert["text"], alert["closed"], alert["notice"]) == ("Opencode needs an update by hand.", None, "Sent to ntfy")


def test_a_second_run_sends_a_due_notice_only_once(tmp_path, monkeypatch, ntfy):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "riley", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    ntfy.replies.extend([200, 200])

    notices.main(["--send"])
    notices.main(["--send"])

    assert len(ntfy.received) == 1
    assert [n["status"] for n in app.state.workflow.notice_status("P", action)] == ["sent"]


def test_a_ping_refused_before_sending_is_retried_on_the_next_run_and_not_before(tmp_path, monkeypatch, ntfy):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "riley", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", f"http://127.0.0.1:{closed_port}", "riley-actions", "tk_fixturetoken")
    start = datetime.now(timezone.utc)

    set_clock(monkeypatch, start)
    notices.main(["--send"])
    assert [n["status"] for n in app.state.workflow.notice_status("P", action)] == ["reserved"]
    notices.set_phone(app.state.ledger, "P", "riley", "phone-moved", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    ntfy.replies.append(200)
    set_clock(monkeypatch, start + timedelta(minutes=1))
    notices.main(["--send"])
    assert ntfy.received == []
    set_clock(monkeypatch, start + timedelta(minutes=5))
    notices.main(["--send"])

    assert len(ntfy.received) == 1
    [notice] = app.state.workflow.notice_status("P", action)
    assert (notice["status"], notice["attempts"]) == ("sent", 2)
    # The work item shows when the ping was sent, how long ago and how many tries it took (B-90).
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "riley", "password": "long test password"}, headers={"origin": ORIGIN})
    assert (f"Sent to ntfy · {when(notice['last_at'])} · 0 min ago · 2 of 3 tries · Channel receipt {notice['receipt']}"
            in client.get(f"/api/work/{work}").json()["actions"][0]["note"])


def test_three_refusals_stop_the_retries_and_the_board_says_so(tmp_path, monkeypatch, ntfy):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "riley", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    ntfy.replies.extend([500, 403, 500, 200])
    start = datetime.now(timezone.utc)

    pings = []
    for minutes in (0, 5, 10, 20, 40):
        set_clock(monkeypatch, start + timedelta(minutes=minutes))
        notices.main(["--send"])
        pings.append(len(ntfy.received))

    # The wait grows: the second try on the next 5-minute run, the third only 15 minutes later, then none.
    assert pings == [1, 2, 2, 3, 3]
    [notice] = app.state.workflow.notice_status("P", action)
    assert notice["status"] == "refused"
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "riley", "password": "long test password"}, headers={"origin": ORIGIN})
    assert f"Notice not sent · ntfy refused 3 times · {when(notice['last_at'])}" in client.get("/api/work?view=actions").json()["actions"][0]["notice"]


def test_a_timeout_is_never_resent_and_reads_delivery_unknown(tmp_path, monkeypatch, ntfy):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "riley", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    ntfy.replies.extend(["hang", 200])

    notices.main(["--send"])
    notices.main(["--send"])

    assert len(ntfy.received) == 1
    [notice] = app.state.workflow.notice_status("P", action)
    assert notice["status"] == "unknown"
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "riley", "password": "long test password"}, headers={"origin": ORIGIN})
    assert f"Delivery unknown · {when(notice['last_at'])}" in client.get("/api/work?view=actions").json()["actions"][0]["notice"]


def test_a_recipient_revoked_after_a_refusal_gets_no_further_ping(tmp_path, monkeypatch, ntfy, capsys):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "riley", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    ntfy.replies.extend([500, 200])
    start = datetime.now(timezone.utc)
    set_clock(monkeypatch, start)
    notices.main(["--send"])

    app.state.access.revoke("riley", "P")
    set_clock(monkeypatch, start + timedelta(minutes=5))
    notices.main(["--send"])

    assert len(ntfy.received) == 1
    assert "recipient no longer qualifies" in capsys.readouterr().out
    assert [n["status"] for n in app.state.workflow.notice_status("P", action)] == ["reserved"]


def test_an_action_reassigned_after_the_reservation_gets_no_ping_to_its_old_owner(tmp_path, ntfy):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "riley", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    authorize = lambda *scope: True
    app.state.workflow.reserve_notice("P", "notice-sender", "reserve", action, recipient="riley", channel="ntfy",
                                      authorize=authorize, conditional=True)
    with closing(app.state.ledger._connect()) as db, db:
        db.execute("UPDATE actions SET owner='bob' WHERE project='P' AND id=?", (action,))

    with pytest.raises(LedgerNotFound, match="Notice unavailable"):
        app.state.workflow.ping_notice("P", action, "riley", run="r1", authorize=authorize,
                                       destination=notices.Ntfy(dict(server=ntfy.url, topic="riley-actions", token="tk_fixturetoken"), None))
    assert ntfy.received == []
    assert [n["status"] for n in app.state.workflow.notice_status("P", action)] == ["reserved"]


def test_an_account_without_an_ntfy_entry_is_held_and_shown_on_both_pages(tmp_path, monkeypatch, ntfy):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("bob", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "bob", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))

    notices.main(["--send"])

    assert ntfy.received == []
    [notice] = app.state.workflow.notice_status("P", action)
    assert (notice["recipient"], notice["status"]) == ("bob", "held")
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "bob", "password": "long test password"}, headers={"origin": ORIGIN})
    held = f"Notice held · no qualified delivery channel enabled · {when(notice['last_at'])}"
    assert held in client.get(f"/api/work/{work}").json()["actions"][0]["note"]
    assert held in client.get("/api/work?view=actions").json()["actions"][0]["notice"]


def test_a_second_run_does_not_duplicate_a_held_notice(tmp_path, monkeypatch, ntfy):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("bob", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "bob", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    notices.main(["--send"])
    first = app.state.workflow.notice_status("P", action)

    notices.main(["--send"])

    assert app.state.workflow.notice_status("P", action) == first
    assert [n["status"] for n in first] == ["held"]


def test_a_revoked_recipient_has_no_held_notice_shown_to_anyone(tmp_path, monkeypatch, ntfy):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("bob", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    app.state.access.enroll("alice", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "bob", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    app.state.access.revoke("bob", "P")

    notices.main(["--send"])

    assert [n["status"] for n in app.state.workflow.notice_status("P", action)] == ["suppressed"]
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "alice", "password": "long test password"}, headers={"origin": ORIGIN})
    assert "Notice held" not in client.get(f"/api/work/{work}").text
    assert "Notice held" not in client.get("/api/work?view=actions").text


def test_a_board_with_no_phone_holds_every_notice(tmp_path, monkeypatch, ntfy, capsys):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "riley", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))

    notices.main(["--send"])

    assert ntfy.received == []
    assert "Every notice held: no phone is set up" in capsys.readouterr().out
    assert [n["status"] for n in app.state.workflow.notice_status("P", action)] == ["held"]


def test_an_action_whose_assignee_has_no_ntfy_entry_pings_one_board_owner_once(tmp_path, monkeypatch, ntfy):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("bob", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "owner", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "bob", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    ntfy.replies.extend([200, 200])

    notices.main(["--send"])
    notices.main(["--send"])

    assert [r["path"] for r in ntfy.received] == ["/riley-actions"]
    assert [(n["recipient"], n["status"]) for n in app.state.workflow.notice_status("P", action)] == [("bob", "held"), ("riley", "sent")]
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": "riley", "password": "long test password"}, headers={"origin": ORIGIN})
    mine, = client.get("/api/work?view=actions").json()["actions"]
    assert mine["backup_for"] == "bob" and "Sent to ntfy" in mine["notice"]
    csrf = app.state.access.session(client.cookies["__Host-gemba_v2"])["csrf"]
    assert "Acknowledge notice" in [form["title"] for form in client.get(f"/api/work/{work}").json()["actions"][0]["forms"]]
    acked = client.post(f"/work/{work}/actions/{action}/acknowledge", data={"csrf": csrf, "key": "ack"},
                        headers={"origin": ORIGIN}, follow_redirects=False)
    assert acked.status_code == 303
    assert app.state.workflow.notice_status("P", action)[1]["ack"]
    assert app.state.ledger.list_actions("P", "bob")[0]["state"] == "open"


def test_a_board_owner_is_pinged_after_the_assignee_refused_three_times_and_retried_like_them(tmp_path, monkeypatch, ntfy):
    start = datetime(2026, 11, 6, 20, 0, tzinfo=timezone.utc)
    set_clock(monkeypatch, start)
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("bob", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "owner", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "bob", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    notices.set_phone(app.state.ledger, "P", "riley", "phone-bob", "bob", ntfy.url, "bob-actions", "tk_bobtoken")
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    ntfy.replies.extend([503, 503, 503, 503, 200])

    for minutes in (0, 5, 20, 25, 40):
        set_clock(monkeypatch, start + timedelta(minutes=minutes))
        notices.main(["--send"])

    assert [r["path"] for r in ntfy.received] == ["/bob-actions"] * 3 + ["/riley-actions"] * 2
    assert [(n["recipient"], n["status"]) for n in app.state.workflow.notice_status("P", action)] == [("bob", "refused"), ("riley", "sent")]


def test_an_owner_ping_unacknowledged_past_the_deadline_goes_once_to_the_backup(tmp_path, monkeypatch, ntfy):
    start = datetime(2026, 11, 6, 20, 0, tzinfo=timezone.utc)
    set_clock(monkeypatch, start)
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("bob", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "owner", int(time.time()) + 600)
    late = app.state.ledger.capture("P", "planner", "capture-late", "Blocked job")["id"]
    late_action = app.state.ledger.block("P", "steward", "block-late", late, 1, "bob", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    seen = app.state.ledger.capture("P", "planner", "capture-seen", "Other job")["id"]
    seen_action = app.state.ledger.block("P", "steward", "block-seen", seen, 1, "bob", "Check disk", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    notices.notice_escalation.record(app.state.ledger, "P", "maintainer", "deadline", backup=True, ack_minutes=30)
    notices.set_phone(app.state.ledger, "P", "riley", "phone-bob", "bob", ntfy.url, "bob-actions", "tk_bobtoken")
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    ntfy.replies.extend([200, 200, 200])

    notices.main(["--send"])
    set_clock(monkeypatch, start + timedelta(minutes=10))
    app.state.workflow.acknowledge("P", "bob", "ack-seen", seen_action, authorize=lambda *args: True)
    for minutes in (20, 35, 40):
        set_clock(monkeypatch, start + timedelta(minutes=minutes))
        notices.main(["--send"])

    # Both pings to bob at minute 0; only the unacknowledged one reaches the backup, once, after 30 minutes.
    assert [r["path"] for r in ntfy.received] == ["/bob-actions", "/bob-actions", "/riley-actions"]
    assert [(n["recipient"], n["status"]) for n in app.state.workflow.notice_status("P", late_action)] == [("bob", "sent"), ("riley", "sent")]
    assert [n["recipient"] for n in app.state.workflow.notice_status("P", seen_action)] == ["bob"]


def test_with_the_backup_ping_off_a_held_notice_stays_on_the_board(tmp_path, monkeypatch, ntfy):
    app = create_app(root=tmp_path / "board", project="P", origin=ORIGIN)
    app.state.access.enroll("bob", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    app.state.access.enroll("riley", password_hash("long test password"), "P", "owner", int(time.time()) + 600)
    work = app.state.ledger.capture("P", "planner", "capture", "Blocked job")["id"]
    action = app.state.ledger.block("P", "steward", "block", work, 1, "bob", "Check logs", "receipt", "2099-01-01T00:00:00Z")["action_id"]
    notices.notice_escalation.record(app.state.ledger, "P", "maintainer", "off", backup=False, ack_minutes=None)
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))

    notices.main(["--send"])

    assert ntfy.received == []
    assert [(n["recipient"], n["status"]) for n in app.state.workflow.notice_status("P", action)] == [("bob", "held")]


def test_a_critical_sonar_finding_goes_once_to_the_security_backlog_with_no_owner_action(tmp_path, monkeypatch, ntfy):
    # C-41: an individual critical finding goes straight to Security, the department named security in this project.
    app = create_app(root=tmp_path / "board", project="Demo", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "Demo", "owner", int(time.time()) + 600)
    app.state.workflow.register_project("Demo", "riley", "enroll", revision=1, steward="riley",
                                        repos=["example/project"], hosts=[])
    app.state.workflow.set_capacity("Demo", "riley", "security-department", "security", 1)
    already_open = [
        dict(id="AY-0", rule="python:S3776", severity="CRITICAL", status="OPEN", first_seen="2026-10-01T08:00:00+00:00"),
        dict(id="AY-1", rule="python:S1192", severity="MAJOR", status="OPEN", first_seen="2026-11-01T08:00:00+00:00")]
    # The first complete list the feed records only shows what was already open, so nothing in it is routed.
    cache = feeds.Snapshots(tmp_path)
    generation, _ = cache.begin(SCOPE, "sonar")
    cache.finish(SCOPE, "sonar", generation, dict(
        component="example_project", branch="dev", analysis_at="2026-11-05T09:30:00+00:00", findings=already_open))
    # In service the feed registry is a root-owned file; here it enrolls the Demo Sonar feed.
    monkeypatch.setattr(notices, "read_enrollment", lambda path, project, source: SCOPE)
    monkeypatch.setenv("GEMBA_V2_FEEDS", str(tmp_path))
    notices.set_phone(app.state.ledger, "P", "riley", "phone", "riley", ntfy.url, "riley-actions", "tk_fixturetoken")
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))
    monkeypatch.setenv("GEMBA_V2_ORIGIN", ORIGIN)

    notices.main(["--send"])
    assert app.state.ledger.list_work("Demo") == []

    generation, _ = cache.begin(SCOPE, "sonar")
    cache.finish(SCOPE, "sonar", generation, dict(
        component="example_project", branch="dev", analysis_at="2026-11-06T09:30:00+00:00", findings=[*already_open,
            dict(id="AY-2", rule="pythonsecurity:S2076", severity="CRITICAL", status="OPEN",
                 first_seen="2026-11-06T09:30:00+00:00")]))
    notices.main(["--send"])
    notices.main(["--send"])

    # Only the new critical finding gets a work item, and the second run duplicates nothing.
    [work] = app.state.ledger.list_work("Demo")
    assert (work["title"], work["source"], work["origin"], work["owner"], work["state"]) == (
        "Critical Sonar finding: pythonsecurity:S2076", "SonarCloud issue AY-2", "sonar/AY-2", "riley", "backlog")
    assert [(d["role"], d["backlog"]) for d in app.state.workflow.floor("Demo")] == [("security", [work["id"]])]
    # Nothing approved Ready, and the agents triage it: the owner gets no action and no ping.
    assert app.state.ledger.list_actions("Demo") == []
    assert ntfy.received == []


def test_a_critical_sonar_finding_waits_in_needs_triage_when_no_security_department_is_registered(tmp_path, monkeypatch):
    app = create_app(root=tmp_path / "board", project="Demo", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "Demo", "owner", int(time.time()) + 600)
    app.state.workflow.register_project("Demo", "riley", "enroll", revision=1, steward="riley",
                                        repos=["example/project"], hosts=[])
    cache = feeds.Snapshots(tmp_path)
    generation, _ = cache.begin(SCOPE, "sonar")
    cache.finish(SCOPE, "sonar", generation, dict(
        component="example_project", branch="dev", analysis_at="2026-11-05T09:30:00+00:00", findings=[]))
    generation, _ = cache.begin(SCOPE, "sonar")
    cache.finish(SCOPE, "sonar", generation, dict(
        component="example_project", branch="dev", analysis_at="2026-11-06T09:30:00+00:00", findings=[
            dict(id="AY-3", rule="python:S5332", severity="BLOCKER", status="OPEN", first_seen="2026-11-06T09:30:00+00:00")]))
    monkeypatch.setattr(notices, "read_enrollment", lambda path, project, source: SCOPE)
    monkeypatch.setenv("GEMBA_V2_FEEDS", str(tmp_path))
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))

    notices.main(["--send"])

    [work] = app.state.ledger.list_work("Demo")
    assert (work["title"], work["state"]) == ("Blocker Sonar finding: python:S5332", "needs_triage")
    assert work["detail"].endswith("No security department is registered in this project, so it waits in New requests.")


def test_the_critical_sonar_findings_of_one_rule_in_one_analysis_become_one_request(tmp_path, monkeypatch):
    # GF-573 to GF-577, 2026-12-05: one analysis found one rule broken in five places, and the board opened five
    # requests. Four plans then closed four of them as repeats. One rule needs one change, so it gets one request.
    app = create_app(root=tmp_path / "board", project="Demo", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "Demo", "owner", int(time.time()) + 600)
    app.state.workflow.register_project("Demo", "riley", "enroll", revision=1, steward="riley",
                                        repos=["example/project"], hosts=[])
    cache = feeds.Snapshots(tmp_path)
    generation, _ = cache.begin(SCOPE, "sonar")
    cache.finish(SCOPE, "sonar", generation, dict(
        component="example_project", branch="dev", analysis_at="2026-11-05T09:30:00+00:00", findings=[]))
    new = [dict(id=key, rule=rule, severity="CRITICAL", status="OPEN", first_seen="2026-11-06T09:30:00+00:00")
           for key, rule in [("AY-4", "python:S1192"), ("AY-5", "python:S1192"), ("AY-6", "python:S3776"),
                             ("AY-7", "python:S1192")]]
    generation, _ = cache.begin(SCOPE, "sonar")
    cache.finish(SCOPE, "sonar", generation, dict(
        component="example_project", branch="dev", analysis_at="2026-11-06T09:30:00+00:00", findings=new))
    monkeypatch.setattr(notices, "read_enrollment", lambda path, project, source: SCOPE)
    monkeypatch.setenv("GEMBA_V2_FEEDS", str(tmp_path))
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))

    notices.main(["--send"])
    notices.main(["--send"])

    # One request for each rule, and the second run captures none of the findings again.
    assert sorted((w["title"], w["source"], w["origin"]) for w in app.state.ledger.list_work("Demo")) == [
        ("Critical Sonar finding: python:S1192 (3 places)", "SonarCloud issues AY-4, AY-5, AY-7", "sonar/AY-4+AY-5+AY-7"),
        ("Critical Sonar finding: python:S3776", "SonarCloud issue AY-6", "sonar/AY-6")]


def test_the_critical_sonar_findings_of_one_rule_go_to_security_in_requests_with_keys_that_fit(tmp_path, monkeypatch):
    # Ten long issue keys of one rule do not fit one origin with "/security" added: the board makes two requests.
    app = create_app(root=tmp_path / "board", project="Demo", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "Demo", "owner", int(time.time()) + 600)
    app.state.workflow.register_project("Demo", "riley", "enroll", revision=1, steward="riley",
                                        repos=["example/project"], hosts=[])
    app.state.workflow.set_capacity("Demo", "riley", "security-department", "security", 1)
    cache = feeds.Snapshots(tmp_path)
    generation, _ = cache.begin(SCOPE, "sonar")
    cache.finish(SCOPE, "sonar", generation, dict(
        component="example_project", branch="dev", analysis_at="2026-11-05T09:30:00+00:00", findings=[]))
    keys = [f"AY-{n:021}" for n in range(10)]  # 24 characters each: ten of them make an origin of 255 characters
    generation, _ = cache.begin(SCOPE, "sonar")
    cache.finish(SCOPE, "sonar", generation, dict(
        component="example_project", branch="dev", analysis_at="2026-11-06T09:30:00+00:00", findings=[
            dict(id=key, rule="python:S1192", severity="CRITICAL", status="OPEN", first_seen="2026-11-06T09:30:00+00:00")
            for key in keys]))
    monkeypatch.setattr(notices, "read_enrollment", lambda path, project, source: SCOPE)
    monkeypatch.setenv("GEMBA_V2_FEEDS", str(tmp_path))
    monkeypatch.setenv("GEMBA_V2_DATA", str(tmp_path / "board"))

    notices.main(["--send"])

    work = app.state.ledger.list_work("Demo")
    assert sorted(w["origin"] for w in work) == ["sonar/" + "+".join(keys[:9]), "sonar/" + keys[9]]
    assert sorted(len(d["backlog"]) for d in app.state.workflow.floor("Demo")) == [2]


def test_a_complexity_rise_files_one_request_for_the_agents_and_no_owner_action(tmp_path, monkeypatch):
    # A rise out of the complexity control limits files work for the agents, once for each rise.
    app = create_app(root=tmp_path / "board", project="Demo", origin=ORIGIN)
    app.state.access.enroll("riley", password_hash("long test password"), "Demo", "owner", int(time.time()) + 600)
    app.state.workflow.register_project("Demo", "riley", "enroll", revision=1, steward="riley",
                                        repos=["example/project"], hosts=[])
    cache = feeds.Snapshots(tmp_path)
    # 12 days of 2,320 or 2,280 cyclomatic points in 10,000 lines, then two days near 2,500. Cognitive does not change.
    for day, cyclomatic in enumerate([2280 + 40 * (i % 2) for i in range(1, 13)] + [2500, 2510], 1):
        generation, _ = cache.begin(SCOPE, "sonar")
        cache.finish(SCOPE, "sonar", generation, dict(
            component="example_project", branch="dev", analysis_at=f"2026-10-{day:02}T09:30:00+00:00",
            metrics=dict(complexity=cyclomatic, cognitive_complexity=2000, ncloc=10000)))
        if day == 13:
            monkeypatch.setattr(notices, "read_enrollment", lambda path, project, source: SCOPE)
            notices.route_complexity_signals(tmp_path / "board" / "work.sqlite", None, str(tmp_path))
    notices.route_complexity_signals(tmp_path / "board" / "work.sqlite", None, str(tmp_path))

    # Both rising days belong to the rise that started on 2026-10-13, so there is one request.
    [work] = app.state.ledger.list_work("Demo")
    assert (work["title"], work["origin"], work["owner"], work["state"]) == (
        "Bring cyclomatic complexity back inside its control limits", "complexity/complexity/2026-10-13", "riley", "needs_triage")
    assert "Find the merged changes that raised it" in work["detail"] and "measures.LIMITS_RESTART" in work["detail"]
    # The autopilot plans it; the owner gets no action.
    assert app.state.ledger.list_actions("Demo") == []


def test_the_owner_sets_and_removes_a_phone_in_settings_and_the_page_never_shows_the_token(tmp_path, ntfy):
    app = create_app(root=tmp_path, project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    app.state.access.enroll("viewer", password_hash("long test password"), "P", "viewer", int(time.time()) + 600)
    owner, viewer = (TestClient(app, base_url=ORIGIN, follow_redirects=False) for _ in range(2))
    owner.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": ORIGIN})
    viewer.post("/login", data={"name": "viewer", "password": "long test password"}, headers={"origin": ORIGIN})
    phone = {"account": "owner", "server": ntfy.url, "topic": "owner-actions", "token": "tk_fixturetoken"}

    def send(client, action, **fields):
        csrf = client.get("/api/operations").json()["csrf"]
        return client.post(action, data={"csrf": csrf, "key": action, **fields}, headers={"origin": ORIGIN})

    assert send(viewer, "/operations/notices/set", **phone).status_code == 403
    assert send(owner, "/operations/notices/set", **{**phone, "server": "https://ntfy.sh/path"}).status_code == 400
    assert send(owner, "/operations/notices/set", **phone).status_code == 303

    page = owner.get("/api/operations")
    [part] = [part for part in page.json()["parts"] if part["id"] == "settings-phones"]
    assert part["tables"][0]["rows"] == [["owner", ntfy.url, "owner-actions"]]
    assert "tk_fixturetoken" not in page.text
    with closing(app.state.ledger._connect()) as db:
        assert notices.ntfy_accounts(db)[0]["owner"]["token"] == "tk_fixturetoken"
        assert not db.execute("SELECT 1 FROM events WHERE payload LIKE '%tk_fixturetoken%'").fetchone()
    [viewer_part] = [part for part in viewer.get("/api/operations").json()["parts"] if part["id"] == "settings-phones"]
    assert viewer_part["tables"][0]["rows"] == [] and viewer_part["forms"] == []

    assert send(owner, "/operations/notices/remove", account="owner").status_code == 303
    with closing(app.state.ledger._connect()) as db:
        assert notices.ntfy_accounts(db) == ({}, "no phone is set up")
