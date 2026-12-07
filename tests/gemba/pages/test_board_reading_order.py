"""One document serves desktop and phone, and keyboard focus follows the reading order.

These checks read the rendered HTML only. A person still has to walk the board with a keyboard and a screen reader.
"""
import re

from fastapi.testclient import TestClient

from gemba.accounts.access import password_hash
from gemba.pages.web import create_app

PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"
DESKTOP = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 Safari/605.1.15"


def test_phone_and_desktop_get_the_same_page_and_the_same_menu(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})

    # React draws the board pages in the browser. The server makes the error page of a missing item, so this test reads it.
    phone = client.get("/work/999999", headers={"user-agent": PHONE}).text
    desktop = client.get("/work/999999", headers={"user-agent": DESKTOP}).text

    # Only the per-render form key differs; every link, ID and row is the same.
    key = r'name="key" value="[^"]*"'
    assert re.sub(key, "", phone) == re.sub(key, "", desktop)
    # The rail and the phone menu are one macro, so both list the same destinations.
    # The phone menu ends with the account's link; on a wider screen the account is a menu in the top bar.
    rail = phone[phone.index('<aside class="rail">'):phone.index("</aside>")]
    menu_start = phone.index('<details class="mobile-menu">')
    menu = phone[menu_start:phone.index("</details>", menu_start)]
    assert re.findall(r'href="([^"]*)"', rail) + ["/personal-settings"] == re.findall(r'href="([^"]*)"', menu)


def test_keyboard_reaches_the_skip_link_first_and_an_item_tells_its_history_in_everyday_words(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    ledger = app.state.ledger
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    blocked = ledger.capture("P", "planner", "capture-1", "Blocked job")["id"]
    ledger.block("P", "steward", "block", blocked, 1, "owner", "Check logs", "CI passes on main", "2099-01-01T00:00:00Z")
    client = TestClient(app, base_url=origin)
    client.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})
    focusable = r'<a\b[^>]*\bhref="([^"]*)"|<(button|select|textarea|summary)\b|<input(?![^>]*type="hidden")'

    # React draws the board pages in the browser. The server makes the error page of a missing item, so this test reads it.
    page = client.get("/work/999999").text
    # No tabindex anywhere, so the tab sequence is the document order.
    assert "tabindex" not in page
    first = re.search(focusable, page)
    assert first.group(1) == "#content" and '<main id="content">' in page

    # The page of the item gives its history in everyday words, not by ledger command, with the newest event first.
    history = client.get(f"/api/work/{blocked}").json()["history"]
    assert [(event["text"], event["who"]) for event in history] == [("Stopped by a problem", "steward"), ("Added", "planner")]
