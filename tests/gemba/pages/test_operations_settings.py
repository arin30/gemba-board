"""The Operations page: its settings sections, on a fresh synthetic board."""
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from starlette.testclient import TestClient

from gemba.work import escalation
from gemba.pages import settings_overview
from gemba.agents import usage_limit
from gemba.accounts.access import password_hash
from gemba.agents.autopilot import Autopilot
from gemba.pages.web import COOKIE, create_app

ORIGIN = "https://board.example.test"
HEADERS = {"origin": ORIGIN}
PASSWORD = "synthetic login for settings tests"


def saved_usage_limit(app):
    """The usage ceiling and its warning that the board has in force."""
    with closing(app.state.ledger._connect()) as db:
        return usage_limit.usage_ceiling(db), usage_limit.usage_warning(db)


def test_the_address_settings_opens_the_settings_page(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)

    moved = owner.get("/settings", follow_redirects=False)
    assert moved.status_code == 303 and moved.headers["location"] == "/operations"


def test_owner_changes_the_size_of_a_department_while_the_factory_runs(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)
    app.state.workflow.register_project("Widget", "owner", "register", revision=1, steward="owner",
                                        repos=["org/widget"], hosts=[])
    csrf = app.state.access.session(owner.cookies[COOKIE])["csrf"]

    saved = owner.post("/operations/department", data={"csrf": csrf, "key": "size-1", "role": "engineering", "slots": "3"},
                       headers=HEADERS)

    assert saved.status_code == 200
    assert saved.json() == {"role": "engineering", "size": 3}
    engineering = owner.get("/api/departments").json()["departments"][1]
    assert (engineering["role"], engineering["slots"], engineering["approved"]) == ("engineering", 3, 3)


def test_drain_asks_for_confirmation_before_it_changes_anything(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)
    app.state.workflow.register_project("Widget", "owner", "register", revision=1, steward="owner",
                                        repos=["org/widget"], hosts=[])
    app.state.workflow.set_capacity("Widget", "owner", "capacity", "engineer", 2)
    app.state.workflow.enroll_agent("Widget", "owner", "enroll", "maker", role="engineer", provider="fixture",
                                    account="acct-1", session="session-1", sponsor="owner")
    csrf = app.state.access.session(owner.cookies[COOKIE])["csrf"]

    asked = owner.post("/operations/drain", data={"csrf": csrf, "key": "drain", "agent": "maker"}, headers=HEADERS)
    assert asked.status_code == 428
    assert asked.json()["confirm"] == "Take the agent out of service"
    assert app.state.workflow.roster("Widget")[0]["state"] == "enrolled"
    confirmed = owner.post("/operations/drain", data={"csrf": csrf, "key": "drain", "agent": "maker", "confirm": "yes"},
                           headers=HEADERS, follow_redirects=False)
    assert confirmed.status_code == 303
    assert app.state.workflow.roster("Widget")[0]["state"] == "drained"


def test_a_maintainer_drains_agents_only_in_a_department_the_owner_delegated(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    app.state.access.enroll("mia", password_hash(PASSWORD), "Widget", "maintainer", int(time.time()) + 600)
    app.state.access.enroll("member", password_hash(PASSWORD), "Widget", "member", int(time.time()) + 600)
    app.state.access.delegate("mia", "Widget", "engineer", int(time.time()) + 600, "Launch week")
    app.state.workflow.register_project("Widget", "owner", "register", revision=1, steward="owner",
                                        repos=["org/widget"], hosts=[])
    app.state.workflow.set_capacity("Widget", "owner", "engineers", "engineer", 2)
    app.state.workflow.set_capacity("Widget", "owner", "reviewers", "reviewer", 1)
    app.state.workflow.enroll_agent("Widget", "owner", "enroll-maker", "maker", role="engineer", provider="fixture",
                                    account="acct-1", session="session-1", sponsor="owner")
    app.state.workflow.enroll_agent("Widget", "owner", "enroll-checker", "checker", role="reviewer", provider="fixture",
                                    account="acct-2", session="session-2", sponsor="owner")
    mia = TestClient(app, base_url=ORIGIN)
    mia.post("/login", data={"name": "mia", "password": PASSWORD}, headers=HEADERS)
    csrf = app.state.access.session(mia.cookies[COOKIE])["csrf"]

    # Mia's drain form lists only the engineer, the department delegated to her.
    page = mia.get("/api/operations").text
    assert '{"value":"maker","label":"maker"}' in page and '{"value":"checker","label":"checker"}' not in page

    refused = mia.post("/operations/drain", data={"csrf": csrf, "key": "drain-checker", "agent": "checker",
                                                  "confirm": "yes"}, headers=HEADERS)
    assert refused.status_code == 409
    assert "No department delegation covers this agent" in refused.text
    drained = mia.post("/operations/drain", data={"csrf": csrf, "key": "drain-maker", "agent": "maker", "confirm": "yes"},
                       headers=HEADERS, follow_redirects=False)
    assert drained.status_code == 303
    assert {a["agent"]: a["state"] for a in app.state.workflow.roster("Widget")} == {"checker": "enrolled",
                                                                                      "maker": "drained"}
    # A drained agent is not offered again.
    assert '{"value":"maker","label":"maker"}' not in mia.get("/api/operations").text

    member = TestClient(app, base_url=ORIGIN)
    member.post("/login", data={"name": "member", "password": PASSWORD}, headers=HEADERS)
    assert '"action":"/operations/drain"' not in member.get("/api/operations").text
    member_csrf = app.state.access.session(member.cookies[COOKIE])["csrf"]
    assert member.post("/operations/drain", data={"csrf": member_csrf, "key": "member-drain", "agent": "checker",
                                                  "confirm": "yes"}, headers=HEADERS).status_code == 403


def test_settings_histories_show_not_recorded_for_a_field_an_event_lacks():
    # Any recorded field may be renamed or dropped in a later release. Each history must still build.
    event = {"actor": "owner", "created_at": "2026-11-06T20:15:03.123456+00:00", "payload": {}}
    departments = settings_overview.departments([], [event], [])

    assert departments["history"][0]["slots"] == "Not recorded"


def test_a_maintainer_sets_the_size_of_a_department(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("maintainer", password_hash(PASSWORD), "Widget", "maintainer", int(time.time()) + 600)
    maintainer = TestClient(app, base_url=ORIGIN)
    maintainer.post("/login", data={"name": "maintainer", "password": PASSWORD}, headers=HEADERS)
    app.state.workflow.register_project("Widget", "owner", "register", revision=1, steward="owner",
                                        repos=["org/widget"], hosts=[])
    csrf = app.state.access.session(maintainer.cookies[COOKIE])["csrf"]

    # The maintainer changes the size of a department.
    wip = maintainer.post("/operations/department", data={"csrf": csrf, "key": "wip", "role": "engineering", "slots": "3"},
                          headers=HEADERS)
    assert wip.status_code == 200
    assert [(d["role"], d["slots"]) for d in app.state.workflow.floor("Widget")] == [("engineering", 3)]


def test_the_owner_sets_the_usage_ceiling_and_a_member_reads_it(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    app.state.access.enroll("member", password_hash(PASSWORD), "Widget", "member", int(time.time()) + 600)
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)
    member = TestClient(app, base_url=ORIGIN)
    member.post("/login", data={"name": "member", "password": PASSWORD}, headers=HEADERS)
    owner_csrf = app.state.access.session(owner.cookies[COOKIE])["csrf"]
    csrf = app.state.access.session(member.cookies[COOKIE])["csrf"]

    # Owner-delegated: the factory uses at most 90% of a usage window by default.
    # Like every other setting, each shows its value, default, expiry, last change and who can change it.
    page = member.get("/api/operations").text
    assert ('["Usage ceiling","90% of a provider account\'s usage window","90%","No expiry",'
            '"No recorded change","Workspace owner"]') in page
    assert ('["Usage warning","80%","80%","No expiry",'
            '"No recorded change","Workspace owner"]') in page
    assert '"action":"/operations/usage-ceiling"' not in page

    # Out of range, the owner sees why beside the form and keeps what was typed.
    refused = owner.post("/operations/usage-ceiling", data={"csrf": owner_csrf, "key": "too-high", "percent": "101", "warning": "80"},
                         headers=HEADERS)
    assert refused.status_code == 400
    assert refused.json() == {"detail": 'The usage ceiling is 1 to 100 percent'}

    # The warning sits below the ceiling.
    refused = owner.post("/operations/usage-ceiling", data={"csrf": owner_csrf, "key": "warn-high", "percent": "80", "warning": "80"},
                         headers=HEADERS)
    assert refused.status_code == 400
    assert refused.json() == {"detail": 'The warning, 80%, must be below the ceiling'}

    saved = owner.post("/operations/usage-ceiling", data={"csrf": owner_csrf, "key": "eighty", "percent": "80", "warning": "70"},
                       headers=HEADERS, follow_redirects=False)
    assert saved.status_code == 303
    assert saved_usage_limit(app) == (80, 70)
    page = member.get("/api/operations").text
    assert '["Usage ceiling","80% of a provider account\'s usage window","90%","No expiry","owner, ' in page
    assert '["Usage warning","70%","80%","No expiry","owner, ' in page
    assert '"owner","Usage ceiling 80%, warning 70%"]' in page  # in the Admissions history

    # The ceiling stays the owner's.
    refused = member.post("/operations/usage-ceiling", data={"csrf": csrf, "key": "member", "percent": "100", "warning": "90"},
                          headers=HEADERS)
    assert refused.status_code == 403
    assert saved_usage_limit(app) == (80, 70)

    # The receipt's Undo sends both defaults back through the same form, and both come back (gate finding AF-133).
    undo = owner.get("/api" + saved.headers["location"]).json()["undo"]
    assert {field["name"]: field["value"] for field in undo["fields"]} == {"percent": "90", "warning": "80"}
    assert undo["buttons"][0]["label"] == "Undo · back to usage ceiling (percent) 90; usage warning (percent) 80"
    undone = owner.post("/operations/usage-ceiling", data={"csrf": owner_csrf, "key": "eighty-undo", "percent": "90", "warning": "80"},
                        headers=HEADERS, follow_redirects=False)
    assert undone.status_code == 303
    assert saved_usage_limit(app) == (90, 80)


def test_usage_shows_the_tokens_that_the_autopilot_counted(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)
    today = datetime.now(timezone.utc).date()
    iso = lambda back: (today - timedelta(days=back)).isoformat()
    # This stands in for the count that the autopilot reads from the agent host; test_autopilot has the flow.
    Autopilot(app.state.ledger)._record_tokens({"claude": {iso(2): 3_000_000, iso(1): 1_000_000, iso(0): 500_000},
                                                "codex": {iso(1): 2_000_000}, "agy": None})

    page = owner.get("/api/measures/usage").json()

    assert page["headline"] == "The agent tools used 6.5M tokens in the last 7 days."
    assert [(n["label"], n["value"]) for n in page["numbers"]] == [("Tokens, last 7 days", "6.5M"), ("Tokens, last 14 days", "6.5M")]
    # Today is not complete, so its point says so.
    day = lambda back: (today - timedelta(days=back)).strftime("%Y %b %-d")
    assert [(chart["title"], chart["unit"]) for chart in page["charts"]] == [("Tokens per day", "million tokens")]
    assert [(p["when"], p["value"]) for p in page["charts"][0]["points"]] == [(day(2), 3), (day(1), 3), (day(0), 0.5)]
    by_tool = next(group for group in page["bars"] if group["title"] == "Tokens by tool, last 7 days")
    assert [(b["name"], b["text"]) for b in by_tool["bars"]] == [("Claude", "4.5M tokens"), ("Codex", "2.0M tokens")]


def test_usage_without_readings_draws_no_daily_chart_and_says_why(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)

    page = owner.get("/api/measures/usage").json()
    assert (page["headline"], page["tone"]) == ("No usage reading yet.", "plain")
    assert [(chart["points"], chart["empty"]) for chart in page["charts"]] == [
        ([], "The tokens of each day appear here after the first count.")]


def test_a_size_for_an_unknown_department_or_out_of_range_is_refused_with_the_reason(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)
    app.state.workflow.register_project("Widget", "owner", "register", revision=1, steward="owner",
                                        repos=["org/widget"], hosts=[])
    # "engineer" is a department of enrolled agents. The Departments page changes only the departments of the autopilot.
    app.state.workflow.set_capacity("Widget", "owner", "capacity", "engineer", 2)
    csrf = app.state.access.session(owner.cookies[COOKIE])["csrf"]

    unknown = owner.post("/operations/department", data={"csrf": csrf, "key": "typo", "role": "engineer", "slots": "4"},
                         headers=HEADERS)
    assert (unknown.status_code, unknown.json()["detail"]) == (400, "Choose a department of the factory.")

    words = owner.post("/operations/department", data={"csrf": csrf, "key": "words", "role": "engineering", "slots": "two"},
                       headers=HEADERS)
    assert (words.status_code, words.json()["detail"]) == (400, "Enter a whole number.")

    huge = owner.post("/operations/department", data={"csrf": csrf, "key": "huge", "role": "engineering",
                                                      "slots": "99999999999999999999"}, headers=HEADERS)
    assert (huge.status_code, huge.json()["detail"]) == (400, "Choose a size from 0 to 1000.")

    assert [(d["role"], d["slots"]) for d in app.state.workflow.floor("Widget")] == [("engineer", 2)]


def test_a_maintainer_sets_notification_escalation_and_a_member_only_reads_it(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("maintainer", password_hash(PASSWORD), "Widget", "maintainer", int(time.time()) + 600)
    app.state.access.enroll("member", password_hash(PASSWORD), "Widget", "member", int(time.time()) + 600)
    maintainer = TestClient(app, base_url=ORIGIN)
    maintainer.post("/login", data={"name": "maintainer", "password": PASSWORD}, headers=HEADERS)
    member = TestClient(app, base_url=ORIGIN)
    member.post("/login", data={"name": "member", "password": PASSWORD}, headers=HEADERS)
    csrf = app.state.access.session(maintainer.cookies[COOKIE])["csrf"]
    member_csrf = app.state.access.session(member.cookies[COOKIE])["csrf"]

    # Until a maintainer changes them, a backup is pinged only when the owner's ping fails.
    page = member.get("/api/operations").text
    assert '"id":"settings-notices","title":"Notices","now":"Backup ping on"' in page
    assert ('"Acknowledgement deadline","None: a backup is pinged only if the first ping fails",'
            '"None: a backup is pinged only if the first ping fails","No expiry","No recorded change"') in page

    refused = maintainer.post("/operations/notices", data={"csrf": csrf, "key": "no-backup", "backup": "off",
                                                           "ack_minutes": "30"}, headers=HEADERS)
    assert refused.status_code == 400
    assert refused.json() == {"detail": 'An acknowledgement deadline pings the backup owner, so it needs backup escalation on.'}

    saved = maintainer.post("/operations/notices", data={"csrf": csrf, "key": "deadline", "backup": "on",
                                                         "ack_minutes": "30"},
                            headers=HEADERS, follow_redirects=False)
    assert saved.status_code == 303
    assert saved.headers["location"] == "/operations?saved=notices#settings-notices"

    seen = member.get("/api/operations").text
    assert '"Backup ping on, deadline 30 minutes"' in seen
    assert '"Acknowledgement deadline","30 minutes without an acknowledgement"' in seen
    assert '"maintainer","On","30"' in seen.split("Notices history", 1)[1]
    assert '"action":"/operations/notices"' not in seen
    member_try = member.post("/operations/notices", data={"csrf": member_csrf, "key": "member", "backup": "off",
                                                          "ack_minutes": ""}, headers=HEADERS)
    assert member_try.status_code == 403
    assert "Backup ping on, deadline 30 minutes" in maintainer.get("/api/operations").text

    # The receipt's Undo sends the defaults back through the same form, and they come back.
    undo = maintainer.get("/api" + saved.headers["location"]).json()["undo"]
    assert {field["name"]: field["value"] for field in undo["fields"]} == {"backup": "on", "ack_minutes": ""}
    assert undo["buttons"][0]["label"] == "Undo · back to acknowledgement deadline (minutes) off"
    undone = maintainer.post("/operations/notices", data={"csrf": csrf, "key": "deadline-undo", "backup": "on",
                                                          "ack_minutes": ""},
                             headers=HEADERS, follow_redirects=False)
    assert undone.status_code == 303
    assert '"title":"Notices","now":"Backup ping on"' in member.get("/api/operations").text


def test_the_receipt_of_a_setting_change_offers_its_maker_an_undo_back_to_the_recorded_value(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("maintainer", password_hash(PASSWORD), "Widget", "maintainer", int(time.time()) + 600)
    app.state.access.enroll("member", password_hash(PASSWORD), "Widget", "member", int(time.time()) + 600)
    maintainer = TestClient(app, base_url=ORIGIN)
    maintainer.post("/login", data={"name": "maintainer", "password": PASSWORD}, headers=HEADERS)
    member = TestClient(app, base_url=ORIGIN)
    member.post("/login", data={"name": "member", "password": PASSWORD}, headers=HEADERS)
    csrf = app.state.access.session(maintainer.cookies[COOKIE])["csrf"]
    member_csrf = app.state.access.session(member.cookies[COOKIE])["csrf"]

    # The first change undoes back to the default of no deadline; the next one back to the value it replaced.
    first = maintainer.post("/operations/notices", data={"csrf": csrf, "key": "first", "backup": "on", "ack_minutes": "30"},
                            headers=HEADERS, follow_redirects=False)
    undo = maintainer.get("/api" + first.headers["location"]).json()["undo"]
    assert undo["buttons"][0]["label"] == "Undo · back to acknowledgement deadline (minutes) off"
    second = maintainer.post("/operations/notices", data={"csrf": csrf, "key": "second", "backup": "on", "ack_minutes": "45"},
                             headers=HEADERS, follow_redirects=False)
    receipt = maintainer.get("/api" + second.headers["location"]).json()
    assert receipt["saved"] == "notification and escalation settings"
    assert receipt["undo"]["action"] == "/operations/notices"
    assert {field["name"]: field["value"] for field in receipt["undo"]["fields"]} == {"backup": "on", "ack_minutes": "30"}
    assert receipt["undo"]["buttons"][0]["label"] == "Undo · back to acknowledgement deadline (minutes) 30"

    # Nobody else is offered the Undo, and a member cannot apply it by posting the same form.
    assert member.get("/api" + second.headers["location"]).json()["undo"] is None
    refused = member.post("/operations/notices", data={"csrf": member_csrf, "key": "member-undo", "backup": "on",
                                                       "ack_minutes": "30"}, headers=HEADERS)
    assert refused.status_code == 403

    undone = maintainer.post("/operations/notices", data={"csrf": csrf, "key": "second-undo", "backup": "on",
                                                          "ack_minutes": "30"}, headers=HEADERS, follow_redirects=False)
    assert undone.status_code == 303
    assert '"Acknowledgement deadline","30 minutes without an acknowledgement"' in maintainer.get("/api/operations").text


def test_the_owner_can_undo_exception_routing_back_to_the_recorded_value(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)
    csrf = app.state.access.session(owner.cookies[COOKIE])["csrf"]

    def undo_after(key, route, fields):
        """Saves the form as the owner. Returns the Undo of the receipt: the label of its button and the values it
        sends. Returns None when the receipt has no Undo."""
        saved = owner.post(route, data={"csrf": csrf, "key": key} | fields, headers=HEADERS, follow_redirects=False)
        assert saved.status_code == 303, saved.text[:300]
        undo = owner.get("/api" + saved.headers["location"]).json()["undo"]
        return undo and (undo["buttons"][0]["label"], {field["name"]: field["value"] for field in undo["fields"]})

    # Exception routing: back through Planning, the default.
    undo = undo_after("route-direct", "/operations/escalation", {"route": "direct"})
    assert undo == ("Undo · back to exception route planning", {"route": "planning"})
    undo_after("route-undo", "/operations/escalation", {"route": "planning"})
    with closing(sqlite3.connect(app.state.ledger.path)) as db:
        assert escalation.current(db, "Widget") is None


def test_no_undo_is_offered_when_the_form_cannot_restore_the_earlier_value_exactly(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    app.state.access.enroll("other-owner", password_hash(PASSWORD), "Widget", "owner")
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)
    other = TestClient(app, base_url=ORIGIN)
    other.post("/login", data={"name": "other-owner", "password": PASSWORD}, headers=HEADERS)
    csrf = app.state.access.session(owner.cookies[COOKIE])["csrf"]
    other_csrf = app.state.access.session(other.cookies[COOKIE])["csrf"]

    def undo_after(client, token, key, route, fields):
        """Saves the form and returns the Undo form of the receipt. It is None when the receipt has no Undo."""
        saved = client.post(route, data={"csrf": token, "key": key} | fields, headers=HEADERS, follow_redirects=False)
        assert saved.status_code == 303, saved.text[:300]
        return client.get("/api" + saved.headers["location"]).json()["undo"]

    # The routing form names only the person saving it, so it cannot send exceptions back to another owner.
    undo_after(other, other_csrf, "other-direct", "/operations/escalation", {"route": "direct"})
    assert undo_after(owner, csrf, "planning", "/operations/escalation", {"route": "planning"}) is None


def test_a_member_keeps_their_own_theme_and_density_and_edits_their_own_personal_todo(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    for name, role in (("member", "member"), ("other", "member"), ("viewer", "viewer")):
        app.state.access.enroll(name, password_hash(PASSWORD), "Widget", role, int(time.time()) + 600)
    member = TestClient(app, base_url=ORIGIN)
    member.post("/login", data={"name": "member", "password": PASSWORD}, headers=HEADERS)
    other = TestClient(app, base_url=ORIGIN)
    other.post("/login", data={"name": "other", "password": PASSWORD}, headers=HEADERS)
    viewer = TestClient(app, base_url=ORIGIN)
    viewer.post("/login", data={"name": "viewer", "password": PASSWORD}, headers=HEADERS)
    csrf = app.state.access.session(member.cookies[COOKIE])["csrf"]

    def chosen(client):
        return {field["name"]: field["value"] for field in client.get("/api/personal-settings").json()["form"]["fields"]}
    assert member.get("/personal-settings").status_code == 200
    assert chosen(member) == {"theme": "system", "density": "comfortable", "timezone": "UTC"}
    assert member.get("/api/personal-settings").json()["changed"] is None

    # The page sends the form and asks for JSON, so a refusal comes back as the reason. The page keeps the choices.
    refused = member.post("/personal-settings", data={"csrf": csrf, "theme": "neon", "density": "compact",
                                                      "timezone": "UTC"}, headers=HEADERS | {"accept": "application/json"})
    assert refused.status_code == 400
    assert refused.json() == {"detail": "Choose a theme, a density and a time zone from the lists."}

    saved = member.post("/personal-settings", data={"csrf": csrf, "theme": "dark", "density": "compact",
                                                    "timezone": "UTC"}, headers=HEADERS, follow_redirects=False)
    assert saved.status_code == 303
    assert saved.headers["location"] == "/personal-settings?saved=preferences"
    dark_page = member.get("/work/999999").text  # the error page of a missing item, which the server makes
    assert '<html lang="en" data-theme="dark" data-density="compact">' in dark_page
    assert ':root[data-theme="dark"] { color-scheme: dark; }' in dark_page  # every color token follows the scheme
    assert '<html lang="en" data-theme="system" data-density="comfortable">' in other.get("/work/999999").text
    assert chosen(member) == {"theme": "dark", "density": "compact", "timezone": "UTC"}
    assert viewer.get("/personal-settings").status_code == viewer.get("/api/personal-settings").status_code == 403

    # The receipt offers to put back the choices the save replaced; the time zone did not change, so it is not named.
    undo = member.get("/api/personal-settings?saved=preferences").json()["undo"]
    assert undo["action"] == "/personal-settings"
    assert undo["buttons"][0]["label"] == "Undo · back to theme system; density comfortable"
    assert {field["name"]: field["value"] for field in undo["fields"]} == {"theme": "system", "density": "comfortable",
                                                                           "timezone": "UTC"}
    assert other.get("/api/personal-settings?saved=preferences").json()["undo"] is None
    undone = member.post("/personal-settings", data={"csrf": csrf, "theme": "system", "density": "comfortable",
                                                     "timezone": "UTC"}, headers=HEADERS, follow_redirects=False)
    assert undone.status_code == 303
    assert '<html lang="en" data-theme="system" data-density="comfortable">' in member.get("/work/999999").text

    # A member's other personal setting is their own to-do (PRD 204: personal preferences and assigned actions).
    todo = app.state.ledger.capture("Widget", "member", "own-todo", "Read the runbook", kind="todo", owner="member")
    edited = member.post(f"/work/{todo['id']}/personal", data={"csrf": csrf, "key": "edit-own", "version": todo["version"],
                                                               "title": "Read the runbook twice", "detail": ""},
                         headers=HEADERS, follow_redirects=False)
    assert edited.status_code == 303
    assert app.state.ledger.list_work("Widget")[0]["title"] == "Read the runbook twice"


def test_a_person_sees_recorded_times_in_the_time_zone_they_chose_and_others_keep_utc(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    for name in ("member", "other"):
        app.state.access.enroll(name, password_hash(PASSWORD), "Widget", "member", int(time.time()) + 600)
    member = TestClient(app, base_url=ORIGIN)
    member.post("/login", data={"name": "member", "password": PASSWORD}, headers=HEADERS)
    other = TestClient(app, base_url=ORIGIN)
    other.post("/login", data={"name": "other", "password": PASSWORD}, headers=HEADERS)
    csrf = app.state.access.session(member.cookies[COOKIE])["csrf"]
    settings = {"csrf": csrf, "theme": "system", "density": "comfortable"}

    assert member.get("/api/personal-settings").json()["changed"] is None

    refused = member.post("/personal-settings", data=settings | {"timezone": "Mars/Olympus"},
                          headers=HEADERS | {"accept": "application/json"})
    assert refused.status_code == 400
    assert refused.json() == {"detail": "Choose a theme, a density and a time zone from the lists."}

    saved = member.post("/personal-settings", data=settings | {"timezone": "Asia/Tokyo"}, headers=HEADERS,
                        follow_redirects=False)
    assert saved.status_code == 303
    changed_s = app.state.access.personal_settings("member")["changed_s"]
    tokyo = datetime.fromtimestamp(changed_s, ZoneInfo("Asia/Tokyo")).strftime("%Y %b %-d, %-I:%M %p JST")
    page = member.get("/api/personal-settings").json()
    assert page["changed"] == tokyo
    assert page["form"]["fields"][2]["name"] == "timezone" and page["form"]["fields"][2]["value"] == "Asia/Tokyo"

    # The other member's own times stay in UTC.
    other_csrf = app.state.access.session(other.cookies[COOKIE])["csrf"]
    other.post("/personal-settings", data=settings | {"csrf": other_csrf, "timezone": "UTC"}, headers=HEADERS)
    other_changed = app.state.access.personal_settings("other")["changed_s"]
    in_utc = datetime.fromtimestamp(other_changed, timezone.utc).strftime("%Y %b %-d, %-I:%M %p UTC")
    assert other.get("/api/personal-settings").json()["changed"] == in_utc


def test_the_access_history_shows_a_department_delegation(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    app.state.access.enroll("mia", password_hash(PASSWORD), "Widget", "maintainer", int(time.time()) + 600)
    app.state.access.delegate("mia", "Widget", "Eng", int(time.time()) + 600, "Launch week")
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)

    page = owner.get("/api/operations")

    # A delegation records a department, not a role, so its history row names the department.
    assert page.status_code == 200
    assert '"delegate","mia","None → Eng","Launch week"' in page.text


def test_the_owner_invites_changes_and_revokes_access_on_operations_with_their_password(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    app.state.access.enroll("member", password_hash(PASSWORD), "Widget", "member", int(time.time()) + 600)
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)
    csrf = app.state.access.session(owner.cookies[COOKIE])["csrf"]
    invite = {"csrf": csrf, "name": "vera", "role": "viewer", "days": "7", "password": "a new viewer's password",
              "reason": "Reads the launch board", "owner_password": "not the owner's password"}

    # A wrong confirmation is refused, and the reason does not repeat a password.
    refused = owner.post("/operations/access/grant", data=invite, headers=HEADERS)
    assert refused.status_code == 400
    assert refused.json()["detail"].startswith("Your password did not confirm the change.")
    assert [g["name"] for g in app.state.access.project_grants("Widget")[0]] == ["member", "owner"]

    # With the owner's password, the invitation creates the account.
    saved = owner.post("/operations/access/grant", data=invite | {"owner_password": PASSWORD}, headers=HEADERS,
                       follow_redirects=False)
    assert (saved.status_code, saved.headers["location"]) == (303, "/operations?saved=grant#settings-access")
    vera = TestClient(app, base_url=ORIGIN)
    assert vera.post("/login", data={"name": "vera", "password": "a new viewer's password"}, headers=HEADERS,
                     follow_redirects=False).status_code == 303

    # A role change needs no new password; then the owner revokes the grant.
    changed = owner.post("/operations/access/grant", data=invite | {"role": "member", "password": "",
                                                                     "owner_password": PASSWORD}, headers=HEADERS,
                         follow_redirects=False)
    assert changed.status_code == 303
    revoked = owner.post("/operations/access/revoke", data={"csrf": csrf, "name": "vera", "reason": "Launch is over",
                                                            "owner_password": PASSWORD}, headers=HEADERS,
                         follow_redirects=False)
    assert revoked.status_code == 303
    assert [g["name"] for g in app.state.access.project_grants("Widget")[0]] == ["member", "owner"]
    page = owner.get("/api/operations").text
    assert '"owner","revoke","vera","member → None","Launch is over"' in page
    assert '"owner","grant","vera","viewer → member","Reads the launch board"' in page

    # A member gets no access form and cannot change access.
    member = TestClient(app, base_url=ORIGIN)
    member.post("/login", data={"name": "member", "password": PASSWORD}, headers=HEADERS)
    assert '"action":"/operations/access/grant"' not in member.get("/api/operations").text
    member_csrf = app.state.access.session(member.cookies[COOKIE])["csrf"]
    assert member.post("/operations/access/grant", data=invite | {"csrf": member_csrf, "owner_password": PASSWORD},
                       headers=HEADERS).status_code == 403


def test_the_last_owner_cannot_revoke_or_downgrade_their_own_grant_on_operations(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)
    csrf = app.state.access.session(owner.cookies[COOKIE])["csrf"]
    confirm = {"csrf": csrf, "name": "owner", "reason": "Step back", "owner_password": PASSWORD}

    downgrade = owner.post("/operations/access/grant", data=confirm | {"role": "maintainer", "days": "30"}, headers=HEADERS)
    revoke = owner.post("/operations/access/revoke", data=confirm, headers=HEADERS)

    assert downgrade.status_code == 400 and revoke.status_code == 400
    assert "This project needs another current owner before this owner's role can change." in downgrade.text
    assert "This project needs another current owner before this owner can be revoked." in revoke.text
    assert app.state.access.project_grants("Widget")[0] == [dict(name="owner", role="owner", until_s=None)]


def test_every_button_label_names_a_verb_and_an_object():
    # F-17: a bare "Save", "Submit" or "Go" does not say what it changes.
    templates = Path(settings_overview.__file__).parent / "templates"
    labels = [label for page in templates.glob("*.html")
              for label in re.findall(r"<button[^>]*>([^<{]+)</button>", page.read_text())]
    assert "Switch project" in labels
    assert [label for label in labels if len(label.split()) < 2] == []


def test_a_recorded_time_shows_to_the_minute_in_utc_and_anything_else_passes_unchanged():
    assert settings_overview.when("2026-11-06T20:15:03.123456+00:00") == "2026 Nov 6, 8:15 PM UTC"
    assert settings_overview.when("2026-11-06T15:15:03-05:00") == "2026 Nov 6, 8:15 PM UTC"
    assert settings_overview.when("2026-11-03T00:00:00Z") == "2026 Nov 3, 12:00 AM UTC"
    assert settings_overview.when("2099-01-01T09:00") == "2099 Jan 1, 9:00 AM UTC"  # a datetime-local field has no zone
    assert settings_overview.when("Unknown") == "Unknown"
    assert settings_overview.when(None) is None


def test_the_owner_sets_a_new_password_for_an_account_and_changes_what_a_role_can_do(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    access = app.state.access
    access.enroll("owner", password_hash(PASSWORD), "Widget", "owner")
    access.enroll("member", password_hash(PASSWORD), "Widget", "member", int(time.time()) + 600)
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": PASSWORD}, headers=HEADERS)
    confirm = {"csrf": access.session(owner.cookies[COOKIE])["csrf"], "reason": "Test", "owner_password": PASSWORD}

    reset = owner.post("/operations/access/password", data=confirm | {"name": "member", "password": "a new long password"},
                       headers=HEADERS, follow_redirects=False)
    assert (reset.status_code, reset.headers["location"]) == (303, "/operations?saved=password-reset#settings-access")
    member = TestClient(app, base_url=ORIGIN)
    assert member.post("/login", data={"name": "member", "password": PASSWORD}, headers=HEADERS,
                       follow_redirects=False).status_code != 303
    assert member.post("/login", data={"name": "member", "password": "a new long password"}, headers=HEADERS,
                       follow_redirects=False).status_code == 303

    role = owner.post("/operations/access/role", data=confirm | {"role": "member", "actions": "read, history, own_action"},
                      headers=HEADERS, follow_redirects=False)
    assert (role.status_code, role.headers["location"]) == (303, "/operations?saved=role#settings-access")
    assert access.active_roles()["member"] == ["history", "own_action", "read"]
    assert access.allows("member", "Widget", "history")

    # The board refuses a role table that locks the owner out, and an action that it does not know.
    assert owner.post("/operations/access/role", data=confirm | {"role": "owner", "actions": "read"},
                      headers=HEADERS).status_code == 400
    assert owner.post("/operations/access/role", data=confirm | {"role": "viewer", "actions": "fly"},
                      headers=HEADERS).status_code == 400

    # Only the owner changes a role.
    member_csrf = access.session(member.cookies[COOKIE])["csrf"]
    assert member.post("/operations/access/role", data=confirm | {"csrf": member_csrf, "role": "member", "actions": "operate"},
                       headers=HEADERS).status_code == 403
