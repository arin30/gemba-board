"""The forms and the details of the work item page (GET /api/work/{id} in work_routes.py, ui/src/WorkItem.tsx).

The page draws each form from its description here: where it sends, its fields and its buttons. So a form has one
place that names its fields, and the page needs one component for all the forms. Each function gets `can`: the
things that the reader is permitted to do (write, complete, triage, operate, personal)."""

from gemba.work.ledger import PLAN_FIELDS
from gemba.pages.settings_overview import when
from gemba.measures.upstream import public_id


# The name of each state of a work item. Each page shows these names: ui/make_types.py copies them to ui/src/api.ts.
# No agent plans an item in "discovery": a person looks into it, then it goes back to the new requests.
STATE_WORDS = {
    "needs_triage": "New request", "todo": "Open", "discovery": "Needs a look first", "ready": "Ready", "active": "In work",
    "blocked": "Stopped", "backlog": "Waiting", "parked": "On hold", "deferred": "Later", "done": "Completed",
    "declined": "Declined", "duplicate": "Duplicate",
}
# The step of a request on the line that the page draws: New, Plan, Ready, Work, Completed. Other states have no step.
STAGES = {"needs_triage": 0, "discovery": 1, "ready": 2, "active": 3, "done": 4}


# What happened to an item, in everyday words, for the commands that most items have.
HISTORY_WORDS = {
    "capture": "Added", "post_message": "Message", "block": "Stopped by a problem", "schedule": "Dates changed",
    "rewrite": "Text changed", "attach_artifact": "Evidence linked", "resolve_action": "Action closed", "describe_issue": "Issue details saved",
    "agent_action": "The agent asked the owner", "agent_action_done": "Request to the owner closed",
}


def history_text(event):
    """One line of the history. A command with no words here shows its name: 'ci_route_signal' is 'Route signal'."""
    command, payload = event["command"], event["payload"]
    moved = payload.get("state") or payload.get("after")
    if command in ("transition", "autopilot_state") and moved in STATE_WORDS:
        text = f"Moved to: {STATE_WORDS[moved]}"
    elif command == "agent_request":
        text = f"To the agent: {payload['kind']}"
    elif command in HISTORY_WORDS:
        text = HISTORY_WORDS[command]
    else:
        for prefix in ("ci_", "wf_", "qa_"):
            command = command.removeprefix(prefix)
        text = command.replace("_", " ").capitalize()
    if payload.get("duplicate_of"): text += " · duplicate of"
    if payload.get("plan_from"): text += " · uses the plan of"
    return text


def text(name, label, value="", required=True):
    return dict(name=name, label=label, kind="text", value=value or "", required=required)


def long(name, label, value="", required=True):
    return dict(name=name, label=label, kind="long", value=value or "", required=required)


def number(name, label, required=False, value="", min=1):
    """A whole number. `min` is the smallest number that the browser accepts."""
    return dict(name=name, label=label, kind="number", value=str(value), required=required, min=min)


def date_time(name, label):
    """A date and a time. The board reads the value as UTC, and the label says so."""
    return dict(name=name, label=label, kind="time", required=True)


def choice(name, label, options, value=""):
    """`options` holds (value, label) pairs. `value` is the option that the field shows first. Without it, the
    field shows the first option."""
    return dict(name=name, label=label, kind="choice", value=value, options=[dict(value=v, label=l) for v, l in options])


def check(name, label, value="yes", on=False):
    return dict(name=name, label=label, kind="check", value=value, on=on)


def hidden(name, value):
    return dict(name=name, label="", kind="hidden", value=str(value))


def form(title, action, fields, button=None, help=None, buttons=None):
    """`action` is the route that the form sends to. `help` is the section of the Help page about the form."""
    return dict(title=title, action=action, fields=fields, help=help,
                buttons=buttons or [dict(label=button or title)])


def words(name):
    """A field name of the ledger as a label: 'expected_change' is 'Expected change'."""
    return name.replace("_", " ").capitalize()


TRIAGE_NAMES = {
    "ready": "Ready · approve the plan", "needs_triage": "Send back to New requests", "parked": "On hold",
    "discovery": "Needs a look first", "deferred": "Later", "todo": "Make it a to-do",
    "backlog": "Waiting · in the list of its department", "done": "Completed · criteria met", "declined": "Decline",
    "duplicate": "Duplicate of another item",
}


def action_forms(item, action, who, can, step, notice):
    """What the reader can do to close one open action. `step` is from owner_steps (work_view.py), and `notice` is the
    reader's notice for the action."""
    here = f"/work/{item['id']}/actions/{action['id']}"
    kind, mine = action["kind"], action["owner"] == who
    version = hidden("version", action["version"])
    forms = []
    if kind == "agent" and mine and step:
        forms += agent_step_forms(item, here, version, step, can)
    if can["complete"] and notice and not notice["ack"]:
        forms.append(form("Acknowledge notice", here + "/acknowledge", [],
                          help="help-acknowledge-notice"))
    closes_with_evidence = kind in ("blocker", "adoption", "exception", "release") or kind.startswith("path_overlap|")
    if mine and ((can["complete"] and closes_with_evidence) or (can["personal"] and item["kind"] == "todo" and kind == "todo")):
        forms.append(form("Mark done", here + "/complete",
                          [version, text("evidence", "What you did")], help="help-complete-action"))
    if can["complete"] and mine and kind == "wf_invalidation":
        forms.append(form("Verify recovery", here + "/recovery",
                          [text("event", "Protected upstream recovery event")], help="help-verify-recovery"))
    return forms


def agent_step_forms(item, here, version, step, can):
    """The form for the owner's next step on an agent action: decide a proposal, answer, or mark done."""
    if step["do"] == "decide":
        return [form("Approve or decline", here + "/proposal",
                     [version, hidden("work_version", step["work_version"]),
                      long("note", "A change that you want, or your reason", required=False)],
                     buttons=[dict(label="Approve", name="decision", value="approve"),
                              dict(label="Decline", name="decision", value="decline")])]
    if step["do"] == "answer" and can["operate"]:
        # The text of the action names the two choices, so the page shows the two buttons.
        return [form("Send reply", f"/work/{item['id']}/session", [hidden("kind", "reply"), long("body", "Your reply")]),
                form("Mark done", here + "/complete", [hidden("from", "item"), version])]
    if step["do"] == "done":
        return [form("Mark done", here + "/complete", [hidden("from", "item"), version])]
    return []


def session_forms(item, session, reply):
    """The reader's reply and accept for the item's agent. `reply` is False when the answer form of the open action
    already sends the reply."""
    here = f"/work/{item['id']}/session"
    forms = []
    if reply:
        forms.append(form("Send reply", here, [hidden("kind", "reply"), long("body", "Reply to the agent")],
                          help="help-agent-session"))
    if (session["purpose"], session["state"]) == ("build", "finished"):
        forms.append(form("Close the item without publishing", here, [hidden("kind", "accept"), hidden("body", "")]))
    return forms


def stop_form(item):
    return form("Stop the agent", f"/work/{item['id']}/session", [hidden("kind", "stop"), hidden("body", "")])


def triage_form(item, can, *, decisions, departments, triage_owner, plan):
    """The decision on a request: where it goes next. None when the reader cannot decide or no decision is open."""
    if not (can["triage"] and item["kind"] == "request" and decisions):
        return None
    fields = [hidden("version", item["version"]), choice("state", "Decision", [(d, TRIAGE_NAMES[d]) for d in decisions]),
              text("owner", "Owner", triage_owner, required=False), text("reason", "Reason", required=False),
              long("acceptance", "Acceptance criteria", required=False),
              number("duplicate_of", "Duplicate of work item")]
    if departments:
        fields.append(choice("department", "Department, for the decision Waiting", [(d, d) for d in departments]))
    fields.append(text("until", "Date it comes back, for the decision Later (YYYY-MM-DD)", required=False))
    fields.append(number("plan_from", "Reuse the plan approved for work item"))
    fields += [text("plan_" + f, f"Plan · {words(f)}", plan[f] if plan else "", required=False) for f in PLAN_FIELDS]
    return form("Plan or route work", f"/work/{item['id']}/triage", fields, button="Record decision",
                help="help-triage-decision")


def message_form(item, can):
    """A to-do takes a reply from each person who can hold a to-do. Other work takes a message from a maintainer."""
    if item["kind"] == "todo" and can["complete"]:
        return form("Post reply", f"/work/{item['id']}/messages", [long("body", "Reply")], help="help-reply-todo")
    if item["kind"] != "todo" and can["write"]:
        return form("Post message", f"/work/{item['id']}/messages", [long("body", "Message")],
                    help="help-post-message")
    return None


def more_forms(item, who, can, *, issue, delivery, exceptions_to):
    """The forms that an owner uses seldom. The page shows them in one fold."""
    here = f"/work/{item['id']}"
    version = hidden("version", item["version"])
    forms = []
    if can["personal"] and item["kind"] == "todo" and item["owner"] == who:
        done = item["state"] == "done"
        forms.append(form("Reopen the to-do" if done else "Change the to-do", here + "/personal", [
            version, hidden("operation", "reopen" if done else "edit"),
            text("title", "Title", item["title"]), long("detail", "Details", item["detail"], required=False),
        ], button="Reopen to-do" if done else "Save changes", help="help-edit-personal-todo"))
    if can["triage"] and item["kind"] == "request":
        forms += request_triage_forms(item, version, issue, exceptions_to)
    if can["write"]:
        forms.append(form("Link evidence", here + "/artifacts", [
            text("uri", "Location"), text("sha256", "SHA-256 of the file, lowercase hex"), text("scope", "Access scope"),
        ], help="help-link-evidence"))
    if item["kind"] == "request":
        forms += delivery_forms(item, who, can, delivery)
    return forms


def request_triage_forms(item, version, issue, exceptions_to):
    """The forms that a triage owner uses on a request: block it, link work, escalate, and record the intake."""
    here = f"/work/{item['id']}"
    forms = []
    if item["state"] in ("needs_triage", "ready"):
        forms.append(form("Block and assign a resolver", here + "/block", [
            version, text("resolver", "Resolver"), text("next_action", "Next action"),
            text("resume_when", "Resume when"), date_time("due", "Due (UTC)"),
        ], button="Block work", help="help-block-work"))
    if item["state"] == "backlog":
        forms.append(form("Open linked Engineering work", here + "/linked", [
            text("title", "Title"), long("detail", "Detail", required=False),
        ], button="Open linked work", help="help-linked-work"))
        to = f"It goes to {exceptions_to}" if exceptions_to else "It goes to Planning"
        forms.append(form("Escalate an exception", here + "/exception", [
            choice("kind", "Exception", [(k, k.capitalize()) for k in ("policy", "priority", "customer")]),
            text("note", f"What needs deciding · {to}"),
        ], button="Escalate exception", help="help-escalate-exception"))
    issue = issue or {}
    forms.append(form("Record issue intake", here + "/issue", [
        text("shepherd", "Shepherd", issue.get("shepherd")), text("size", "Size", issue.get("size")),
        long("criteria", "Acceptance criteria", issue.get("criteria")),
        long("requirements", "Contributor or hardware requirements", issue.get("requirements")),
    ], button="Record intake", help="help-issue-intake"))
    return forms


def delivery_forms(item, who, can, delivery):
    """The delivery plan of a request, its child work and its closure."""
    here = f"/work/{item['id']}"
    plan, children = delivery["plan"], delivery["children"]
    result = plan["result"] if plan else None
    plan_open = bool(plan) and not result
    before_work = item["state"] in ("needs_triage", "ready", "parked")
    steward = can["complete"] and who == delivery["steward"]
    forms = []
    if can["triage"] and plan and plan["kind"] == "software":
        forms.append(form("Run QA gate on the latest CI checks", here + "/qa-gate", [], help="help-qa-gate"))
    if result and can["complete"]:
        forms.append(form("Record an observation", here + "/observations",
                          [long("observation", "What you observed after delivery")],
                          button="Record observation", help="help-observe-delivery"))
    if can["triage"] and before_work:
        forms += planning_forms(here, plan, result)
    for c in children if plan_open and can["complete"] else []:
        forms += child_forms(here, c, steward)
    if plan_open and steward:
        forms.append(form("Close parent", here + "/close", [
            text("revision", "Integrated revision"), text("acceptance_event", "Protected independent acceptance event"),
            text("delivery_event", "Protected upstream delivery event", required=bool(plan["external"])),
        ], help="help-close-parent"))
    if steward and result and result.get("delivery"):
        forms.append(form("Record a later upstream failure", here + "/invalidate", [
            hidden("revision", result["revision"]), text("event", "Protected signed invalidation event"),
            text("owner", "Remediation owner"), date_time("next_check", "Next check (UTC)"),
        ], button="Open follow-up action", help="help-invalidate-delivery"))
    return forms


def planning_forms(here, plan, result):
    """The forms that plan the delivery of a request before work starts: the plan and its child work."""
    forms = []
    if not plan:
        forms.append(form("Plan delivery", here + "/delivery", [
            choice("kind", "Kind", [("service", "Service"), ("software", "Software")]),
            text("verifier_role", "Independent verifier role"),
            text("repo", "Repository, for software", required=False),
            text("target", "Target branch or release, for software", required=False),
            check("external", "Closure needs an upstream delivery receipt", on=True),
            check("waivers", "Policy allows expiring waivers of required children"),
        ], button="Record delivery plan", help="help-plan-delivery"))
    if not result:
        forms.append(form("Add child work", here + "/children", [
            number("child", "Child work item number", required=True), long("outcome", "Outcome the child must deliver"),
            check("required", "Required for closure", on=True),
        ], button="Add child", help="help-add-child"))
    return forms


def child_forms(here, c, steward):
    """The forms of one child of an open delivery plan: accept it, waive or cancel it, or reopen it."""
    forms = []
    child, accepted = f"{here}/children/{c['child']}", c["state"] == "accepted"
    if not accepted:
        forms.append(form(f"Accept child GF-{c['child']}", child + "/accept", [
            text("revision", "Integrated revision"), text("evidence", "Protected independent review event"),
        ], button="Accept child as independent verifier", help="help-accept-child"))
    if steward and not accepted:
        name = "Waive required child" if c["required"] else "Cancel optional child"
        forms.append(form(f"{name} GF-{c['child']}", child + "/dispose", [
            text("revision", "Integrated revision"), long("reason", "Reason"), text("scope", "Scope"),
            text("expires_at", "Waiver expiry, required children only (ISO date/time with zone)", required=False),
        ], button=name, help="help-dispose-child"))
    if steward and accepted:
        forms.append(form(f"Reopen child GF-{c['child']}", child + "/reopen",
                          [long("reason", "Reason to reopen")], button="Reopen child", help="help-reopen-child"))
    return forms


def child_fact(c):
    """One child of the delivery plan: its outcome, its state and what shows its acceptance or disposal."""
    disposition = c["disposition"]
    proof = c["evidence"] or (disposition and f"{disposition['reason']} · {disposition['issuer']}"
                              + (f" · scope {disposition['scope']}" if disposition.get("scope") else "")
                              + (f" · until {when(disposition['expires_at'])}" if disposition.get("expires_at") else ""))
    return fact(f"Child GF-{c['child']}", f"{c['outcome']} · {'required' if c['required'] else 'optional'} · "
                f"{c['state']} · revision {c['revision'] or 'none'} · {proof or 'no evidence'}", f"/work/{c['child']}")


def notice_text(notice, ago):
    """Where the reader's notice for an action stands, on one line. The notice carries no content. `ago` tells how
    long ago a time was, in words."""
    status = {"held": "Notice held · no qualified delivery channel enabled", "sent": "Sent to ntfy",
              "refused": "Notice not sent · ntfy refused 3 times", "unknown": "Delivery unknown"}.get(notice["status"])
    if not status:
        waits = notice["status"] == "reserved" and notice["channel"] == "ntfy"
        status = "Notice waiting for ntfy" if waits else f"Notice {notice['status']}"
    if notice["last_at"]: status += f" · {when(notice['last_at'])} · {ago(notice['last_at'])} ago"
    if notice["attempts"]: status += f" · {notice['attempts']} of 3 tries"
    if notice["receipt"]: status += f" · Channel receipt {notice['receipt']}"
    if notice["ack"]: status += f" · Acknowledged {notice['ack']}"
    return status


def fact(label, text, href=None, block=False):
    return dict(label=label, text=str(text), href=href, block=block)


def record_rows(item, receipt, linked, delivery):
    """The rows of the Record group of facts()."""
    record = [fact("Owner", item["owner"] or "Needs assignment")]
    record += [fact("Child of", f"GF-{p}", f"/work/{p}") for p in delivery["parents"]]
    record += [fact("Linked Engineering work", f"GF-{w['id']} · {w['state'].replace('_', ' ')}", f"/work/{w['id']}") for w in linked]
    if receipt["next_step"]:
        record.append(fact("Receipt", f"#{receipt['id']} · {receipt['destination']} · Next step: {receipt['next_step']}"))
        # An upstream item keeps its public ID, for example example/project#12.
        upstream = " " + public_id(receipt["source_link"]) if receipt["source"].startswith("upstream ") else ""
        record.append(fact("Source", receipt["source"] + upstream, receipt["source_link"]))
    if item["acceptance"]: record.append(fact("Acceptance criteria", item["acceptance"]))
    return record


def agent_run_rows(item, session, requests):
    """The rows of the Agent run group of facts(): the session, its requests and its screen."""
    rows = [fact("Session", f"{session['purpose'].capitalize()} session {session['name']} · {session['tool'].capitalize()}"
                 + ("" if session["purpose"] == "plan" else f" · branch gf-{item['id']}"))]
    rows += [fact(f"{r['kind'].capitalize()} by {r['actor']} · {when(r['created_at'])}",
                  r["result"] or "Waiting: the autopilot delivers it at its next run with a free agent slot") for r in requests]
    if session["tail"]: rows.append(fact("Screen (last 60 lines)", session["tail"], block=True))
    return rows


def facts(item, *, receipt, linked, issue, proposal, plan, closed_actions,
          artifacts, delivery, session, requests):
    """The details that only some readers need, in groups. The page shows them in one fold."""
    groups = [dict(title="Record", rows=record_rows(item, receipt, linked, delivery))]
    if session:
        groups.append(dict(title="Agent run", rows=agent_run_rows(item, session, requests)))
    if issue:
        groups.append(dict(title="Issue intake", rows=[
            fact("Shepherd", issue["shepherd"]), fact("Size", issue["size"]), fact("Acceptance criteria", issue["criteria"]),
            fact("Contributor or hardware requirements", issue["requirements"])]))
    if proposal:
        groups.append(dict(title="Proposed change", rows=[
            fact(words(f), f"{pair[0] or 'Not set'} → {pair[1]}") for f, pair in proposal.items()]))
    if plan:
        groups.append(dict(title="Approved plan", rows=[fact(words(f), plan[f]) for f in PLAN_FIELDS]))
    if closed_actions:
        groups.append(dict(title="Completed actions", rows=[
            fact(f"{a['state'].capitalize()} · {a['owner'] or a['resolver']}",
                 a["body"] + (f" · {a['evidence']}" if a["evidence"] else "")) for a in closed_actions]))
    if artifacts:
        groups.append(dict(title="Evidence links", rows=[
            fact(f"{a['actor']} · {when(a['created_at'])} · scope {a['scope']}", f"{a['uri']} · SHA-256 {a['sha256']}",
                 a["uri"] if a["uri"].startswith("https://") else None) for a in artifacts]))
    if item["kind"] == "request":
        groups.append(dict(title="Delivery", rows=delivery_rows(delivery)))
    return groups


def delivery_rows(delivery):
    """The rows of the Delivery group of facts()."""
    plan = delivery["plan"]
    if not plan:
        rows = [fact("Plan", "No delivery plan recorded")]
    else:
        rows = [fact("Plan", f"{plan['kind'].capitalize()} delivery · independent verifier role {plan['verifier_role']}"
                     + (f" · {plan['repo']} to {plan['target']}" if plan["repo"] else "")
                     + (" · needs an upstream delivery receipt" if plan["external"] else " · no upstream delivery receipt")
                     + (" · waivers allowed" if plan["waivers"] else " · no waivers"))]
    if plan and (result := plan["result"]):
        rows.append(fact("Closed", f"At revision {result['revision']} by {result['decision_owner']} · independent "
                         f"acceptance {result['independent']}"
                         + (f" · delivery receipt {result['delivery']}" if result.get("delivery") else "")))
        rows += [fact(f"Observed · {o['observer']} · {when(o['observed_at'])}", o["observation"])
                 for o in delivery["observations"]]
    rows += [child_fact(c) for c in delivery["children"]]
    return rows
