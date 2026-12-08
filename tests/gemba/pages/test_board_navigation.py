"""The same menu is available throughout the board; links honor the signed-in role."""
from html.parser import HTMLParser
from pathlib import Path
import re
import time

from starlette.testclient import TestClient

from gemba.accounts.access import password_hash
from gemba.pages.web import create_app


class Menu(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.inside = False
        self.links = set()
        self.current = set()
        self.feed(document)

    def handle_starttag(self, tag, attrs):
        props = dict(attrs)
        if tag == "nav":
            self.inside = props.get("aria-label") == "Board navigation"
        if self.inside and tag == "a":
            self.links.add(props["href"])
            if props.get("aria-current") == "page":
                self.current.add(props["href"])

    def handle_endtag(self, tag):
        if tag == "nav":
            self.inside = False


def test_each_role_can_navigate_all_its_listed_views(tmp_path):
    origin = "https://review.example.test"
    app = create_app(root=tmp_path, project="Demo", origin=origin)
    password = "long synthetic UI password"
    stored = password_hash(password)
    for role in ("owner", "viewer"):
        app.state.access.enroll(role, stored, "Demo", role, int(time.time()) + 600)
        client = TestClient(app, base_url=origin)
        client.post("/login", data={"name": role, "password": password}, headers={"origin": origin})
        menu = Menu(client.get("/work/999999").text)  # the error page of a missing item, which the server makes
        assert {"/departments", "/operations", "/improvements",
                "/measures?area=QA",
                "/measures?area=Factory%20flow",
                "/measures?area=Usage", "/?view=actions", "/?view=triage"} <= menu.links
        # React draws the menu of a moved page in the browser. Until the last page moves, the menu exists in the
        # template and in ui/src/Shell.tsx, and the two must list the same links.
        react_menu = set(re.findall(r'<MenuLink href="([^"]+)"', (Path(__file__).resolve().parents[3] / "ui/src/Shell.tsx").read_text()))
        # Only a reader with the "operate" grant gets the links to talk to the factory and to the alerts.
        hidden = set() if role == "owner" else {"/factory/talk", "/alerts", "/agents", "/plans", "/code"}
        assert menu.links == react_menu - hidden
        # React draws these pages and their menu in the browser.
        react_pages = {"/", "/?view=triage", "/?view=actions", "/departments", "/measures?area=QA",
                       "/measures?area=Factory%20flow", "/measures?area=Usage",
                       "/operations", "/roadmap", "/help", "/improvements", "/alerts", "/agents", "/factory/talk", "/plans", "/code"}
        for target in menu.links - react_pages:
            page = client.get(target)
            assert page.status_code == 200, target
            selection = Menu(page.text)
            assert selection.current == {target}, target
            assert selection.links == menu.links
