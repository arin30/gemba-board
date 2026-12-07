"""The routes of the work pages: the Factory floor (/), the work lists, the Search page, the work item page
(/work/{id}) and each form of a work item.

A route gets the shared parts of the board (board.py) from `request.app.state.board`. work_view.py makes the rows
and the parts that these pages show.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import re
import secrets

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from gemba.agents.autopilot import SIZE_REQUEST
from gemba.measures.upstream import upstream_link
from gemba.pages import page_api, settings_overview, work_item
from gemba.pages.board import overdue, waited
from gemba.pages.work_view import (action_notes, after_triage, agent_panel, by_due, floor_attention, inventories,
                                   item_decisions, item_messages, item_notices, item_receipt, my_actions, open_work,
                                   owner_steps, receipt_json, triage_plan, undoable, work_in_view)
from gemba.work import escalation
from gemba.work.direction import DOING, stages, standing
from gemba.work.ledger import LedgerConflict, LedgerInvalid, LedgerNotFound, receipt
from gemba.work.personal import is_personal, revise
from gemba.work.protection import Journal

router=APIRouter()


def utc_field(value):
    """A datetime-local field carries no zone, so the board labels it UTC. A value with a zone passes unchanged."""
    try: moment=datetime.fromisoformat(value)
    except ValueError: return value  # The ledger refuses it with its own message.
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).isoformat()


@router.get("/")
def work(request:Request,view:str="floor"):
    board=request.app.state.board
    if view not in ("floor","triage","actions","completed"): raise HTTPException(404)
    # React draws each view. GET /api/floor has the data of the floor, and GET /api/work that of the other views.
    return board.react_page(request)

@router.get("/api/work",response_model=page_api.WorkList)
def api_work(request:Request,view:str="actions"):
    """The views "My actions", "Completed" and "New requests" of the Work page (ui/src/WorkList.tsx)."""
    board=request.app.state.board
    project=request.state.project
    who=board.actor(request,"read")
    if view not in ("triage","actions","completed"): raise HTTPException(404)
    records=work_in_view(board.ledger.list_work(project),view,who)
    actions=my_actions(board,project,who) if view=="actions" else []
    # An item with an action in the list above is not shown a second time.
    listed={a["work_id"] for a in actions}
    return {"view":view,"csrf":board.shell(request)["csrf"],"key":secrets.token_urlsafe(20),"can_add":board.editable(who,project,"write"),
            "saved":receipt_json(request),
            "actions":actions,"work":open_work(board,project,[r for r in records if r["id"] not in listed]),
            "inventories":inventories(board,project) if view=="triage" else []}

@router.get("/api/floor",response_model=page_api.Floor)
def api_floor(request:Request,department:str="",mine:str=""):
    board=request.app.state.board
    project=request.state.project
    who=board.actor(request,"read")
    every=board.ledger.list_work(project)
    titles={w["id"]:w["title"] for w in every}
    sessions=board.autopilot.sessions(project)
    reports,merges=board.autopilot.reports(project,100),board.autopilot.merges(project,100)
    where=standing(every,sessions,reports,merges,board.autopilot.queue(project))
    day_ago=datetime.now(timezone.utc)-timedelta(days=1)
    finished_day=(sum(r["report_at"]>day_ago.timestamp() for r in reports)
                  +sum(datetime.fromisoformat(m["at"])>day_ago for m in merges))
    # Only a reader with the "operate" grant sees which tool an agent uses, as on the Departments page.
    identity=board.access.allows(who,project,"operate")
    working=[{"work_id":s["work_id"],"title":titles.get(s["work_id"],f"GF-{s['work_id']}"),
              "doing":DOING[s["purpose"]],
              "tool":s["tool"].capitalize() if identity else None,
              "working_for":waited(s["started_at"])}
             for s in sessions if s["state"]=="working"]
    # The reader's open actions, and those offered to them as a notice backup (PRD 175). A to-do is not a decision.
    offered=board.workflow.backup_offers(project,who)
    actions=sorted((a for a in board.ledger.list_actions(project) if a["state"]=="open" and (a["owner"]==who or a["id"] in offered)),key=by_due)
    decisions=[{"body":a["body"],"work_id":a["work_id"],"title":titles[a["work_id"]],"due":settings_overview.when(a["due_at"]),
                "overdue":overdue(a["due_at"]),"waiting":waited(a["created_at"])} for a in actions if a["kind"]!="todo"]
    attention=floor_attention(board,project)
    records=[r for r in every if r["state"] not in ("done","declined","duplicate")]
    floor=board.workflow.floor(project)
    departments=[d["role"] for d in floor]
    # A query parameter, so Back, reload and a shared link keep the filter (AF-037). The project filter is the project switch.
    if department: floor=[d for d in floor if d["role"]==department]
    if mine:
        # Mine: work you own or hold an open action on (U-05).
        held={a["work_id"] for a in actions}
        records=[r for r in records if r["owner"]==who or r["id"] in held]
    return {"autopilot_on":bool(board.autopilot.settings(project)["enabled"]),"working":working,"decisions":decisions,
            "finished_day":finished_day,
            "finished":[{**f,"work_id":f["id"],"at":settings_overview.when(f["at"].isoformat())} for f in where["finished"]],
            "next":[{**n,"work_id":n["id"]} for n in where["next"]],"deferred":where["deferred"],
            "stages":stages(board.autopilot.settings(project)["plan"],board.autopilot.target(project)[0]),
            "attention":attention,
            "saved":receipt_json(request),
            "capture":{"csrf":board.shell(request)["csrf"],"key":secrets.token_urlsafe(20)} if board.editable(who,project,"write") else None,
            "departments":departments,"department":department,"mine":bool(mine),"floor":floor,
            "work":open_work(board,project,records)}

@router.get("/search")
def search(request:Request,q:str=""):
    board=request.app.state.board
    project=request.state.project
    board.actor(request,"read")
    q=q.strip()
    if len(q)>160: raise HTTPException(400)
    work=board.ledger.list_work(project)
    # A work ID, written GF-42, #42 or 42, opens that item; any other text matches work titles in this project.
    number=re.fullmatch(r"(?:GF-|#)?(\d+)",q,re.IGNORECASE)
    if number and any(w["id"]==int(number[1]) for w in work):
        return RedirectResponse(f"/work/{int(number[1])}",303)
    return board.react_page(request)

@router.get("/api/search",response_model=page_api.Search)
def api_search(request:Request,q:str=""):
    board=request.app.state.board
    project=request.state.project
    board.actor(request,"read")
    q=q.strip()
    if len(q)>160: raise HTTPException(400)
    found=[w for w in board.ledger.list_work(project) if q.casefold() in w["title"].casefold()] if q else []
    return {"q":q,"work":open_work(board,project,found)}

@router.post("/work")
async def capture(request:Request):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"write")
    kind=str(f.get("kind",""))
    if kind not in ("todo","request"): raise HTTPException(400)
    key,title,detail=str(f.get("key","")),str(f.get("title","")),str(f.get("detail",""))
    # A request needs its planned days from the start. A to-do is not on the roadmap.
    if kind=="request": item=board.ledger.capture_request(project,who,key,title,str(f.get("start","")),str(f.get("target","")),detail=detail)
    else: item=board.ledger.capture(project,who,key,title,detail=detail,kind=kind)
    return RedirectResponse(f"/work/{item['id']}",303)

@router.post("/work/upstream")
async def add_upstream(request:Request):
    """Bring an upstream issue, RFC or pull request into triage by its link. Its review stays upstream."""
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"write")
    link=str(f.get("link","")).strip()
    found=upstream_link(link,str(f.get("kind","")))
    # A public item enters private intake only from a repository enrolled in this project (PRD 273).
    if found is None or not board.repository_visible(project,found["repo"]):
        raise HTTPException(422,"Use the GitHub link of an issue, RFC or pull request in a repository enrolled in this project.")
    # The link is the item's origin, so adding the same link again returns the same receipt.
    item=board.ledger.capture_request(project,who,str(f.get("key","")),str(f.get("title","")),
                                str(f.get("start","")),str(f.get("target","")),
                                detail=str(f.get("detail","")),source=found["source"],origin=link)
    return RedirectResponse(f"/work/{item['id']}",303)

@router.get("/work/{number}")
def item(request:Request,number:int):
    board=request.app.state.board
    document=board.react_page(request)
    board.ledger.get_work(request.state.project,number)  # an item that does not exist gets the "not found" page
    return document

@router.get("/api/work/{number}",response_model=page_api.WorkItem)
def api_work_item(request:Request,number:int):
    """The work item page. work_item.py describes its forms and its details."""
    board=request.app.state.board
    project=request.state.project
    who=board.actor(request,"read")
    rec=board.ledger.get_work(project,number)
    can=dict(write=board.editable(who,project,"write"),complete=board.editable(who,project,"own_action"),
             triage=board.editable(who,project,"triage"),operate=board.editable(who,project,"operate"),
             personal=is_personal(rec,who) and board.editable(who,project,"own_action"))
    actions=[a for a in board.ledger.list_actions(project) if a["work_id"]==number]
    open_actions=[a for a in actions if a["state"]=="open"]
    notices=item_notices(board,project,who,actions)
    decisions,departments=item_decisions(board,project,rec,open_actions)
    with closing(board.ledger._connect()) as db:
        # Who receives the exceptions of a department case (PRD 101).
        exceptions_to=escalation.current(db,project)
    delivery=board.workflow.delivery(project,number)
    plan,issue=board.ledger.plan(project,number),board.ledger.issue_intake(project,number)
    events=board.ledger.events(project,number)

    steps=owner_steps(board,project,open_actions)
    def open_action(a):
        return {"body":a["body"],"owner":a["owner"] or a["resolver"],"yours":a["owner"]==who,
                "due":settings_overview.when(a["due_at"]),"overdue":overdue(a["due_at"]),
                "note":" · ".join(action_notes(a,notices.get(a["id"]))) or None,
                "forms":work_item.action_forms(rec,a,who,can,steps.get(a["id"]),notices.get(a["id"]))}

    # The newest session of the item, an open one first.
    sessions=board.autopilot.sessions(project,number)
    session=sessions[0] if sessions else None
    agent,stop=agent_panel(rec,session,who,can,open_actions,steps) if session else (None,[])
    saved=item_receipt(request)

    # Triage suggests the item's owner only while they can still read the project; the decision would refuse anyone else.
    decide=work_item.triage_form(rec,can,decisions=decisions,departments=departments,plan=plan,
        triage_owner=rec["owner"] if rec["owner"] and board.access.allows(rec["owner"],project,"read") else who)
    # A new item waits for this decision, so the page shows the form at the top. Later it is a seldom-used form.
    new=rec["state"]=="needs_triage"
    kind="Personal to-do" if rec["kind"]=="todo" else rec["kind"].capitalize()
    return {"id":rec["id"],"title":rec["title"],"kind":kind,"detail":rec["detail"] or "",
            "where":work_item.STATE_WORDS.get(rec["state"],rec["state"]),
            "stage":work_item.STAGES.get(rec["state"]) if rec["kind"]=="request" else None,
            "csrf":board.shell(request)["csrf"],"saved":saved,"decide":decide if new else None,"actions":[open_action(a) for a in open_actions],"agent":agent,
            "messages":item_messages(board,project,number,who),
            "message_form":work_item.message_form(rec,can),
            "history":[{"text":work_item.history_text(e),"linked":e["payload"].get("duplicate_of") or e["payload"].get("plan_from"),
                        "who":e["actor"],"when":settings_overview.when(e["created_at"])} for e in reversed(events)],
            "forms":([decide] if decide and not new else [])
                +work_item.more_forms(rec,who,can,issue=issue,delivery=delivery,exceptions_to=exceptions_to)+stop,
            "facts":work_item.facts(rec,receipt=receipt(rec),
                issue=issue,plan=plan,delivery=delivery,session=session,
                # A department case: the Engineering work opened from it.
                linked=[w for w in board.ledger.list_work(project) if w["origin"]==f"case/{number}"],
                proposal=board.ledger.proposed_change(project,number),closed_actions=[a for a in actions if a["state"]!="open"],
                artifacts=board.ledger.artifacts(project,number),
                requests=board.autopilot.requests(session["id"]) if session else [])}

@router.post("/work/{work_id}/personal")
async def personal(request:Request,work_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"own_action")
    try: version=int(str(f.get("version","")))
    except ValueError: raise HTTPException(400)
    revise(board.ledger,project,who,str(f.get("key","")),work_id,version,title=str(f.get("title","")),
           detail=str(f.get("detail","")),reopen=f.get("operation")=="reopen")
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/triage")
async def triage(request:Request,work_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"triage")
    owner=str(f.get("owner","")).strip() or None
    if owner and not board.access.allows(owner,project,"read"):
        raise HTTPException(422,f"Owner {owner} cannot read this project. Choose someone enrolled in it.")
    try: version=int(str(f.get("version","")))
    except ValueError: raise HTTPException(400)
    state=str(f.get("state",""))
    duplicate_of=str(f.get("duplicate_of","")).strip()
    department=str(f.get("department","")).strip() if state=="backlog" else None
    until=str(f.get("until","")).strip() or None if state=="deferred" else None
    plan,plan_from=triage_plan(board,project,f,state)
    before=board.ledger.get_work(project,work_id)
    board.ledger.transition(project,who,str(f.get("key","")),work_id,version,state,
                      owner=owner,reason=str(f.get("reason","")),acceptance=str(f.get("acceptance","")),
                      plan=plan,duplicate_of=int(duplicate_of) if re.fullmatch("[0-9]{1,18}",duplicate_of) else None,
                      department=department,plan_from=plan_from,until=until)
    after=board.ledger.get_work(project,work_id)
    # Undo applies the state recorded before this move (F-27).
    # It restores only the state, so a move that also changed the owner or the acceptance criteria has none, and
    # its receipt says why (AF-159).
    if not undoable(before["state"],after["state"]): return after_triage(board,project,work_id)
    if (before["owner"],before["acceptance"])!=(after["owner"],after["acceptance"]): return after_triage(board,project,work_id,no_undo=True)
    return after_triage(board,project,work_id,undo=before["state"])

@router.post("/work/{work_id}/block")
async def block(request:Request,work_id:int):
    """The steward holds a request and names its resolver, next action, resume condition and due time (FLOW-02)."""
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"triage")
    resolver=str(f.get("resolver","")).strip()
    if not board.access.allows(resolver,project,"own_action"):
        raise HTTPException(422,"The resolver must be someone enrolled in this project who can take actions.")
    try: version=int(str(f.get("version","")))
    except ValueError: raise HTTPException(400)
    # The form's datetime-local field carries no zone; its label says UTC.
    board.ledger.block(project,who,str(f.get("key","")),work_id,version,resolver,str(f.get("next_action","")),
                 str(f.get("resume_when","")),str(f.get("due",""))+"+00:00")
    return after_triage(board,project,work_id)

@router.post("/api/work/{work_id}/schedule")
async def schedule(request:Request,work_id:int):
    """A steward sets or clears a request's start and target days on the roadmap. The Roadmap page sends the
    form and reads the answer, so a refusal is JSON too (error_page)."""
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"triage")
    try: version=int(str(f.get("version","")))
    except ValueError: raise HTTPException(400)
    if f.get("operation")=="clear": start=target=None
    else: start,target=str(f.get("start","")),str(f.get("target",""))
    board.ledger.schedule(project,who,str(f.get("key","")),work_id,version,start,target)
    return {}

@router.post("/work/{work_id}/linked")
async def link_engineering(request:Request,work_id:int):
    """A department opens Engineering work for its case and keeps the case (PRD 101). The work enters Needs triage."""
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"triage")
    if board.ledger.get_work(project,work_id)["state"]!="backlog":
        raise HTTPException(409,"Open linked Engineering work from a case in a department backlog.")
    linked=board.ledger.capture(project,who,str(f.get("key","")),str(f.get("title","")),detail=str(f.get("detail","")),
                          source="department case",origin=f"case/{work_id}")
    return RedirectResponse(f"/work/{linked['id']}",303)

@router.post("/work/{work_id}/exception")
async def escalate_exception(request:Request,work_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"triage")
    escalation.escalate(board.ledger,project,who,str(f.get("key","")),work_id,kind=str(f.get("kind","")),
                        note=str(f.get("note","")))
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/qa-gate")
async def qa_gate(request:Request,work_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"triage")
    snapshot=board.passive_feed(project,"github_checks")
    next_check=(datetime.now(timezone.utc)+timedelta(minutes=30)).isoformat()  # the CI feed's freshness window
    try:
        request.app.state.quality.gate_checks(project,who,str(f.get("key","")),work_id,snapshot,
                            resolver=board.workflow.grant(project)["steward"],next_check=next_check)
    except (LedgerConflict,LedgerInvalid,LedgerNotFound) as refused:
        raise HTTPException(409,str(refused))  # The gate's refusals are fixed text naming what it needs.
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/issue")
async def describe_issue(request:Request,work_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"triage")
    board.ledger.describe_issue(project,who,str(f.get("key","")),work_id,shepherd=str(f.get("shepherd","")),size=str(f.get("size","")),
                          criteria=str(f.get("criteria","")),requirements=str(f.get("requirements","")))
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/messages")
async def post_message(request:Request,work_id:int):
    board=request.app.state.board
    project=request.state.project
    board.actor(request,"read")
    # A reply on a to-do takes the role that may hold a to-do; a message on other work takes a writer (U-96).
    todo=board.ledger.get_work(project,work_id)["kind"]=="todo"
    who,f=await board.write_form(request,"own_action" if todo else "write")
    board.ledger.post_message(project,who,str(f.get("key","")),work_id,str(f.get("body","")))
    return RedirectResponse(f"/work/{work_id}?saved={work_id}"+("#replies" if todo else ""),303)

# The board stores the link and its SHA-256 only; the bytes stay in authorized storage (DATA-01).
@router.post("/work/{work_id}/artifacts")
async def attach_artifact(request:Request,work_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"write")
    board.ledger.attach_artifact(project,who,str(f.get("key","")),work_id,str(f.get("uri","")),
                str(f.get("sha256","")),scope=str(f.get("scope","")))
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/delivery")
async def plan_delivery(request:Request,work_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"triage")
    board.workflow.plan_delivery(project,who,str(f.get("key","")),work_id,kind=str(f.get("kind","")),
                verifier_role=str(f.get("verifier_role","")),repo=str(f.get("repo","")),target=str(f.get("target","")),
                external=f.get("external")=="yes",waivers=f.get("waivers")=="yes")
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/children")
async def add_child(request:Request,work_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"triage")
    child=str(f.get("child",""))
    # int() also accepts non-ASCII digits, so the work number is checked as plain digits first.
    if not re.fullmatch("[0-9]{1,18}",child):
        raise HTTPException(400,"Name the child by its work item number.")
    board.workflow.add_child(project,who,str(f.get("key","")),work_id,int(child),
                required=f.get("required")=="yes",outcome=str(f.get("outcome","")))
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/children/{child}/accept")
async def accept_child(request:Request,work_id:int,child:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"own_action")
    board.workflow.accept_child(project,who,str(f.get("key","")),work_id,child,
                revision=str(f.get("revision","")),evidence=str(f.get("evidence","")))
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/children/{child}/dispose")
async def dispose_child(request:Request,work_id:int,child:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"own_action")
    board.workflow.dispose_child(project,who,str(f.get("key","")),work_id,child,revision=str(f.get("revision","")),
                reason=str(f.get("reason","")),scope=str(f.get("scope","")),expires_at=str(f.get("expires_at","")) or None)
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/children/{child}/reopen")
async def reopen_child(request:Request,work_id:int,child:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"own_action")
    board.workflow.reopen_child(project,who,str(f.get("key","")),work_id,child,reason=str(f.get("reason","")))
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/close")
async def close_parent(request:Request,work_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"own_action")
    # The recovery holds on open work end at this disposition (PRD line 158, SVC-02). The journal opens before the close
    # so a journal that cannot open leaves the work open.
    journal=Journal(board.root/"dispatch-journal",database=board.ledger.path)
    board.workflow.close_parent(project,who,str(f.get("key","")),work_id,revision=str(f.get("revision","")),
                acceptance_event=str(f.get("acceptance_event","")),delivery_event=str(f.get("delivery_event","")) or None)
    # shortcut: a release that fails after the close leaves its hold in place (more retention, never less);
    # a retry with the same key releases the rest. Add an operator release command if that is ever seen.
    for holder in journal.active_pins(project,str(work_id)):
        journal.release_pin(project,str(work_id),holder,who)
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/observations")
async def observe_delivery(request:Request,work_id:int):
    """A project member records what was observed after delivery (PRD line 72)."""
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"own_action")
    board.workflow.observe_delivery(project,who,str(f.get("key","")),work_id,observation=str(f.get("observation","")))
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/invalidate")
async def invalidate_delivery(request:Request,work_id:int):
    """The steward records a signed upstream failure of a delivered parent; it opens one linked follow-up (PRD lines 126, 225)."""
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"own_action")
    owner=str(f.get("owner","")).strip()
    if not board.access.allows(owner,project,"own_action"):
        raise HTTPException(422,"The remediation owner must be someone enrolled in this project who can take actions.")
    board.workflow.invalidate_delivery(project,who,str(f.get("key","")),work_id,revision=str(f.get("revision","")),
                event=str(f.get("event","")),owner=owner,next_check=utc_field(str(f.get("next_check",""))))
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/actions/{action_id}/recovery")
async def resolve_invalidation(request:Request,work_id:int,action_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"own_action")
    if not any(a["id"]==action_id and a["work_id"]==work_id for a in board.ledger.list_actions(project)):
        raise HTTPException(404,"Not found")
    board.workflow.resolve_invalidation(project,who,str(f.get("key","")),action_id,event=str(f.get("event","")))
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/actions/{action_id}/complete")
async def complete(request:Request,work_id:int,action_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"own_action")
    action=next((a for a in board.ledger.list_actions(project,who) if a["id"]==action_id and a["work_id"]==work_id),None)
    if not action: raise HTTPException(404)
    try: version=int(str(f.get("version","")))
    except ValueError: raise HTTPException(400)
    key=str(f.get("key","")); evidence=str(f.get("evidence",""))
    if action["kind"]=="agent":
        board.autopilot.close(project,work_id,action_id,who,key,version)
    else:
        board.ledger.resolve_action(project,who,key,action_id,version,evidence)
    # The result's receipt opens on my next open action by due time, or on My actions (F-11). Done on the
    # My actions list keeps the list open, so the reader can close the next one there.
    mine=[a for a in board.ledger.list_actions(project,who) if a["state"]=="open" and a["id"]!=action_id]
    saved=f"saved={work_id}&action={action_id}"
    if mine and f.get("from")!="work":
        return RedirectResponse(f"/work/{min(mine,key=by_due)['work_id']}?{saved}",303)
    return RedirectResponse(f"/?view=actions&{saved}",303)

@router.post("/work/{work_id}/actions/{action_id}/proposal")
async def decide_proposal(request:Request,work_id:int,action_id:int):
    """The owner approves or declines an agent's improvement proposal, or the autopilot's request for another
    size of a department; the decision closes the action."""
    board=request.app.state.board
    project=request.state.project
    # Approving puts the item into Needs triage, so it needs triage authority.
    who,f=await board.write_form(request,"triage")
    # A change of the size needs the same grant as the size on the Departments page.
    if board.ledger.get_work(project,work_id)["title"].startswith(SIZE_REQUEST) and not board.editable(who,project,"tune"):
        raise HTTPException(403,"Access denied")
    try: work_version,action_version=int(str(f.get("work_version",""))),int(str(f.get("version","")))
    except ValueError: raise HTTPException(400)
    if f.get("decision") not in ("approve","decline"): raise HTTPException(400)
    board.autopilot.decide(project,work_id,action_id,who,str(f.get("key","")),work_version,action_version,f.get("decision")=="approve",
                     str(f.get("note","")))
    return RedirectResponse(f"/?view=actions&saved={work_id}&action={action_id}",303)

@router.post("/work/{work_id}/actions/{action_id}/acknowledge")
async def acknowledge(request:Request,work_id:int,action_id:int):
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"own_action")
    # A backup may acknowledge the notice offered to them; the action stays its owner's.
    if not (action_id in board.workflow.backup_offers(project,who) or any(a["id"]==action_id and a["work_id"]==work_id
            and a["state"]=="open" for a in board.ledger.list_actions(project,who))):
        raise HTTPException(404)
    board.workflow.acknowledge(project,who,str(f.get("key","")),action_id,
        authorize=lambda actor,p,w,a,ch: actor==who and p==project and w==work_id and a==action_id and board.access.allows(actor,p,"own_action"))
    return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

@router.post("/work/{work_id}/session")
async def agent_session(request:Request,work_id:int):
    """A reply, stop or accept for the item's agent session; the autopilot delivers it within a minute."""
    board=request.app.state.board
    project=request.state.project
    who,f=await board.write_form(request,"operate")
    try: board.autopilot.ask(project,work_id,who,str(f.get("key","")),str(f.get("kind","")),str(f.get("body","")))
    except ValueError as exc: raise HTTPException(409,str(exc))
    # An answer from My actions keeps the list open, so the reader can answer the next request there.
    if f.get("from")=="work": return RedirectResponse(f"/?view=actions&saved={work_id}",303)
    return RedirectResponse(f"/work/{work_id}?saved={work_id}#agent",303)
