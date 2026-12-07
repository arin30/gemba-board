"""The Help page gets its topics for a signed-in person, and every form in the templates has a help section."""
from pathlib import Path
import re
import time

from starlette.testclient import TestClient

from gemba.accounts.access import password_hash
from gemba.pages.web import create_app

TEMPLATES = Path(__file__).resolve().parents[3] / "gemba/pages/templates"

# Form actions that a template builds from a variable, with the real actions the variable can hold.
DYNAMIC_ACTIONS = {
    "{{triage_path}}": ["/work/*/triage"],
    "{{block_path}}": ["/work/*/block"],
    "{{done_path}}": ["/work/*/actions/*/complete"],
    "{{setting_undo.route}}": ["/operations/usage-ceiling", "/operations/notices",
                               "/operations/escalation"],
    "{{origin}}/login": ["/login"],
}


def form_actions_in_templates():
    """Every POST form action in the templates; other template expressions are written as *."""
    actions = set()
    for template in TEMPLATES.glob("*.html"):
        if template.name == "help.html":
            continue
        text = template.read_text()
        for tag in re.findall(r'<form[^>]*method="post"[^>]*>', text):
            action = re.search(r'action="([^"]*)"', tag).group(1)
            if action in DYNAMIC_ACTIONS:
                actions |= set(DYNAMIC_ACTIONS[action])
                continue
            action = re.sub(r"\{%.*?%\}", "", action)   # drops the optional ?back= part
            action = action.split("?")[0]
            actions.add(re.sub(r"\{\{.*?\}\}", "*", action))
    return actions


def test_help_page_is_a_react_page_that_gets_each_help_section_in_one_topic(tmp_path):
    origin = "https://review.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})

    page = client.get("/help")
    groups = client.get("/api/help").json()["groups"]

    assert page.status_code == 200 and ' src="/ui/assets/' in page.text   # the document of a page that React draws
    assert [group["title"] for group in groups] == ["Start here", "Your daily pages", "Settings", "Reference"]
    topics = [topic for group in groups for topic in group["topics"]]
    assert topics[0]["id"] == "help-start"
    # A link from a form is /help#<section id>. The page opens the topic that lists the section as one of its places.
    places = [place["id"] for topic in topics for place in topic["sections"]]
    section_ids = re.findall(r'<section id="(help-[a-z-]+)"', (TEMPLATES / "help.html").read_text())
    assert len(places) == len(set(places)) and set(section_ids) <= set(places)
    work = next(topic for topic in topics if topic["id"] == "help-group-work")
    assert {"id": "help-reply-todo", "title": "Reply to a to-do"} in work["sections"]
    assert '<section id="help-reply-todo"' in work["html"]
    # Help is text of the board itself, but only a signed-in reader gets it.
    stranger = TestClient(app, base_url=origin, follow_redirects=False)
    assert stranger.get("/api/help").status_code == 303


def test_every_form_action_has_a_help_section_and_every_help_link_lands_on_one():
    help_text = (TEMPLATES / "help.html").read_text()
    documented = set()
    for forms in re.findall(r'<section id="help-[a-z-]+" data-forms="([^"]*)"', help_text):
        documented |= set(forms.split())
    section_ids = set(re.findall(r'<section id="(help-[a-z-]+)"', help_text))

    missing = form_actions_in_templates() - documented
    assert not missing, f"forms without a help section: {sorted(missing)}"

    linked_ids = set()
    for template in TEMPLATES.glob("*.html"):
        linked_ids |= set(re.findall(r"/help#(help-[a-z-]+)", template.read_text()))
    # A form that React draws gets the name of its help section from Python.
    for module in (Path(__file__).resolve().parents[3] / "gemba").rglob("*.py"):
        linked_ids |= set(re.findall(r'help="(help-[a-z-]+)"', module.read_text()))
    assert linked_ids - section_ids == set()


def test_a_question_to_help_gets_the_matching_help_sections(tmp_path):
    origin = "https://review.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    app.state.access.enroll("viewer", password_hash("long test password"), "P", "viewer", int(time.time()) + 3600)
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "viewer", "password": "long test password"}, headers={"origin": origin})

    # The bubble is in the top bar of every page that the server makes: a plain form that opens the Help page with
    # the question. With its script (board.js), the bubble asks /api/help/search and lists the first three answers.
    page = client.get("/work/999999").text  # the error page of a missing item
    assert '<details class="help-bubble" name="topbar-menu">' in page
    assert '<form method="get" action="/help" role="search" aria-label="Ask Help">' in page

    answers = client.get("/api/help/search", params={"q": "How do I reply to a <b>todo</b>?"}).json()["answers"]

    assert answers[0]["id"] == "help-reply-todo" and answers[0]["title"] == "Reply to a to-do"
    assert answers[0]["summary"].startswith("Adds a reply under a to-do")
    assert 1 <= len(answers) <= 8
    section_ids = re.findall(r'<section id="(help-[a-z-]+)"', (TEMPLATES / "help.html").read_text())
    assert {answer["id"] for answer in answers} <= set(section_ids)   # each answer is a section of Help

    assert client.get("/api/help/search", params={"q": "xyzzy"}).json() == {"answers": []}
    assert client.get("/api/help/search").json() == {"answers": []}   # no question, no answers
    assert client.get("/api/help/search", params={"q": "x" * 161}).status_code == 400
