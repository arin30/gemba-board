"""Talk to the factory: the owner's message is stored, the lead's answer streams as server-sent events, and a
gemba-capture block in the answer records a new item in New requests. A new conversation hides the earlier messages."""
from contextlib import closing
import json
import threading
import time

from fastapi.testclient import TestClient

from gemba.agents import factory_chat
from gemba.accounts.access import password_hash
from gemba.pages.web import create_app


class FakeAgentContainer:
    """Answers with the JSON events that `opencode run --format json --thinking` prints."""

    def __init__(self):
        self.prompts = []

    def chat(self, prompt, repository, branch):
        self.prompts.append(prompt)
        capture = '```gemba-capture\n{"title": "Plan the refactor", "detail": "Before 4.0."}\n```'
        for event in [
            {"type": "step_start", "sessionID": "ses_1", "part": {"type": "step-start"}},
            {"type": "reasoning", "sessionID": "ses_1", "part": {"type": "reasoning", "text": "The owner wants a plan."}},
            {"type": "text", "sessionID": "ses_1", "part": {"type": "text", "text": "I record it.\n\n" + capture}},
            {"type": "step_finish", "sessionID": "ses_1", "part": {"type": "step-finish", "reason": "stop"}},
        ]:
            yield json.dumps(event) + "\n"


def test_a_message_streams_the_leads_answer_and_records_the_goal_it_captures(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    ledger, workflow, access = app.state.ledger, app.state.workflow, app.state.access
    workflow.register_project("P", "admin", "register", revision=1, steward="steward", repos=["repo/test"], hosts=["host"])
    ledger.capture("P", "planner", "capture", "Fix the proxy")
    access.enroll("owner", password_hash("long test password"), "P", "owner")
    app.state.factory_host = container = FakeAgentContainer()

    owner = TestClient(app, base_url=origin)
    owner.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})
    csrf = owner.get("/api/factory/talk").json()["csrf"]
    sent = owner.post("/api/factory/talk", data={"csrf": csrf, "key": "talk-1", "body": "Plan a full refactor before 4.0."},
                      headers={"origin": origin})
    assert sent.status_code == 200

    stream = owner.get(f"/factory/talk/{sent.json()['id']}/answer").text
    item = next(w for w in ledger.list_work("P") if w["title"] == "Plan the refactor")
    assert stream.startswith('event: thinking\ndata: "The owner wants a plan."\n\nevent: text\ndata: "I record it.')
    assert f'event: text\ndata: "\\n\\nThe board recorded GF-{item["id"]}: Plan the refactor"\n\nevent: done\n' in stream
    assert item["state"] == "needs_triage"
    assert container.prompts[0].endswith("The owner's new message, which you answer now: Plan a full refactor before 4.0.")
    assert "Fix the proxy" in container.prompts[0]
    # The lead knows which repository the owner means by "the repo".
    assert "works on the repository repo/test." in container.prompts[0]

    messages = app.state.factory_chat.messages("P")
    assert [(m["role"], m["author"]) for m in messages] == [("owner", "owner"), ("lead", "factory-lead")]
    assert messages[1]["thinking"] == "The owner wants a plan."
    assert messages[1]["session"] == "ses_1"
    assert messages[1]["body"].endswith(f"The board recorded GF-{item['id']}: Plan the refactor")

    # The page gets the conversation as data. The lead's answer comes with its formatted form.
    question, answer = owner.get("/api/factory/talk").json()["messages"]
    assert (question["role"], question["body"], question["html"]) == ("owner", "Plan a full refactor before 4.0.", None)
    assert (answer["role"], answer["thinking"]) == ("lead", "The owner wants a plan.")
    assert answer["html"].startswith("<p>I record it.</p><pre>")
    assert answer["html"].endswith(f"<p>The board recorded GF-{item['id']}: Plan the refactor</p>")


def test_a_new_conversation_hides_the_earlier_messages_from_the_page_and_the_lead_and_keeps_them_in_the_database(tmp_path):
    origin = "https://board.example.test"
    app = create_app(root=tmp_path, project="P", origin=origin)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    chat = app.state.factory_chat
    answered = chat.say("P", "owner", "talk-1", "What is active?")
    list(chat.answer("P", answered, FakeAgentContainer()))
    not_answered_yet = chat.say("P", "owner", "talk-2", "What did the review find?")
    owner = TestClient(app, base_url=origin)
    owner.post("/login", data={"name": "owner", "password": "long test password"}, headers={"origin": origin})
    csrf = owner.get("/api/factory/talk").json()["csrf"]

    # The command has the same guard as a message: a post without the form token of the session changes nothing.
    refused = owner.post("/api/factory/talk/clear", data={"csrf": "wrong", "key": "clear-0"}, headers={"origin": origin})
    assert refused.status_code == 403
    assert len(owner.get("/api/factory/talk").json()["messages"]) == 3

    cleared = owner.post("/api/factory/talk/clear", data={"csrf": csrf, "key": "clear-1"}, headers={"origin": origin})
    assert cleared.status_code == 200
    assert owner.get("/api/factory/talk").json()["messages"] == []

    # The lead completes an answer to an earlier message after the clear. That answer is not in the new conversation.
    list(chat.answer("P", not_answered_yet, FakeAgentContainer()))
    assert chat.messages("P") == []

    new = chat.say("P", "owner", "talk-3", "And what waits for me?")
    container = FakeAgentContainer()
    list(chat.answer("P", new, container))
    assert "The conversation so far, oldest first:\n- none\n" in container.prompts[0]
    assert "What is active?" not in container.prompts[0]
    assert [m["body"] for m in chat.messages("P")][0] == "And what waits for me?"
    with closing(app.state.ledger._connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM factory_messages").fetchone()[0] == 6


def test_the_answer_is_stored_when_the_page_closes_the_stream_early(tmp_path):
    app = create_app(root=tmp_path, project="P", origin="https://board.example.test")
    app.state.workflow.register_project("P", "admin", "register", revision=1, steward="steward", repos=["repo/test"], hosts=["host"])
    chat = app.state.factory_chat
    message_id = chat.say("P", "owner", "talk-1", "Plan a full refactor before 4.0.")

    stream = chat.answer_to_the_end("P", message_id, FakeAgentContainer())
    assert next(stream) == ("thinking", "The owner wants a plan.")
    stream.close()  # the page went away after the first piece

    for _ in range(100):
        if len(chat.messages("P")) == 2:
            break
        time.sleep(0.05)
    assert chat.messages("P")[1]["body"].startswith("I record it.")


def test_a_silent_lead_shows_as_waiting_and_a_page_that_connects_again_follows_the_same_answer(tmp_path, monkeypatch):
    # The live fault of 2026-11-30: the lead was silent for minutes, the page's connection broke, and "Ask again"
    # got the error "The factory lead still answers this message".
    monkeypatch.setattr(factory_chat, "WAITING", 0.05)
    app = create_app(root=tmp_path, project="P", origin="https://board.example.test")
    chat = app.state.factory_chat
    message_id = chat.say("P", "owner", "talk-1", "What is active?")

    class SlowContainer(FakeAgentContainer):
        may_answer = threading.Event()

        def chat(self, prompt, repository, branch):
            self.prompts.append(prompt)
            yield json.dumps({"type": "reasoning", "part": {"text": "The owner asks what is active."}}) + "\n"
            self.may_answer.wait(5)
            yield json.dumps({"type": "text", "part": {"text": "Nothing is active."}}) + "\n"

    container = SlowContainer()
    first = chat.answer_to_the_end("P", message_id, container)
    assert next(first) == ("thinking", "The owner asks what is active.")
    event, seconds_since_the_lead_began = next(first)
    assert event == "waiting" and seconds_since_the_lead_began.isdigit()
    first.close()  # the connection of the page broke

    second = chat.answer_to_the_end("P", message_id, container)  # the page connects again
    assert next(second) == ("thinking", "The owner asks what is active.")
    container.may_answer.set()
    assert [e for e in second if e[0] != "waiting"] == [("text", "Nothing is active."), ("done", "")]
    assert len(container.prompts) == 1  # the lead was asked one time


def test_the_leads_markdown_shows_as_safe_html():
    from gemba.pages.chat_format import formatted

    answer = ("## Where things stand\n"
              "The queue is **full**. See [PR 15](https://github.com/example/board/pull/15).\n\n"
              "- Two builds work\n- `GF-208` waits\n\n"
              "| Item | State |\n|---|---|\n| GF-1 | done |\n\n"
              "<script>alert(1)</script>")
    assert formatted(answer) == (
        "<h3>Where things stand</h3>"
        '<p>The queue is <strong>full</strong>. See <a href="https://github.com/example/board/pull/15">PR 15</a>.</p>'
        "<ul><li>Two builds work</li><li><code>GF-208</code> waits</li></ul>"
        "<table><thead><tr><th>Item</th><th>State</th></tr></thead><tbody><tr><td>GF-1</td><td>done</td></tr></tbody></table>"
        "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>")


def test_the_lead_sees_item_detail_session_reports_terminals_usage_queue_and_events(tmp_path):
    app = create_app(root=tmp_path, project="P", origin="https://board.example.test")
    ledger = app.state.ledger
    item = ledger.capture("P", "planner", "capture", "Fix the proxy", detail="The proxy drops long requests.")
    with closing(ledger._connect()) as db, db:
        db.execute("INSERT INTO agent_sessions(project,work_id,name,purpose,tool,state,reason,report,report_status,"
                   "tail,started_at,updated_at) VALUES ('P',?,'gf-1','build','codex','needs_you','Agent blocked',"
                   "'Pull request 1052 has merge conflicts.','blocked','$ git merge-tree dev','t','t')", (item["id"],))
        db.execute("INSERT INTO agent_usage VALUES ('claude',300,97,?,?)", (time.time() + 3600, time.time()))

    system = app.state.factory_chat.system("P")

    assert f"GF-{item['id']} [needs_triage] Fix the proxy" in system
    assert "The proxy drops long requests." in system
    assert "needs_you" in system and "Agent blocked" in system
    assert "Its blocked report: Pull request 1052 has merge conflicts." in system
    assert "The end of its terminal: $ git merge-tree dev" in system
    assert "claude, 300-minute window: 97 % used" in system and "at the ceiling" in system
    assert f"GF-{item['id']} capture by planner" in system


def test_the_lead_sees_the_conversation_so_far_and_a_usage_limit_shows_as_an_error(tmp_path):
    app = create_app(root=tmp_path, project="P", origin="https://board.example.test")
    chat = app.state.factory_chat
    first = chat.say("P", "owner", "talk-1", "What is active?")
    list(chat.answer("P", first, FakeAgentContainer()))
    second = chat.say("P", "owner", "talk-2", "And what waits for me?")

    class LimitedContainer(FakeAgentContainer):
        def chat(self, prompt, repository, branch):
            self.prompts.append(prompt)
            yield json.dumps({"type": "error", "error": {"message": "Free usage limit reached"}}) + "\n"

    container = LimitedContainer()
    events = list(chat.answer("P", second, container))

    assert "The owner: What is active?\nYou: I record it." in container.prompts[0]
    assert events == [("error", "The factory lead did not answer: Free usage limit reached")]
    assert len(chat.messages("P")) == 3  # no answer is stored, so the owner can ask again


def test_the_lead_gives_the_owners_message_to_the_agent_of_an_item_or_writes_it_on_an_item_with_no_agent(tmp_path):
    app = create_app(root=tmp_path, project="P", origin="https://board.example.test")
    ledger, chat = app.state.ledger, app.state.factory_chat
    working = ledger.capture("P", "planner", "capture-1", "Run the trial")
    waiting = ledger.capture("P", "planner", "capture-2", "Change the plan rule")
    with closing(ledger._connect()) as db, db:
        db.execute("INSERT INTO agent_sessions(project,work_id,name,purpose,tool,state,started_at,updated_at) "
                   "VALUES ('P',?,'gf-1','build','codex','working','t','t')", (working["id"],))

    class SendingContainer(FakeAgentContainer):
        def chat(self, prompt, repository, branch):
            blocks = "".join(f'```gemba-message\n{{"item": {n}, "text": "No signature is needed."}}\n```\n'
                             for n in (working["id"], waiting["id"]))
            yield json.dumps({"type": "text", "part": {"text": "I send it.\n\n" + blocks}}) + "\n"

    asked = chat.say("P", "owner", "talk-1", "Tell both agents that no signature is needed.")
    answer = "".join(text for event, text in chat.answer("P", asked, SendingContainer()) if event == "text")

    assert f"The board gave the message to the agent of GF-{working['id']}." in answer
    assert f"GF-{waiting['id']} has no open agent session. The board wrote the message on the item" in answer
    request = chat.autopilot.requests(1)[0]
    assert (request["kind"], request["actor"]) == ("reply", "owner")
    assert request["body"] == "owner wrote through the factory chat: No signature is needed."
    assert [m["body"] for m in ledger.messages("P", waiting["id"])] == [
        "owner wrote through the factory chat: No signature is needed."]
