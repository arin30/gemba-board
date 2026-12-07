"""The page shell: the script policy, the board's one script, and what every page carries."""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from gemba.accounts.access import password_hash
from gemba.pages.web import COOKIE, create_app


def test_signed_in_pages_load_the_one_board_script_under_a_self_only_script_policy(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    client = TestClient(app, base_url=origin)

    # The sign-in page has one script, for the passkey button. A visitor can load it before the sign-in.
    login = client.get("/login")
    assert login.text.count("<script") == 1 and '<script src="/login/passkey.js" defer></script>' in login.text
    assert client.get("/login/passkey.js").headers["content-type"].startswith("text/javascript")

    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})
    home = client.get("/work/999999")  # the server makes the error page of a missing item; React draws the other pages
    policy = dict(part.strip().split(" ", 1) for part in home.headers["content-security-policy"].split(";"))
    assert policy["script-src"] == "'self'"
    assert policy["connect-src"] == "'self'"
    assert policy["default-src"] == "'none'"
    assert home.text.count("<script") == 1
    assert '<script src="/board.js" defer></script>' in home.text

    script = client.get("/board.js")
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("text/javascript")
    assert "mobile-menu" in script.text

    # The browser asks for an icon by itself; a 404 here would be a console error on every first load.
    assert client.get("/favicon.ico").status_code == 204


def _contrast(first, second):
    def luminance(color):
        channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_form_control_borders_reach_3_to_1_against_the_fills_a_control_sits_on_in_both_themes():
    templates = Path(__file__).resolve().parents[3] / "gemba/pages/templates"
    tokens = (templates / "tokens.css").read_text()
    colors = re.findall(r"--([a-z-]+): light-dark\((#[0-9a-f]{6}), (#[0-9a-f]{6})\);", tokens)
    light = {name: first for name, first, second in colors}
    dark = {name: second for name, first, second in colors}
    for value in (light, dark):
        for fill in ("bg", "surface"):  # WCAG 1.4.11 asks 3:1 for the edge of a control
            assert _contrast(value["control-line"], value[fill]) >= 3, (fill, value["control-line"])

    style = (templates / "console_style.html").read_text()
    control_rule = next(line for line in style.splitlines() if line.startswith("input, select, textarea {"))
    assert "border:1px solid var(--control-line)" in control_rule


def test_text_link_and_status_colors_reach_4_5_to_1_in_both_themes():
    tokens = (Path(__file__).resolve().parents[3] / "gemba/pages/templates/tokens.css").read_text()
    colors = re.findall(r"--([a-z-]+): light-dark\((#[0-9a-f]{6}), (#[0-9a-f]{6})\);", tokens)
    light = {name: first for name, first, second in colors}
    dark = {name: second for name, first, second in colors}
    pairs = [(text, fill) for text in ("text", "muted", "accent") for fill in ("bg", "surface", "surface-hover")]
    pairs += [("on-accent", "accent"), ("accent", "accent-soft")]
    pairs += [(f"{status}-text", f"{status}-bg") for status in ("ok", "waiting", "blocked", "breach")]
    for value in (light, dark):
        for text, fill in pairs:
            assert _contrast(value[text], value[fill]) >= 4.5, (text, fill)


def test_account_menu_names_the_reader_and_role_and_the_sidebar_titles_every_link(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})

    # React draws the other pages, so this test reads the error page of a missing item, which the server makes.
    page = client.get("/work/999999").text
    topbar = page[page.index('<header class="topbar">'):page.index("</header>")]
    rail = page[page.index('<aside class="rail">'):page.index("</aside>")]

    account_menu = topbar[topbar.index('<details class="profile" name="topbar-menu">'):]
    assert '<p class="who"><strong>owner</strong><span class="meta">Owner</span></p>' in account_menu
    nav = rail[rail.index("<nav"):rail.index("</nav>")]
    links = re.findall(r"<a [^>]*>", nav)
    assert len(links) >= 11 and all(' title="' in link for link in links), "every link carries its label as a tooltip"
    icons = re.findall(r'<path d="([^"]+)"', nav)
    assert len(icons) == len(links) == len(set(icons)), "each destination has its own icon"


def test_the_sidebar_collapse_choice_is_rendered_from_its_cookie(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})

    assert '<div class="app">' in client.get("/work/999999").text

    # board.js sets this cookie when the reader collapses the sidebar on a desktop screen.
    client.cookies.set("gemba_rail", "collapsed")
    assert '<div class="app rail-collapsed">' in client.get("/work/999999").text

    client.cookies.set("gemba_rail", "open")
    assert '<div class="app">' in client.get("/work/999999").text

    script = client.get("/board.js").text
    assert 'gemba_rail=${collapsed ? "collapsed" : "open"}; path=/' in script


def test_top_bar_search_opens_a_work_id_and_lists_title_matches_in_this_project(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    stored = password_hash("long test password")
    app.state.access.enroll("owner", stored, "P", "owner")
    app.state.access.enroll("owner", stored, "Q", "owner")
    first = app.state.ledger.capture("P", "planner", "capture-1", "Fix the login page")["id"]
    second = app.state.ledger.capture("P", "planner", "capture-2", "Write release notes")["id"]
    app.state.ledger.capture("Q", "planner", "capture-3", "Fix the other project")
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})

    home = client.get("/work/999999").text
    assert '<form class="search" role="search" method="get" action="/search"><label class="sr" for="search">Search work</label>' in home

    for query in (f"GF-{second}", f"gf-{second}", f"#{second}", f" {second} "):
        found = client.get("/search", params={"q": query}, follow_redirects=False)
        assert (found.status_code, found.headers["location"]) == (303, f"/work/{second}"), query

    assert client.get("/search", params={"q": "fix"}).status_code == 200  # React draws the results
    results = client.get("/api/search", params={"q": " fix "}).json()
    # Only the match of this project. The page and the search field of the top bar show the text without the spaces.
    assert (results["q"], [work["title"] for work in results["work"]]) == ("fix", ["Fix the login page"])

    nothing = client.get("/api/search", params={"q": "GF-999"}).json()
    assert (nothing["q"], nothing["work"]) == ("GF-999", [])


def test_top_bar_counts_my_open_actions_and_shows_the_autopilot_pill(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})

    def topbar(page):
        return page[page.index('<header class="topbar">'):page.index("</header>")]

    assert "actions-badge" not in topbar(client.get("/work/999999").text)

    blocked = app.state.ledger.capture("P", "planner", "capture-1", "Blocked job")["id"]
    app.state.ledger.block("P", "steward", "block", blocked, 1, "owner", "Check logs", "CI passes on main", "2099-01-01T00:00:00Z")
    bar = topbar(client.get("/work/999999").text)
    assert '<a class="actions-badge" href="/?view=actions">My actions <span class="count">1</span></a>' in bar
    assert "Autopilot off</p>" in bar


def test_no_template_carries_an_inline_style():
    # Page layout lives in tokens.css and console_style.html, so one change reaches every page (U-17, U-19).
    templates = Path(__file__).resolve().parents[3] / "gemba/pages/templates"
    inline = [page.name for page in templates.glob("*.html") if 'style="' in page.read_text()]
    assert inline == []


def test_no_section_starts_open_except_to_show_a_refused_form():
    # Sections start folded behind a one-line summary (F-35); `{% if ... %} open` reopens one to show its refusal.
    templates = Path(__file__).resolve().parents[3] / "gemba/pages/templates"
    always_open = [page.name for page in templates.glob("*.html")
                   if re.search(r'<details[^>{]*\bopen\b', page.read_text())]
    assert always_open == []
