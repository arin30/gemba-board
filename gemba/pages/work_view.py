"""What the routes of the work pages read and share (work_routes.py): the rows of the work lists, the reader's
open actions, the parts of the item page and the receipt of a save.

Each function that reads the records takes the shared parts of the board (board.py) or the request.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import html
import re
import textwrap
from urllib.parse import urlencode

from fastapi import HTTPException
from fastapi.responses import RedirectResponse

from gemba.agents.autopilot import is_proposal
from gemba.measures.upstream import public_id
from gemba.pages import settings_overview, work_item
from gemba.pages.board import TEMPLATES, overdue, waited
from gemba.work import escalation
from gemba.work.direction import DOING, standing
from gemba.work.ledger import PLAN_FIELDS, TRIAGE_DECISIONS, LedgerNotFound, receipt
from gemba.work.personal import is_personal


def work_in_view(records, view, who):
    """The work records that a view of the Work page lists: "triage", "completed" or "actions"."""
    if view == "triage":
        return [r for r in records if r["state"] == "needs_triage"]
    if view == "completed":
        return [r for r in records if r["kind"] == "todo" and r["owner"] == who and r["state"] == "done"]
    return [r for r in records if r["owner"] == who and r["state"] not in ("done", "declined", "duplicate")]

# A triage move the receipt can undo (F-27): between Needs triage and one of these, either way, when it changed only
# the state. Ready is an approval, and a to-do, a duplicate or Later (with its date) carries more than its state, so
# none of them is undone. No item can move to On hold any more, so a move out of it cannot be undone either.
UNDOABLE_TRIAGE = {"discovery", "backlog", "declined"}

def undoable(before, after):
    return {before, after} - {"needs_triage"} <= UNDOABLE_TRIAGE and "needs_triage" in (before, after) and before != after

def action_result(action):
    """What a save did to an action: '<action>: done', or still open with its next review."""
    if action["state"]=="done":
        return f"{action['body']}: done"
    return f"{action['body']}: still open"+(f", next review due {settings_overview.when(action['due_at'])}" if action["due_at"] else "")


def action_notes(action,notice):
    """The notes under an open action on its item page. `notice` is the reader's notice of the action, or None."""
    notes=[]
    # The request of an agent is done on the item page, and its "done when" says only that.
    if action["resume_when"] and action["kind"]!="agent": notes.append(f"Done when: {action['resume_when']}")
    if action["evidence"]: notes.append(f"Last evidence: {action['evidence']}")
    if notice is not None: notes.append(work_item.notice_text(notice,waited))
    return notes

def owner_steps(board,project,actions):
    """What the owner does to close each open action, so My actions shows it in one line with its buttons:
    approve or decline a proposal, answer a question, or mark the action done.
    An action with its own result form ("form") is completed on its item page."""
    waiting={s["work_id"] for s in board.autopilot.sessions(project) if s["state"]=="needs_you"}
    steps={}
    for a in actions:
        work=board.ledger.get_work(project,a["work_id"])
        if a["kind"]=="agent" and is_proposal(work): steps[a["id"]]=dict(do="decide",work_version=work["version"])
        elif a["kind"]=="agent" and a["work_id"] in waiting: steps[a["id"]]=dict(do="answer")
        elif a["kind"] in ("agent","todo","blocker","adoption","exception","release") or a["kind"].startswith("path_overlap|"):
            steps[a["id"]]=dict(do="done")
        else: steps[a["id"]]=dict(do="form")
    return steps

def open_work(board,project,records):
    """The rows of a work list (page_api.OpenWork). Each row names the newest open action on its work item;
    the item page shows the same actions to readers."""
    next_action={}
    for a in board.ledger.list_actions(project):
        if a["state"]=="open": next_action.setdefault(a["work_id"],a)
    def step(a):
        return {"body":a["body"],"owner":a["owner"] or a["resolver"],"due":settings_overview.when(a["due_at"]),"overdue":overdue(a["due_at"]),"resume_when":a["resume_when"]}
    return [{"id":r["id"],"title":r["title"],"kind":r["kind"],"state":r["state"],"owner":r["owner"],
             "changed":settings_overview.when(r["updated_at"]),"next":step(next_action[r["id"]]) if r["id"] in next_action else None,
             # An upstream item keeps its public ID and the link to where it is reviewed (PRD 82).
             "upstream":f"{r['source'].removeprefix('upstream ')} {public_id(r['origin'])}" if r["source"].startswith("upstream ") else None,
             "upstream_href":r["origin"] if r["source"].startswith("upstream ") else None} for r in records]

def agent_sessions(board,project):
    """The open agent sessions as a page lists them (page_api.AgentSession): the step, the state in everyday words
    and the start of the latest report."""
    states={"working":"Working","needs_you":"Waiting for you","finished":"Finished"}
    return [{"work_id":s["work_id"],"merged":s["merged"],"step":f"{s['purpose'].capitalize()} · {s['tool']}",
             "state":"Your reply waits for a free agent slot" if s["reply_waits"] else states.get(s["state"],s["state"]),
             "report_status":s["report_status"] or None,
             "report":textwrap.shorten(s["report"].strip().split("\n\n",1)[0],240,placeholder="…") or None}
            for s in board.autopilot.sessions(project)]

def receipt_json(request):
    """The receipt of the reader's last save, for a page that React draws (page_api.Saved)."""
    saved=saved_receipt(request)
    if not saved: return None
    result=action_result(saved["action"]) if saved["action"] else None
    # Undo (F-27) sends the state before the last triage move back through the same triage form; the version
    # makes the board refuse it if anyone has moved the item since.
    undo=None
    if saved["undo"]:
        fields=dict(version=saved["version"],state=saved["undo"],acceptance=saved["acceptance"],reason="Undo")
        undo={"route":f"/work/{saved['id']}/triage","fields":[{"name":k,"value":str(v)} for k,v in fields.items()],"before":saved["undo"]}
    return {"work_id":saved["id"],"title":saved["title"],"state":saved["state"],"next_step":saved["next_step"],
            "result":result,"undo":undo,"no_undo":saved["no_undo"]}

def reader_step(action,step,can_close,can_answer):
    """What My actions lets this reader do with an open action. `step` is the step of its owner (owner_steps)."""
    if not can_close: return "form"
    if step=="done" and action["kind"]!="agent": return "report"
    if step=="answer" and not can_answer: return "form"
    return step

def reader_actions(board,project,who):
    """The reader's open actions, and those offered to them as a notice backup (PRD 175), soonest due first."""
    offered=board.workflow.backup_offers(project,who)
    return sorted((a for a in board.ledger.list_actions(project)
                   if a["state"]=="open" and (a["owner"]==who or a["id"] in offered)),key=by_due)

def my_actions(board,project,who):
    """The reader's open actions, and those offered to them as a notice backup (PRD 175), soonest due first
    (page_api.MyAction)."""
    actions=reader_actions(board,project,who)
    steps=owner_steps(board,project,actions)
    notices={a["id"]:n for a in actions for n in board.workflow.notice_status(project,a["id"]) if n["recipient"]==who}
    can_close,can_answer=board.editable(who,project,"own_action"),board.editable(who,project,"operate")
    def do(a):
        return reader_step(a,steps[a["id"]]["do"],a["owner"]==who and can_close,can_answer)
    rows=[]
    for a in actions:
        # templates/notice_state.html has the words of the notice line; the item page shows the same line.
        line=TEMPLATES.get_template("notice_state.html").render(a=a,notices=notices)
        notice=" ".join(html.unescape(re.sub(r"<[^>]+>","",line)).split())  # React gets the text without the tags
        rows.append({"id":a["id"],"version":a["version"],"work_id":a["work_id"],"title":board.ledger.get_work(project,a["work_id"])["title"],
                     "body":a["body"],"do":do(a),"work_version":steps[a["id"]].get("work_version"),
                     "backup_for":a["owner"] if a["owner"]!=who else None,
                     "due":settings_overview.when(a["due_at"]) or None,"overdue":overdue(a["due_at"]),"waiting":waited(a["created_at"]),
                     "resume_when":a["resume_when"] or None,"evidence":a["evidence"] or None,"notice":notice or None})
    return rows

def inventories(board,project):
    """The lists of GitHub issues that are Ready and that nobody took (page_api.Inventory), for Needs triage."""
    lists=[]
    feed=board.passive_feed(project,"github_ready")
    status=feed["status"].capitalize()+(f" · {feed['last_error']}" if feed["last_error"] else "")
    if feed["observed_at"]: status+=f" · Last reading {settings_overview.when(feed['observed_at'])}"
    data=feed["data"]
    if data: status+=f" · {data['repo']} · {data['target']} · {len(data['items'])} of {data['scoped_issue_count']} issues are Ready and not taken"
    lists.append({"title":"Ready on GitHub","status":status,
                  "issues":[{"number":row["number"],"title":row["title"],"href":f"https://github.com/{data['repo']}/issues/{row['number']}"}
                            for row in (data["items"] if data else [])]})
    return lists

def floor_attention(board,project):
    """What the floor opens with: feeds past their freshness window. Nothing when all is well (U-11, U-47)."""
    attention=[]
    feeds={"github_checks":"GitHub checks","github_ready":"GitHub Ready issues","github_repo":"GitHub repository","sonar":"Sonar analysis"}
    for source,name in feeds.items():
        feed=board.passive_feed(project,source)
        if feed["status"]=="stale":
            attention.append({"mark":"Old data","text":f"{name} · last good reading {settings_overview.when(feed['observed_at']) or 'none'}"
                              +(f" · {feed['last_error']}" if feed["last_error"] else "")})
    return attention

def floor_progress(board,project,every,sessions):
    """What the agents finished and what comes next, for the Factory floor (page_api.Floor)."""
    reports,merges=board.autopilot.reports(project,100),board.autopilot.merges(project,100)
    where=standing(every,sessions,reports,merges,board.autopilot.queue(project))
    day_ago=datetime.now(timezone.utc)-timedelta(days=1)
    finished_day=(sum(r["report_at"]>day_ago.timestamp() for r in reports)
                  +sum(datetime.fromisoformat(m["at"])>day_ago for m in merges))
    return {"finished_day":finished_day,
            "finished":[{**f,"work_id":f["id"],"at":settings_overview.when(f["at"].isoformat())} for f in where["finished"]],
            "next":[{**n,"work_id":n["id"]} for n in where["next"]],"deferred":where["deferred"]}

def floor_records(every,who,actions,mine):
    """The open work of the Factory floor. With "mine": the work that the reader owns or holds an open action on
    (U-05)."""
    records=[r for r in every if r["state"] not in ("done","declined","duplicate")]
    if not mine: return records
    held={a["work_id"] for a in actions}
    return [r for r in records if r["owner"]==who or r["id"] in held]

def floor_working(sessions,titles,show_tool):
    """The sessions that work now. Only a reader with the "operate" grant sees which tool an agent uses, as on
    the Departments page."""
    return [{"work_id":s["work_id"],"title":titles.get(s["work_id"],f"GF-{s['work_id']}"),
             "doing":DOING[s["purpose"]],
             "tool":s["tool"].capitalize() if show_tool else None,
             "working_for":waited(s["started_at"])}
            for s in sessions if s["state"]=="working"]

def floor_decisions(actions,titles):
    """The decisions that wait for the reader. A to-do is not a decision."""
    return [{"body":a["body"],"work_id":a["work_id"],"title":titles[a["work_id"]],"due":settings_overview.when(a["due_at"]),
             "overdue":overdue(a["due_at"]),"waiting":waited(a["created_at"])} for a in actions if a["kind"]!="todo"]

def by_due(action):
    """Soonest due first, unscheduled last, then oldest first. Writers store due times with Z or +00:00."""
    due=datetime.fromisoformat(action["due_at"]) if action["due_at"] else datetime.max.replace(tzinfo=timezone.utc)
    return (due,action["id"])

def saved_receipt(request):
    """The last save, named by ?saved=<work id> and for an action result &action=<action id> (FLOW-UX-07)."""
    board=request.app.state.board
    project=request.state.project
    number=request.query_params.get("saved","")
    if not re.fullmatch("[1-9][0-9]{0,17}",number): return None
    try: rec=board.ledger.get_work(project,int(number))
    except LedgerNotFound: return None
    action=next((a for a in board.ledger.list_actions(project)
                 if str(a["id"])==request.query_params.get("action") and a["work_id"]==rec["id"]),None)
    # ?undo=<state> names the state the last triage move left; the receipt offers it only while the move can be undone.
    undo=request.query_params.get("undo","")
    return dict(receipt(rec),title=rec["title"],state=rec["state"],action=action,version=rec["version"],
                acceptance=rec["acceptance"],undo=undo if undoable(undo,rec["state"]) else None,
                no_undo=request.query_params.get("no_undo")=="1")

def after_triage(board,project,work_id,undo=None,no_undo=False):
    """A triage decision opens the oldest request still awaiting triage, or the empty list (F-10)."""
    waiting=[w["id"] for w in board.ledger.list_work(project) if w["state"]=="needs_triage" and w["kind"]=="request" and w["id"]!=work_id]
    saved=dict(saved=work_id)
    if undo: saved["undo"]=undo
    if no_undo: saved["no_undo"]=1
    saved=urlencode(saved)
    return RedirectResponse(f"/work/{min(waiting)}?{saved}" if waiting else f"/?view=triage&{saved}",303)

def item_can(board,project,rec,who):
    """What the reader may do on the item page."""
    return dict(write=board.editable(who,project,"write"),complete=board.editable(who,project,"own_action"),
                triage=board.editable(who,project,"triage"),operate=board.editable(who,project,"operate"),
                personal=is_personal(rec,who) and board.editable(who,project,"own_action"))

def triage_owner(board,project,rec,who):
    """Triage suggests the item's owner only while they can still read the project; the decision would refuse
    anyone else."""
    return rec["owner"] if rec["owner"] and board.access.allows(rec["owner"],project,"read") else who

def item_head(rec):
    """The top of the item page: what the item is and where it stands."""
    return {"id":rec["id"],"title":rec["title"],"detail":rec["detail"] or "",
            "kind":"Personal to-do" if rec["kind"]=="todo" else rec["kind"].capitalize(),
            "where":work_item.STATE_WORDS.get(rec["state"],rec["state"]),
            "stage":work_item.STAGES.get(rec["state"]) if rec["kind"]=="request" else None}

def item_history(events):
    """The item's events, the newest first."""
    return [{"text":work_item.history_text(e),"linked":e["payload"].get("duplicate_of") or e["payload"].get("plan_from"),
             "who":e["actor"],"when":settings_overview.when(e["created_at"])} for e in reversed(events)]

def item_facts(board,project,rec,actions,session,issue,plan,delivery):
    """The details of the item page (work_item.facts)."""
    number=rec["id"]
    return work_item.facts(rec,receipt=receipt(rec),
        issue=issue,plan=plan,delivery=delivery,session=session,
        # A department case: the Engineering work opened from it.
        linked=[w for w in board.ledger.list_work(project) if w["origin"]==f"case/{number}"],
        proposal=board.ledger.proposed_change(project,number),closed_actions=[a for a in actions if a["state"]!="open"],
        artifacts=board.ledger.artifacts(project,number),
        requests=board.autopilot.requests(session["id"]) if session else [])

def exceptions_receiver(board,project):
    """Who receives the exceptions of a department case (PRD 101)."""
    with closing(board.ledger._connect()) as db:
        return escalation.current(db,project)

def item_notices(board,project,who,actions):
    """The reader's notice of each action that they own or that is offered to them as a notice backup."""
    offered=board.workflow.backup_offers(project,who)
    return {a["id"]:n for a in actions if a["owner"]==who or a["id"] in offered
            for n in board.workflow.notice_status(project,a["id"]) if n["recipient"]==who}

def item_decisions(board,project,rec,open_actions):
    """The triage decisions that the ledger accepts from the item's state, and the departments a backlog can go to."""
    decisions=[d for d in TRIAGE_DECISIONS.get(rec["state"],()) if not (d in ("todo","done") and rec["ever_ready"])]
    # An open blocker holds a blocked item (CONTROLS-03).
    if rec["state"]=="blocked" and open_actions: decisions=[]
    # A backlog belongs to a registered department; with none registered there is nowhere to route it.
    departments=[d["role"] for d in board.workflow.floor(project)] if "backlog" in decisions else []
    if not departments: decisions=[d for d in decisions if d!="backlog"]
    return decisions,departments

def agent_panel(rec,session,who,can,open_actions,steps):
    """The item's newest agent session as the item page shows it, and the form that stops it."""
    report,_,report_more=session["report"].strip().partition("\n\n")
    # The answer form of the reader's open action sends the reply, so the page does not show a second reply form.
    answers=any(a["owner"]==who and steps[a["id"]]["do"]=="answer" for a in open_actions)
    takes_requests=can["operate"] and session["state"] in ("working","needs_you","finished")
    # A reply that waits for a free agent slot answers the agent, so the panel must not say that the agent waits.
    agent={"doing":DOING[session["purpose"]],"state":"reply_waits" if session["reply_waits"] else session["state"],
           "working_for":waited(session["started_at"]),
           "reason":None if session["reply_waits"] else session["reason"] or None,
           "report":report or None,"report_more":report_more or None,
           "forms":work_item.session_forms(rec,session,reply=not answers) if takes_requests else []}
    return agent,[work_item.stop_form(rec)] if takes_requests else []

def item_receipt(request):
    """The receipt of the reader's last save on the item page, with its Undo form when the move can be undone."""
    saved=saved_receipt(request)
    if not saved:
        return None
    text=work_item.STATE_WORDS.get(saved["state"],saved["state"])
    if saved["action"]:
        text+=" · "+action_result(saved["action"])
    text+=f" · Next step: {saved['next_step']}"
    if saved["no_undo"]: text+=" · No Undo: this decision also changed the owner or the acceptance criteria"
    # Undo (F-27) sends the state before the last triage move through the triage route. The version makes the
    # route refuse the Undo when someone moved the item after the save.
    undo=work_item.form("Undo",f"/work/{saved['id']}/triage",[
        work_item.hidden("version",saved["version"]),work_item.hidden("state",saved["undo"]),
        work_item.hidden("acceptance",saved["acceptance"]),work_item.hidden("reason","Undo"),
    ],button=f"Undo · back to: {work_item.STATE_WORDS[saved['undo']]}",help="help-undo-triage") if saved["undo"] else None
    return {"work_id":saved["id"],"title":saved["title"],"text":text,"undo":undo}

def item_messages(board,project,number,who):
    """The item's messages. A private message is shown only to the person who said or relayed it."""
    return [{"speaker":m["speaker"],"relayed_by":m["actor"] if m["actor"]!=m["speaker"] else None,
             "private":m["visibility"]=="private","when":settings_overview.when(m["created_at"]),"body":m["body"]}
            for m in board.ledger.messages(project,number) if m["visibility"]=="public" or who in (m["speaker"],m["actor"])]

def triage_plan(board,project,f,state):
    """The plan that a triage move sends, and the item whose approved plan it reuses, if any."""
    plan={field:str(f.get("plan_"+field,"")) for field in PLAN_FIELDS}
    # Ready approves the plan; a plan sent back to triage is a proposed change.
    if state!="ready" and not (state=="needs_triage" and any(plan.values())): plan=None
    plan_from=str(f.get("plan_from","")).strip()
    plan_from=int(plan_from) if state=="ready" and re.fullmatch("[0-9]{1,18}",plan_from) else None
    if plan_from is not None:
        # Scheduled work may reuse its approved standard (PRD line 84): the earlier item's plan, unchanged.
        plan=board.ledger.plan(project,plan_from)
        if plan is None: raise HTTPException(422,f"GF-{plan_from} has no approved plan to reuse.")
    return plan,plan_from
