from fastapi.testclient import TestClient

from gemba.accounts import first_run
from gemba.pages.web import create_app

ORIGIN = "http://localhost:8080"
FORM = {"name": "maria", "password": "a long password", "repository": "octocat/hello-world", "branch": "main"}


def new_board(tmp_path):
    app = create_app(root=tmp_path, project="main", origin=ORIGIN)
    return app, TestClient(app, base_url=ORIGIN, follow_redirects=False)


def post(client, **fields):
    return client.post("/setup", data=fields, headers={"origin": ORIGIN})


def test_a_board_with_no_account_sends_each_page_to_the_set_up_page(tmp_path):
    app, client = new_board(tmp_path)
    assert client.get("/").headers["location"] == "/login"
    assert client.get("/login").headers["location"] == "/setup"
    page = client.get("/setup")
    assert page.status_code == 200 and "This board has no account." in page.text


def test_the_first_person_with_the_set_up_code_becomes_the_owner_and_is_signed_in(tmp_path):
    app, client = new_board(tmp_path)
    code = first_run.setup_code(tmp_path)
    assert (tmp_path / "setup-code").stat().st_mode & 0o077 == 0

    done = post(client, code=code, **dict(FORM, name="Maria"))

    assert done.status_code == 303 and done.headers["location"] == "/setup/checks"
    assert app.state.access.allows("maria", "main", "operate")
    assert app.state.workflow.grant("main")["repos"] == ["octocat/hello-world"]
    assert client.get("/api/shell").json()["user"] == "maria"  # the plain-HTTP session cookie came back
    # The code is used up, and the set-up page is closed.
    assert not (tmp_path / "setup-code").exists()
    assert client.get("/setup").headers["location"] == "/login"
    assert post(client, code=code, **dict(FORM, name="second")).status_code == 403
    assert not app.state.access.allows("second", "main", "read")


def test_a_wrong_set_up_code_makes_no_account(tmp_path):
    app, client = new_board(tmp_path)
    first_run.setup_code(tmp_path)
    refused = post(client, code="guess", **FORM)
    assert refused.status_code == 400 and "The set-up code is not correct." in refused.text
    assert first_run.needed(app.state.access)


def test_a_field_that_is_not_correct_is_named_and_makes_no_account(tmp_path):
    app, client = new_board(tmp_path)
    code = first_run.setup_code(tmp_path)
    for field, value, message in (("password", "short", "Use a password of 12 characters or more."),
                                  ("repository", "hello-world", "Give the repository as GitHub names it"),
                                  ("name", "Maria Lopez", "Give the account a name of 1 to 40 letters"),
                                  ("branch", "bad branch", "Give the work branch a name")):
        change = {field: value}
        refused = post(client, code=code, **dict(FORM, **change))
        assert refused.status_code == 400 and message in refused.text, change
        # Only the refused field is marked, and the cursor goes to it.
        assert refused.text.count('aria-invalid="true" autofocus') == 1, change
        assert f'<input name="{field}" aria-invalid="true" autofocus' in refused.text, change
        assert first_run.needed(app.state.access), change
    # The message stands out, and the typed code, name and repository come back in the form. The password does not.
    assert '<p role="alert" class="error">' in refused.text and f'value="{code}"' in refused.text
    assert 'value="octocat/hello-world"' in refused.text and "a long password" not in refused.text


class AgentMachine:
    """Stands for the machine that runs the agents: what gemba-session check and gemba-session tools print."""

    def __init__(self, *, ci):
        self.forge = {"program": True, "signed_in": True, "repository": True, "push": True, "branch": True, "commit": "a" * 40, "ci": ci}
        self.tool = {"title": "Claude Code", "installed": True, "signed_in": True, "plugin": False}

    def check(self, repository, branch):
        return {"git": True, "tmux": True, "forge": self.forge}

    def tools(self):
        return {"claude": self.tool, "codex": {"title": "Codex", "installed": False, "signed_in": None, "plugin": None}}

    def install_plugin(self, tool):
        assert tool == "claude"
        self.tool["plugin"] = True


def owner_board(tmp_path, machine):
    """A board whose owner is signed in. Returns the app, the client and a function that sends a form."""
    app, client = new_board(tmp_path)
    app.state.factory_host = machine
    post(client, code=first_run.setup_code(tmp_path), **FORM)
    csrf = client.get("/api/shell").json()["csrf"]
    return app, client, lambda path, **fields: client.post(path, data={"csrf": csrf, "key": path, **fields},
                                                             headers={"origin": ORIGIN})


def test_the_set_up_page_names_the_step_for_each_thing_that_is_not_ready(tmp_path):
    machine = AgentMachine(ci=True)
    machine.forge.update(signed_in=False, repository=False, push=False, branch=False)
    app, client, send = owner_board(tmp_path, machine)

    page = client.get("/setup/checks?now=1").text

    assert "Run: gh auth login" in page
    # A line that depends on the sign-in of gh is not shown before gh is signed in.
    assert "gh can read the repository" not in page
    assert "Register the plugin" in page and "Codex" not in page
    # The page tells how the models are chosen, and where the owner changes that.
    assert "Each tool runs its usual model now." in page and "enter a free key of Artificial Analysis" in page
    assert "<button class=\"primary\" disabled>Turn the autopilot on</button>" in page


def test_the_set_up_page_shows_at_once_and_then_loads_the_checks(tmp_path):
    app, client, send = owner_board(tmp_path, AgentMachine(ci=True))
    page = client.get("/setup/checks").text
    assert "The board checks this computer" in page
    assert '<meta http-equiv="refresh" content="0; url=/setup/checks?now=1">' in page


def test_the_button_registers_the_report_plugin_and_the_owner_can_then_start(tmp_path):
    app, client, send = owner_board(tmp_path, AgentMachine(ci=True))
    assert "<button class=\"primary\" disabled>Turn the autopilot on</button>" in client.get("/setup/checks?now=1").text

    assert send("/setup/plugin", tool="claude").headers["location"] == "/setup/checks"

    page = client.get("/setup/checks?now=1").text
    assert "Register the plugin" not in page
    assert "<button class=\"primary\">Turn the autopilot on</button>" in page


def test_the_start_adds_one_item_for_automatic_checks_to_a_repository_that_has_none(tmp_path):
    machine = AgentMachine(ci=False)
    machine.tool["plugin"] = True
    app, client, send = owner_board(tmp_path, machine)
    assert "Let the agents add automatic checks (CI)" in client.get("/setup/checks?now=1").text

    assert send("/setup/start", ci="on").headers["location"] == "/"

    assert app.state.board.autopilot.settings("main")["enabled"]
    titles = [w["title"] for w in app.state.ledger.list_work("main")]
    assert titles == ["Add automatic checks (CI) to the repository"]
    # A second start adds no second item.
    send("/operations/autopilot", enabled="on", max_sessions="2")
    assert len(app.state.ledger.list_work("main")) == 1


def test_the_owner_can_start_without_the_item_for_automatic_checks(tmp_path):
    app, client, send = owner_board(tmp_path, AgentMachine(ci=False))

    send("/setup/start")  # the box is not ticked

    assert app.state.board.autopilot.settings("main")["enabled"]
    assert app.state.ledger.list_work("main") == []
    # The choice stays: the Settings page turns the autopilot on again and adds no item.
    send("/operations/autopilot", enabled="on", max_sessions="2")
    assert app.state.ledger.list_work("main") == []
