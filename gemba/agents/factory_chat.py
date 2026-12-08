"""Talk to the factory (docs/autopilot-factory.md, section 2): the owner's messages to the factory lead, and its answers.

The lead is a cheap model through opencode in the agent container (gemba-session chat): the owner chose it,
because questions need no strong model. The work it records goes to the autopilot's stronger models. Each turn gives
the lead the board's state now and the conversation's newest messages. The owner can start a new conversation: the earlier
messages stay in the database, and the page and the lead do not get them again. The lead records a goal by ending its answer
with a gemba-capture block; the board adds each one to New requests, and the autopilot plans, splits, schedules and
builds it. With a gemba-message block, the lead gives the owner's message to the agent of an item. The lead can read the
files of the agent container that its folder links to, and it cannot change them (gemba-session chat)."""
import json
import re
import threading
import time
from contextlib import closing

from gemba.agents.autopilot import LEAD, OPEN_STATES, HostError
from gemba.work.ledger import LedgerConflict, LedgerInvalid
from gemba.work.roadmap import plan_order

CLOSED = ("done", "declined", "duplicate")
_SCHEMA = """CREATE TABLE IF NOT EXISTS factory_messages(
  id INTEGER PRIMARY KEY, project TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('owner','lead')),
  author TEXT NOT NULL, body TEXT NOT NULL, thinking TEXT NOT NULL DEFAULT '', session TEXT NOT NULL DEFAULT '',
  reply_to INTEGER, created_at TEXT NOT NULL)"""
CAPTURE = re.compile(r"```gemba-capture\s*\n(.*?)\n```", re.S)
MESSAGE = re.compile(r"```gemba-message\s*\n(.*?)\n```", re.S)
SYSTEM = """You are the factory lead of the Gemba board, the owner's software factory. The owner leads the factory. The agents \
do 90 to 95 % of the work: they plan, split, schedule, build, review and merge the board's items (GF-<id>), and they \
ask the owner only direction questions.

The owner talks to you to ask what the factory does, to raise concerns and to give goals. Answer as an engineering lead: \
short, plain and specific, with the item numbers. Use the board state below: the board gives it to you again, fresh, \
with each message. It holds the items with their detail, the agent sessions with their reports and the end of their \
terminals, the plan usage, the autopilot's queue, My actions and the newest board events. When it does not tell you \
something, look in the files before you say so. Write in ASD-STE100 Simplified Technical English: short sentences, \
active voice.

You can read files, and you cannot change them. Your folder holds these links: "repositories" (the files of each \
project, as they are on GitHub now), "worktrees" (the worktree of each agent session, by session name, such as gf-12 or gf-12-plan), \
"sessions" (the folder of each agent session, with its prompt and its report) and "srv" (shared files, such as a \
plan). Name the file and the line that you used. Do not copy a secret or the text of a recorded chat into your answer.

Only when the owner's new message tells you in plain words to record, add or create an item, end your answer with one \
block for each new item:
```gemba-capture
{{"title": "<at most 120 characters>", "detail": "<what the owner asked for, why, and what done means>"}}
```
The board adds each block to New requests, and the autopilot then plans, splits, schedules and builds it.

Only when the owner's new message tells you in plain words to tell an agent something, or to send it a message, end your \
answer with one block for each item:
```gemba-message
{{"item": <the number of the GF item>, "text": "<the owner's message to the agent: what to do and why>"}}
```
The board gives the text to the item's open agent session as the owner's reply, and that reply closes the owner's open \
actions of the item. When the item has no open session, the board writes the text on the item, and the next plan \
session of the item reads it.

A question, a worry or a request for your opinion is not such an order: answer it without a block, and ask the owner if \
the owner wants an item or a message. You cannot change the board in other ways.

{repository}

The board at {now}:
{state}"""
HISTORY = 12  # the conversation's newest messages that each turn sends again
WAITING = 10  # seconds of silence from the lead before the page gets a "waiting" event


class FactoryChat:
    def __init__(self, ledger, autopilot):
        self.ledger = ledger
        self.autopilot = autopilot
        # The messages that the lead answers now: for each, when the lead began and the events of its answer so far.
        self._answering, self._pieces = {}, threading.Condition()
        with closing(ledger._connect()) as db, db:
            db.execute(_SCHEMA)

    def messages(self, project, limit=200):
        """The newest messages of the conversation now, oldest first. An answer to a message that clear() set aside
        is not a part of it, also when the lead completed that answer after the clear."""
        with closing(self.ledger._connect()) as db:
            cleared = self._cleared(db, project)
            rows = db.execute("SELECT * FROM factory_messages WHERE project=? AND id>? AND COALESCE(reply_to,id)>? "
                              "ORDER BY id DESC LIMIT ?", (project, cleared, cleared, limit)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def clear(self, project, actor, key):
        """Starts a new conversation. The earlier messages stay in the database, but the page does not show them
        and the lead does not get them again. The command's event records the ID of the last message set aside."""
        with closing(self.ledger._connect()) as db:
            through = db.execute("SELECT COALESCE(MAX(id),0) FROM factory_messages WHERE project=?", (project,)).fetchone()[0]
        self.ledger._command(project, actor, key, "factory_clear", dict(through=through), lambda conn, now: (None, {}))

    def _cleared(self, db, project):
        """The ID of the last message that clear() set aside; 0 when the conversation was never cleared."""
        return db.execute("SELECT COALESCE(MAX(json_extract(payload,'$.through')),0) FROM events "
                          "WHERE project=? AND work_id IS NULL AND command='factory_clear'", (project,)).fetchone()[0]

    def say(self, project, actor, key, text):
        """Records the owner's message; returns its ID. The answer streams from answer()."""
        text = text.strip()[:16384]
        if not text:
            raise ValueError("Write a message")

        def apply(conn, now):
            row = conn.execute("INSERT INTO factory_messages(project,role,author,body,created_at) VALUES (?,?,?,?,?)",
                               (project, "owner", actor, text, now))
            return None, {"id": row.lastrowid}

        return self.ledger._command(project, actor, key, "factory_message", dict(body=text), apply)["id"]

    def system(self, project):
        """The lead's instructions, with the board's state now: what the board pages show the owner, in text."""
        lines = self._factory(project) + [""] + self._items(project) + [""] + self._sessions(project)
        lines += ["", "Open actions that wait for the owner (My actions):"]
        lines += [f"- GF-{a['work_id']}: {a['body'][:600]}" for a in self.ledger.list_actions(project)
                  if a["state"] == "open"] or ["- none"]
        lines += ["", "The newest board events, newest first:"]
        with closing(self.ledger._connect()) as db:
            events = db.execute("SELECT created_at,work_id,actor,command,json_extract(payload,'$.state') AS state,"
                                "json_extract(payload,'$.reason') AS reason FROM events WHERE project=? AND work_id IS NOT NULL "
                                "ORDER BY id DESC LIMIT 60", (project,)).fetchall()
        lines += [f"- {e['created_at'][:16]} GF-{e['work_id']} {e['command']} by {e['actor']}"
                  + (f" → {e['state']}" if e["state"] else "") + (f": {e['reason'][:200]}" if e["reason"] else "")
                  for e in events] or ["- none"]
        repository, branch = self.autopilot.target(project)
        # Without this, the lead explained the Gemba board itself when the owner asked about "the repo" (2026-12-08).
        named = (f'The factory of this project works on the repository {repository}. Its work branch is {branch}. The '
                 f'files of that branch are in the folder repositories/{repository}. When the owner says "the repo", '
                 '"the code" or "the project", the owner means that repository, and not the Gemba board.'
                 if repository else "This project has no repository yet. The owner gives it one on the Settings page.")
        return SYSTEM.format(now=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), state="\n".join(lines),
                             repository=named)

    def _factory(self, project):
        """The autopilot's settings, the agents' plan usage and the autopilot's queue."""
        settings, usage = self.autopilot.settings(project), self.autopilot.usage()
        lines = [f"Autopilot: {'on' if settings['enabled'] else 'off'}, at most {settings['max_sessions']} sessions.",
                 f"Plan usage (the autopilot starts no session on a tool at {usage['ceiling']} % or more; "
                 f"it warns at {usage['warning']} %):"]
        for r in usage["readings"]:
            if not r["current"]:
                lines.append(f"- {r['tool']}, {r['window_minutes']}-minute window: unknown, the last reading's window ended")
                continue
            resets = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(r["resets_at"]))
            mark = " (at the ceiling: no new sessions)" if r["limited"] else " (warning)" if r["warning"] else ""
            lines.append(f"- {r['tool']}, {r['window_minutes']}-minute window: {r['used_percent']:.0f} % used, "
                         f"resets {resets}{mark}")
        if not usage["readings"]:
            lines.append("- no readings yet")
        lines += ["", "The autopilot's queue: the work it starts next, in order, when a session slot is free:"]
        lines += [f"- {purpose} GF-{w['id']}: {w['title']}" for purpose, w in self.autopilot.queue(project)[:30]] or ["- empty"]
        return lines

    def _items(self, project):
        """The open items in roadmap order, with their detail; deferred items by title; the newest closed items."""
        dates = self.ledger.work_dates(project)
        work = self.ledger.list_work(project)
        lines = ["Open items, in roadmap order (the autopilot takes work in this order):"]
        for w in sorted((w for w in work if w["state"] not in CLOSED + ("deferred",)), key=plan_order(dates)):
            day = dates.get(w["id"], {})
            when = ", ".join(f"{k} {day[k]}" for k in ("start", "target") if day.get(k))
            lines.append(f"- GF-{w['id']} [{w['state']}] {w['title']}" + (f" ({when})" if when else ""))
            if w["detail"].strip():
                lines.append("  " + " ".join(w["detail"].split())[:500])
        lines += ["", "Deferred items, by title:"]
        lines += [f"- GF-{w['id']} {w['title']}" for w in work if w["state"] == "deferred"] or ["- none"]
        lines += ["", "The newest closed items, newest first:"]
        closed = sorted((w for w in work if w["state"] in CLOSED), key=lambda w: w["updated_at"], reverse=True)
        lines += [f"- GF-{w['id']} [{w['state']}] {w['title']}" for w in closed[:30]] or ["- none"]
        return lines

    def _sessions(self, project):
        """The open agent sessions with their reports, and the end of the terminal of each one that works or waits."""
        lines = ["Agent sessions now, newest first:"]
        for s in self.autopilot.sessions(project):
            since = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(s["since"])) if s["since"] else s["started_at"][:16]
            lines.append(f"- GF-{s['work_id']} {s['purpose']} by {s['tool']}: {s['state']} since {since}"
                         + (f", {s['reason']}" if s["reason"] else "")
                         + (f". Merged: {', '.join(s['merged'])}" if s["merged"] else ""))
            if s["report"].strip():
                lines.append(f"  Its {s['report_status'] or 'latest'} report: " + " ".join(s["report"].split())[:1200])
            if s["state"] in ("working", "needs_you") and s["tail"].strip():
                lines.append("  The end of its terminal: " + " ".join(s["tail"].split())[-800:])
            for r in self.autopilot.requests(s["id"]):
                if not r["done_at"]:
                    lines.append(f"  Not delivered yet: {r['actor']}'s {r['kind']}: {r['body'][:300]}")
        if len(lines) == 1:
            lines.append("- none")
        lines += ["", "The newest merged pull requests:"]
        lines += [f"- GF-{m['work_id']} at {m['at'][:16]}: {m['url']}" for m in self.autopilot.merges(project, limit=15)] or ["- none"]
        return lines

    def answer_to_the_end(self, project, message_id, host):
        """answer() in its own thread: the lead's answer is stored even when the page closes the stream early.
        A page that asks while the lead still answers gets the same answer from its start, not a second paid answer.
        While the lead is silent, the page gets ("waiting", seconds since the lead began) every WAITING seconds:
        the page tells the owner that the lead works, and no proxy closes a connection that carries no data."""
        with self._pieces:
            if message_id not in self._answering:
                self._answering[message_id] = (time.monotonic(), [])
                threading.Thread(target=self._answer_in_thread, args=(project, message_id, host), daemon=True).start()
            began, events = self._answering[message_id]
        sent = 0
        while True:
            with self._pieces:
                self._pieces.wait_for(lambda: len(events) > sent, timeout=WAITING)
                new = events[sent:]
            if not new:
                yield "waiting", str(round(time.monotonic() - began))
            for event in new:
                if event is None:
                    return
                yield event
            sent += len(new)

    def _answer_in_thread(self, project, message_id, host):
        """Adds each event of answer() to the events of this message, then None as the end."""
        events = self._answering[message_id][1]

        def add(event):
            with self._pieces:
                events.append(event)
                self._pieces.notify_all()

        try:
            for event in self.answer(project, message_id, host):
                add(event)
        except Exception as exc:  # the page must get an end event, whatever went wrong
            add(("error", f"The factory lead did not answer: {type(exc).__name__}"))
        finally:
            with self._pieces:
                del self._answering[message_id]  # the next page that asks starts a new answer, or gets the stored one
                events.append(None)
                self._pieces.notify_all()

    def answer(self, project, message_id, host):
        """The lead's answer to one of the owner's messages, as (event, text) pairs: "thinking" and "text" pieces as they
        stream, then "done", or "error". An answer already stored is sent again whole, and the lead is not asked."""
        with closing(self.ledger._connect()) as db:
            asked = db.execute("SELECT * FROM factory_messages WHERE project=? AND id=? AND role='owner'",
                               (project, message_id)).fetchone()
            stored = db.execute("SELECT * FROM factory_messages WHERE project=? AND reply_to=?",
                                (project, message_id)).fetchone()
            cleared = self._cleared(db, project)
            earlier = db.execute("SELECT role,body FROM factory_messages WHERE project=? AND id<? AND id>? "
                                 "AND COALESCE(reply_to,id)>? ORDER BY id DESC LIMIT ?",
                                 (project, message_id, cleared, cleared, HISTORY)).fetchall()
        if asked is None:
            yield "error", "No such message"
            return
        if stored is not None:
            if stored["thinking"]:
                yield "thinking", stored["thinking"]
            yield "text", stored["body"]
            yield "done", ""
            return
        prompt = [self.system(project), "", "The conversation so far, oldest first:"]
        prompt += [f"{'The owner' if m['role'] == 'owner' else 'You'}: {m['body'][:3000]}" for m in reversed(earlier)] or ["- none"]
        prompt += ["", f"The owner's new message, which you answer now: {asked['body']}"]
        thinking, text, session, failure = [], [], "", ""
        try:
            for line in host.chat("\n".join(prompt), *self.autopilot.target(project)):  # opencode's JSON events: one finished part in each
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                session = event.get("sessionID") or session
                part = event.get("part") or {}
                if event.get("type") == "reasoning" and part.get("text"):
                    thinking.append(part["text"])
                    yield "thinking", part["text"]
                elif event.get("type") == "text" and part.get("text"):
                    text.append(part["text"])
                    yield "text", part["text"]
                elif event.get("type") == "error":  # a usage limit, say
                    failure = str((event.get("error") or {}).get("message") or "unknown error")
        except HostError as exc:
            yield "error", f"The factory lead did not answer: {failure or exc}"
            return
        if failure and not text:
            yield "error", f"The factory lead did not answer: {failure}"
            return
        notes = self._capture(project, message_id, "".join(text))
        notes += self._send(project, message_id, asked["author"], "".join(text))
        for note in notes:
            yield "text", note
        body = "".join(text) + "".join(notes)

        def apply(conn, now):
            conn.execute("INSERT INTO factory_messages(project,role,author,body,thinking,session,reply_to,created_at) "
                         "VALUES (?,?,?,?,?,?,?,?)", (project, "lead", LEAD, body, "".join(thinking), session, message_id, now))
            return None, {}

        try:
            self.ledger._command(project, LEAD, f"factory-answer-{message_id}", "factory_answer",
                                 dict(reply_to=message_id, body=body), apply)
        except LedgerConflict:
            pass  # a second page asked the same question at the same time, and its answer is the stored one
        yield "done", ""

    def _capture(self, project, message_id, text):
        """Adds each gemba-capture block of the answer to New requests; returns a note for each block."""
        notes = []
        for n, block in enumerate(CAPTURE.findall(text), 1):
            try:
                item = json.loads(block)
                work = self.ledger.capture(project, LEAD, f"factory-{message_id}-capture-{n}", str(item["title"]),
                                           detail=str(item.get("detail", "")), source="Talk to the factory")
                notes.append(f"\n\nThe board recorded GF-{work['id']}: {work['title']}")
            except (ValueError, KeyError, TypeError, LedgerInvalid) as exc:
                notes.append(f"\n\nThe board could not record block {n}: {exc}")
        return notes

    def _send(self, project, message_id, owner, text):
        """Gives each gemba-message block of the answer to the agent of its item, in the name of the owner who asked;
        returns a note for each block. The owner's message told the lead to send it (see SYSTEM)."""
        notes = []
        for n, block in enumerate(MESSAGE.findall(text), 1):
            key = f"factory-{message_id}-message-{n}"
            try:
                message = json.loads(block)
                work_id, body = int(message["item"]), f"{owner} wrote through the factory chat: {message['text']}"
                if any(s["state"] in OPEN_STATES for s in self.autopilot.sessions(project, work_id)):
                    self.autopilot.ask(project, work_id, owner, key, "reply", body)
                    notes.append(f"\n\nThe board gave the message to the agent of GF-{work_id}. "
                                 "The autopilot delivers it at its next step.")
                else:
                    self.ledger.post_message(project, owner, key, work_id, body)
                    notes.append(f"\n\nGF-{work_id} has no open agent session. The board wrote the message on the "
                                 "item, and the next plan session of the item reads it.")
            except (ValueError, KeyError, TypeError) as exc:  # LedgerConflict and LedgerInvalid too
                notes.append(f"\n\nThe board could not send message {n}: {exc}")
        return notes
