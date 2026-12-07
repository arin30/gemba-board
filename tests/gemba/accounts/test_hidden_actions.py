"""Every role sees the same pages; an action the role cannot perform is left out, never shown disabled (U-63, F-62)."""
from html.parser import HTMLParser
import time

from starlette.testclient import TestClient

from gemba.accounts.access import password_hash
from gemba.pages.web import create_app

ORIGIN = "https://board.example.test"
HEADERS = {"origin": ORIGIN}
PASSWORD = "synthetic login for hidden action tests"
# Signing in, out and switching project are open to every role.
OPEN_TO_EVERY_ROLE = {"/login", "/logout", "/project"}


class Page(HTMLParser):
    """The menu links, the post forms and any disabled control on one page."""

    def __init__(self, document):
        super().__init__()
        self.in_menu = False
        self.links = set()
        self.post_actions = set()
        self.disabled = []
        self.feed(document)

    def handle_starttag(self, tag, attrs):
        props = dict(attrs)
        if tag == "nav":
            self.in_menu = props.get("aria-label") == "Board navigation"
        if self.in_menu and tag == "a":
            self.links.add(props["href"])
        if tag == "form" and props.get("method", "").lower() == "post":
            self.post_actions.add(props["action"])
        if "disabled" in props:
            self.disabled.append(f"<{tag} {props}>")

    def handle_endtag(self, tag):
        if tag == "nav":
            self.in_menu = False


def forms_of(operations):
    """Each form in the answer of GET /api/operations. React draws that page, so its forms are data, not HTML."""
    return operations["autopilot_forms"] + [form for part in operations["parts"] for form in part["forms"]]


def test_every_post_form_a_role_is_shown_is_one_its_role_may_send_and_no_control_is_disabled(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.workflow.register_project("Widget", "owner", "register", revision=1, steward="owner",
                                        repos=["org/widget"], hosts=[])
    app.state.workflow.set_capacity("Widget", "owner", "capacity", "engineer", 2)
    item = app.state.ledger.capture("Widget", "owner", "first-item", "Fix the login page")
    checked = {}

    for role in ("owner", "maintainer", "member", "viewer"):
        app.state.access.enroll(role, password_hash(PASSWORD), "Widget", role, int(time.time()) + 600)
        client = TestClient(app, base_url=ORIGIN)
        client.post("/login", data={"name": role, "password": PASSWORD}, headers=HEADERS)
        home = client.get("/evaluation")  # a page that the server makes, so that it holds the links of the menu
        pages = Page(home.text).links | {f"/work/{item['id']}", "/personal-settings"}
        checked[role] = set()
        for target in sorted(pages):
            page = client.get(target)
            if page.status_code != 200:
                continue  # a page the role cannot open shows no actions at all
            shown = Page(page.text)
            assert shown.disabled == [], (role, target)
            for action in sorted(shown.post_actions - OPEN_TO_EVERY_ROLE):
                # A wrong form token stops every write before it changes anything. The role check runs first,
                # so a role that may not send this form is told "Access denied" instead of "Form expired".
                sent = client.post(action, data={"csrf": "wrong", "key": "probe"}, headers=HEADERS)
                assert "Access denied" not in sent.text, (role, target, action)
                checked[role].add(action)
        for form in forms_of(client.get("/api/operations").json()):
            sent = client.post(form["action"], data={"csrf": "wrong", "key": "probe"}, headers=HEADERS)
            assert "Access denied" not in sent.text, (role, form["action"])
            checked[role].add(form["action"])

    assert "/operations/usage-ceiling" in checked["owner"]
    assert "/operations/notices" in checked["maintainer"]
    assert "/operations/notices" not in checked["member"]
    assert checked["viewer"] <= {"/personal-settings"}


def as_rendered(form, csrf, key):
    """The values that a browser sends for one form of GET /api/operations when the reader changes nothing."""
    sent = {"csrf": csrf, "key": key}
    for field in form["fields"]:
        if field["kind"] == "check" and not field["on"]:
            continue  # a browser does not send a box without a tick
        first_choice = field["options"][0]["value"] if field["options"] else ""
        sent[field["name"]] = field["value"] or first_choice
    button = form["buttons"][0]
    if button["name"]:
        sent[button["name"]] = button["value"]
    return sent


def test_every_link_and_form_on_the_settings_pages_works_for_each_role(tmp_path):
    """Buttons and links on the settings pages seemed not to work. Each role opens Settings and
    Personal settings. Every form of the two pages, sent as the board describes it with the session's form token,
    saves."""
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    app.state.workflow.register_project("Widget", "owner", "register", revision=1, steward="owner",
                                        repos=["org/widget"], hosts=[])
    app.state.workflow.set_capacity("Widget", "owner", "capacity", "engineer", 2)
    saved = {}

    for role in ("owner", "maintainer", "member", "viewer"):
        app.state.access.enroll(role, password_hash(PASSWORD), "Widget", role, int(time.time()) + 600)
        client = TestClient(app, base_url=ORIGIN)
        client.post("/login", data={"name": role, "password": PASSWORD}, headers=HEADERS)
        saved[role] = set()
        # React draws Personal settings from the form that the board describes. Sent with the choices that it shows,
        # the form saves.
        described = client.get("/api/personal-settings")
        if described.status_code == 200:
            form = described.json()["form"]
            choices = {field["name"]: field["value"] for field in form["fields"]}
            sent = client.post(form["action"], data=choices | {"csrf": described.json()["csrf"]}, headers=HEADERS,
                               follow_redirects=False)
            assert sent.status_code == 303, (role, sent.text[:400])
            saved[role].add(form["action"])
        operations = client.get("/api/operations").json()
        for form in forms_of(operations):
            key = f"{role} {form['action']} {form['title']}"  # the board takes one key for one save
            sent = client.post(form["action"], data=as_rendered(form, operations["csrf"], key), headers=HEADERS,
                               follow_redirects=False)
            if any(field["required"] and not field["value"] and not field["options"] for field in form["fields"]):
                # A browser does not send a form with an empty required field. Sent anyway, the route takes the
                # token and the role, and asks for the missing value.
                assert sent.status_code == 400 and sent.json()["detail"], (role, form["action"], sent.text[:200])
            else:
                assert sent.status_code == 303, (role, form["action"], sent.text[:400])
                saved[role].add(form["action"])

    assert {"/operations/usage-ceiling", "/operations/notices", "/personal-settings"} <= saved["owner"]
    assert "/operations/usage-ceiling" not in saved["maintainer"] and "/operations/notices" in saved["maintainer"]
    assert saved["member"] == {"/personal-settings"}
    assert saved["viewer"] == set()
