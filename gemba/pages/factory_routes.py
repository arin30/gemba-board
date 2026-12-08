"""The routes of the pages about the factory itself: Departments, Agents, Alerts and "Talk to the factory".

A route gets the shared parts of the board (board.py) from `request.app.state.board`.
"""
from contextlib import closing
from datetime import datetime, timezone
import json
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from gemba.agents import factory_qa
from gemba.agents.autopilot import DEPARTMENTS, agent_host
from gemba.pages import agents_page, chat_format, page_api, settings_overview

router=APIRouter()


@router.get("/departments")
def departments(request:Request):
    board=request.app.state.board
    return board.react_page(request)

@router.get("/alerts")
def alerts(request:Request):
    board=request.app.state.board
    return board.react_page(request)

@router.get("/agents")
def agents(request:Request):
    board=request.app.state.board
    return board.react_page(request)

# The words for how the ping of an alert stands (factory_alerts.py). A ping carries no text of the alert.
ALERT_NOTICE={"pending":"Waits for the next send","sending":"Delivery unknown","sent":"Sent to ntfy",
              "refused":"Not sent: ntfy refused it","unknown":"Delivery unknown","held":"Only on the board: no phone is set up"}

QA_ACTIVE_SECONDS=150  # the autopilot reads the lead's screen each minute; a change in this time is work now

def qa_screen_state(active_at):
    """What the screen of the factory QA lead shows: a report can be hours old, the screen is this moment."""
    if not active_at:
        return "Not running"
    return "Working now" if time.time()-active_at<QA_ACTIVE_SECONDS else "Waiting for a message"

def seconds_shown(seconds):
    return settings_overview.when(datetime.fromtimestamp(seconds,timezone.utc).isoformat())

@router.get("/api/agents",response_model=page_api.Agents)
def api_agents(request:Request):
    board=request.app.state.board
    board.actor(request,"operate")
    project=request.state.project
    work,_,active_at=board.autopilot.qa_work()
    report=work.get("now")
    # The lead's chat needs no report plugin, so a tool that is installed and not signed out is enough.
    has_opencode=any(t["tool"]=="opencode" and t["installed"] and t["signed_in"]!=0 for t in board.autopilot.tools())
    with closing(board.ledger._connect()) as db:
        qa=agents_page.factory_qa(db,project,qa_screen_state(active_at),seconds_shown(active_at) if active_at else None,
                                  report["text"] if report else None)
        return {"sessions":agents_page.sessions(db,project,settings_overview.when),
                "background":[agents_page.factory_lead(db,project,settings_overview.when,has_opencode),qa],
                "jobs":agents_page.scheduled_jobs(db,settings_overview.when)}

@router.get("/api/alerts",response_model=page_api.Alerts)
def api_alerts(request:Request):
    board=request.app.state.board
    board.actor(request,"operate")
    # What the factory QA lead does (factory_qa.py), so that the owner sees whether each alert is in work.
    work,told,active_at=board.autopilot.qa_work()
    at=seconds_shown
    def qa(alert):
        key=f"alert/{alert['id']}"
        if alert["key"].startswith(factory_qa.NAME+"/"):
            return {"state":None,"doing":None}  # an alert about the lead itself, or the lead's note to the owner
        if key in work:
            return {"state":"Picked up","doing":f"{work[key]['text']} ({at(work[key]['at'])})"}
        if alert["closed_at"] is not None:
            return {"state":None,"doing":None}
        return {"state":"Told, no answer yet" if key in told else "Not told yet","doing":None}
    report=work.get("now")
    return {"qa_now":{"state":qa_screen_state(active_at),"since":at(active_at) if active_at else None,
                      "report":f"{report['text']} ({at(report['at'])})" if report else None},
            "alerts":[{"text":a["text"],"opened":settings_overview.when(a["opened_at"]),
                       "closed":settings_overview.when(a["closed_at"]) if a["closed_at"] else None,
                       "notice":ALERT_NOTICE[a["notice"]],**{f"qa_{k}":v for k,v in qa(a).items()}}
                      for a in board.autopilot.alerts()],
            "waits":[{"at":at(w["at"]),"work_id":w["work_id"],"wait":w["wait"],"action":w["action"]}
                     for w in board.autopilot.qa_waits()]}

def department_agents(board,project,identity):
    """The autopilot sessions and the enrolled agents, by department. Only a reader with `identity` sees who each agent is."""
    # The autopilot's sessions work in the departments too, so the page lists them with the enrolled agents.
    agents=[{"department":DEPARTMENTS[s["purpose"]],"name":"Autopilot" if identity else None,
             "identity":f"{s['tool'].capitalize()} · agent container · {s['name']}" if identity else None,
             "state":{"working":"Working","needs_you":"Needs you","finished":"Finished"}[s["state"]]
                     +(f" · {s['reason']}" if s["reason"] else ""),
             "work_id":s["work_id"],"work_href":f"/work/{s['work_id']}#agent","stage":s["purpose"]}
            for s in board.autopilot.sessions(project)]
    for r in board.workflow.roster(project):
        agents.append({"department":r["role"],"name":r["agent"] if identity else None,
                       "identity":f"{r['provider']} · {r['account']} · {r['session']}" if identity else None,
                       "state":r["state"],"work_id":None,"stage":None,"work_href":None})
    return agents

def tool_next_step(t):
    """The one step that a person must do before the tool can work, or "" when no step is open."""
    if not t["installed"]:
        return "Install the tool on the machine that runs the agents."
    if not t["usable"]:
        return f"Sign in: run {t['tool']} on the machine that runs the agents."
    if t["plugin"] == 0:
        return f"Register the report plugin: run gemba-session install-plugin {t['tool']}"
    return ""

def tool_rows(board):
    """Each session tool with its version, its state, the result of its last update and the open step."""
    return [{"tool":t["title"] or t["tool"].capitalize(),"version":t["version"],
             "status":"Ready" if t["usable"] else "Not signed in" if t["installed"] else "Not installed",
             "last_update":f"{t['result']}, {settings_overview.utc(t['tried'])}" if t["tried"] else "",
             "update_failed":bool(t["tried"]) and t["result"].startswith("Failed"),
             "next_step":tool_next_step(t)}
            for t in board.autopilot.tools()]

@router.get("/api/departments",response_model=page_api.Departments)
def api_departments(request:Request):
    board=request.app.state.board
    project=request.state.project
    who=board.actor(request,"read")
    # Only a reader with the "operate" grant sees who an agent is and how much of each tool's plan is used.
    identity=board.access.allows(who,project,"operate")
    agents=department_agents(board,project,identity)
    tools=tool_rows(board) if identity else []
    usage=board.autopilot.usage()
    readings=[{**r,"resets":settings_overview.utc(r["resets_at"]),"read":settings_overview.utc(r["observed"])}
              for r in usage["readings"]]
    settings=board.autopilot.settings(project)
    departments=[{**d,"noted_at":settings_overview.when(d["noted_at"]) if d["noted_at"] else ""}
                 for d in board.autopilot.departments(project)]
    return {"departments":departments,"agents":agents,"tools":tools,
            "usage":{**usage,"readings":readings} if identity and readings else None,
            "autopilot_on":bool(settings["enabled"]),"total":settings["max_sessions"],
            "can_change":board.editable(who,project,"tune"),"csrf":board.shell(request)["csrf"],"key":secrets.token_urlsafe(20)}

@router.get("/factory/talk")
def factory_talk(request:Request):
    """Talk to the factory: the owner's conversation with the factory lead (docs/autopilot-factory.md, section 2)."""
    board=request.app.state.board
    board.actor(request,"operate")
    return board.react_page(request)

@router.get("/api/factory/talk",response_model=page_api.FactoryTalk)
def api_factory_talk(request:Request):
    board=request.app.state.board
    who=board.actor(request,"operate")
    project=request.state.project
    messages=[{**m,"html":chat_format.formatted(m["body"]) if m["role"]=="lead" else None}
              for m in request.app.state.factory_chat.messages(project)]
    return {"messages":messages,"csrf":request.state.session["csrf"],"can_send":board.editable(who,project,"operate")}

@router.post("/api/factory/talk")
async def factory_message(request:Request):
    """The owner's message; the page then streams the lead's answer from /factory/talk/{id}/answer."""
    board=request.app.state.board
    who,f=await board.write_form(request,"operate")
    try: return {"id":request.app.state.factory_chat.say(request.state.project,who,str(f.get("key","")),str(f.get("body","")))}
    except ValueError as exc: raise HTTPException(409,str(exc))

@router.post("/api/factory/talk/clear")
async def factory_clear(request:Request):
    """Starts a new conversation: the page and the lead do not get the earlier messages again."""
    board=request.app.state.board
    who,f=await board.write_form(request,"operate")
    request.app.state.factory_chat.clear(request.state.project,who,str(f.get("key","")))
    return {}

@router.get("/factory/talk/{message_id}/answer")
def factory_answer(request:Request,message_id:int):
    """The lead's answer as server-sent events: thinking and text pieces as they stream, then done or error."""
    board=request.app.state.board
    board.actor(request,"operate")
    def events():
        try:
            host=request.app.state.factory_host or agent_host(board.ledger,board.root)
            yield from request.app.state.factory_chat.answer_to_the_end(request.state.project,message_id,host)
        except OSError as exc:
            yield "error",f"The board cannot reach the machine that runs the agents: {type(exc).__name__}"
    def stream():
        for event,text in events():
            yield f"event: {event}\ndata: {json.dumps(text)}\n\n"
    return StreamingResponse(stream(),media_type="text/event-stream",headers={"Cache-Control":"no-cache"})
