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

    done = post(client, code=code, **FORM)

    assert done.status_code == 303 and done.headers["location"] == "/"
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
    for change, message in (({"password": "short"}, "Use a password of 12 characters or more."),
                            ({"repository": "hello-world"}, "Give the repository as GitHub names it"),
                            ({"name": "Maria Lopez"}, "Give the account a name of 1 to 40 small letters"),
                            ({"branch": "bad branch"}, "Give the work branch a name")):
        refused = post(client, code=code, **dict(FORM, **change))
        assert refused.status_code == 400 and message in refused.text, change
        assert first_run.needed(app.state.access), change
    # The typed name and repository come back in the form. The password does not.
    assert 'value="octocat/hello-world"' in refused.text and "a long password" not in refused.text
