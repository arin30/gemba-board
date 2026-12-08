"""The settings of a project that the owner changes on the Settings page (settings.py)."""
from contextlib import closing
import time

from fastapi.testclient import TestClient
import pytest

from gemba.agents import settings
from gemba.accounts.access import password_hash
from gemba.agents.autopilot import Autopilot
from gemba.work.ledger import Ledger, LedgerInvalid
from gemba.pages.web import create_app


def test_a_setting_has_its_default_until_the_owner_saves_a_value_in_its_range(tmp_path):
    ledger = Ledger(tmp_path / "work.sqlite")
    Autopilot(ledger)  # makes the table

    with closing(ledger._connect()) as db:
        assert settings.get(db, "P", "review_rounds") == 3
    settings.set_values(ledger, "P", "riley", "k1", {"review_rounds": 5})
    with closing(ledger._connect()) as db:
        assert settings.get(db, "P", "review_rounds") == 5
        assert settings.get(db, "Other", "review_rounds") == 3  # each project has its own values
        assert settings.all_values(db, "P")["merge_stop"] == 5  # a setting that nobody saved keeps its default

    with pytest.raises(LedgerInvalid):
        settings.set_values(ledger, "P", "riley", "k2", {"review_rounds": 11})
    with pytest.raises(LedgerInvalid):
        settings.set_values(ledger, "P", "riley", "k3", {"not_a_setting": 1})


def test_the_owner_saves_the_limits_on_the_settings_page_and_a_viewer_cannot(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    access, ledger = app.state.access, app.state.ledger
    access.enroll("owner", password_hash("long test password"), "P", "owner")
    access.enroll("viewer", password_hash("long test password"), "P", "viewer", int(time.time()) + 600)
    owner = TestClient(app, base_url=origin)
    owner.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})
    form = {"csrf": owner.get("/api/shell").json()["csrf"], "key": "limits-1", **settings.DEFAULTS, "qa_agent": 1}

    saved = owner.post("/operations/limits", data=form, headers={"origin": origin}, follow_redirects=False)

    assert (saved.status_code, saved.headers["location"]) == (303, "/operations?saved=limits#settings-limits")
    with closing(ledger._connect()) as db:
        assert settings.get(db, "P", "qa_agent") == 1 and settings.on_in_any_project(db, "qa_agent")
    part = next(p for p in owner.get("/api/operations").json()["parts"] if p["id"] == "settings-limits")
    assert part["tables"][0]["rows"][-1][0] == "Factory QA Agent on (1) or off (0). It repairs the board itself: it can open pull requests to the repository of Gemba Board with your GitHub account"
    assert part["now"] == "1 changed"

    refused = owner.post("/operations/limits", data=form | {"key": "limits-2", "merge_stop": 99}, headers={"origin": origin})
    assert refused.status_code == 400

    viewer = TestClient(app, base_url=origin)
    viewer.post("/login", data={"name": "viewer", "password": "long test password"}, headers={"origin": origin})
    form["csrf"] = viewer.get("/api/shell").json()["csrf"]
    assert viewer.post("/operations/limits", data=form, headers={"origin": origin}).status_code == 403
    assert '"action":"/operations/limits"' not in viewer.get("/api/operations").text
