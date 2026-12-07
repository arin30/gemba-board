"""The part "Nodes" of the Settings page: the owner adds, tests and removes a node."""
from contextlib import closing
import time

from starlette.testclient import TestClient

from gemba.agents import nodes
from gemba.accounts.access import password_hash
from gemba.agents.autopilot import HostError
from gemba.pages.web import create_app

ORIGIN = "https://board.example.test"
HEADERS = {"origin": ORIGIN}
PASSWORD = "synthetic login for node tests"


def signed_in(app, name, role):
    app.state.access.enroll(name, password_hash(PASSWORD), "Widget", role, None if role == "owner" else int(time.time()) + 600)
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    client.post("/login", data={"name": name, "password": PASSWORD}, headers=HEADERS)
    return client


def nodes_part(client):
    page = client.get("/api/operations").json()
    return page["csrf"], next(part for part in page["parts"] if part["id"] == "settings-nodes")


def send(client, action, **fields):
    csrf, _ = nodes_part(client)
    return client.post(action, data={"csrf": csrf, "key": action + str(sorted(fields.items())), **fields}, headers=HEADERS)


def saved_nodes(app):
    with closing(app.state.ledger._connect()) as db:
        return nodes.nodes(db)


def test_a_new_board_tells_that_this_computer_runs_the_agents_and_gives_the_owner_the_key_line(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    _, part = nodes_part(signed_in(app, "owner", "owner"))
    assert part["now"] == "This computer runs the agents"
    assert part["tables"][0]["empty"] == "No node. The agent sessions run on the computer of the board."
    assert [form["title"] for form in part["forms"]] == ["Add or change a node"]
    assert any('command="/usr/local/sbin/gemba-session",restrict ssh-ed25519 ' in note for note in part["notes"])


def test_a_viewer_sees_the_nodes_but_no_form_and_not_the_key_line(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    owner = signed_in(app, "owner", "owner")
    send(owner, "/operations/nodes/add", name="build-1", target="agent@build-1.example.com", port="22")
    viewer = signed_in(app, "reader", "viewer")

    _, part = nodes_part(viewer)
    assert part["tables"][0]["rows"] == [["build-1", "agent@build-1.example.com", "22"]]
    assert part["forms"] == [] and not any("ssh-ed25519" in note for note in part["notes"])
    refused = send(viewer, "/operations/nodes/add", name="mine", target="me@evil.example.com", port="22")
    assert refused.status_code == 403 and [node["name"] for node in saved_nodes(app)] == ["build-1"]


def test_the_owner_adds_a_node_tests_it_and_removes_it(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    owner = signed_in(app, "owner", "owner")

    added = send(owner, "/operations/nodes/add", name="build-1", target="agent@build-1.example.com", port="2222")
    assert added.status_code == 303 and added.headers["location"].endswith("saved=node#settings-nodes")
    assert saved_nodes(app) == [dict(name="build-1", target="agent@build-1.example.com", port=2222, roles=["agents"])]
    _, part = nodes_part(owner)
    assert part["now"] == "1 node"
    assert [form["title"] for form in part["forms"]] == ["Add or change a node", "Test a node", "Remove a node"]

    # The test of a node runs the session script's "list" through the node's ssh call.
    calls = []

    class Answers:
        def __init__(self, command):
            calls.append(command)

        def list(self):
            return 0.0, {}

    app.state.node_host = Answers
    tested = send(owner, "/operations/nodes/test", name="build-1")
    assert tested.status_code == 303 and tested.headers["location"].endswith("saved=node-tested#settings-nodes")
    assert calls[0][-1] == "agent@build-1.example.com" and "StrictHostKeyChecking=accept-new" in calls[0]

    class Silent(Answers):
        def list(self):
            raise HostError("Permission denied (publickey)")

    app.state.node_host = Silent
    failed = send(owner, "/operations/nodes/test", name="build-1")
    assert failed.status_code == 409
    assert failed.json()["detail"] == "The board could not reach the node: Permission denied (publickey)"

    removed = send(owner, "/operations/nodes/remove", name="build-1")
    assert removed.status_code == 303 and saved_nodes(app) == []


def test_a_node_that_is_not_user_at_host_is_refused_with_the_reason(tmp_path):
    app = create_app(root=tmp_path, project="Widget", origin=ORIGIN)
    owner = signed_in(app, "owner", "owner")
    refused = send(owner, "/operations/nodes/add", name="build-1", target="build-1.example.com", port="22")
    assert refused.status_code == 400 and "user@host" in refused.json()["detail"]
    assert send(owner, "/operations/nodes/add", name="build-1", target="a@b", port="many").status_code == 400
    assert saved_nodes(app) == []
