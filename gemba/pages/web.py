"""V2 operator board. This entry point never imports a V1 app, collector, timer, or chat hook."""
from functools import partial
import hashlib
import html
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import re
import secrets
import sqlite3
import textwrap
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles
from gemba.accounts.access import (DENSITIES, DEVICE_SECONDS, THEMES, Access, PolicyError, password_hash, time_zones, valid_csrf)
from gemba.work.ledger import (PLAN_FIELDS, TRIAGE_DECISIONS, Ledger, LedgerConflict, LedgerInvalid, LedgerNotFound, _identifier, identity, receipt)
from gemba.measures.measures import new_findings_chart
from gemba.work.roadmap import ZOOMS as ROADMAP_ZOOMS, roadmap
from gemba.work import improvement
from gemba.agents.autopilot import DEPARTMENTS, SIZE_REQUEST, Autopilot, Host, HostError, agent_host, is_proposal
from gemba.agents.factory_chat import FactoryChat
from gemba.work.direction import DOING, stages, standing
from gemba.work.workflow_v2 import Workflow
from gemba.work.protection import Journal
from gemba.measures.quality import Quality
from gemba.notices import notices as notice_sender
from gemba.agents import settings as limits
from gemba.pages import agents_page, chat_format, work_item
from gemba.agents import factory_qa, nodes
from gemba.accounts import first_run
from gemba.work.personal import is_personal, revise
from gemba.pages.help_search import CONTENTS as HELP_CONTENTS, best_sections
from gemba.work.ledger import command_authorizer
from gemba.vault.operator_receipts import operator_fields
from gemba.measures.feeds import Scope, read_snapshot, scope_status
from gemba.measures.upstream import public_id, upstream_link
from gemba.measures.operator_measures import findings_view, live_ranking, waiting_work
from gemba.work import escalation
from gemba.measures import factory_measures, sonar_key
from gemba.pages import measure_pages, operations_page, page_api, quality_page, settings_overview
from gemba.agents import model_choice, usage_limit
from gemba.notices import notice_escalation
from gemba.accounts import passkey

TEMPLATES=Jinja2Templates(directory=str(Path(__file__).with_name("templates")))
# The board's one script. Every page works without it; it only adds conveniences.
BOARD_SCRIPT=(Path(__file__).with_name("templates")/"board.js").read_text()
PASSKEY_SCRIPT=(Path(__file__).with_name("templates")/"passkey.js").read_text()
# A visitor opens these paths before the sign-in: the sign-in page, its script and the two steps of a passkey sign-in.
SIGN_IN_PATHS=("/login","/login/passkey.js","/login/challenge","/login/passkey","/setup")
# The built React pages: one document and its script and style files. `npm run build` in ui/ makes them, and the
# wheel holds them (docs/decisions/0001-board-pages-in-react.md).
BUNDLE=Path(__file__).with_name("dist")


def waited(since):
    """How long ago a ledger timestamp was, as the board shows a wait: '3 h 12 min'."""
    minutes=max(0,int((datetime.now(timezone.utc)-datetime.fromisoformat(since)).total_seconds()//60))
    return f"{minutes//60} h {minutes%60} min" if minutes>=60 else f"{minutes} min"


def overdue(due_at):
    """A due time already past, which the board marks Overdue (E-13). Writers store it with Z or +00:00."""
    return bool(due_at) and datetime.fromisoformat(due_at)<datetime.now(timezone.utc)


TEMPLATES.env.filters["waited"]=waited
TEMPLATES.env.tests["overdue"]=overdue
TEMPLATES.env.filters["utc"]=settings_overview.utc
TEMPLATES.env.filters["when"]=settings_overview.when
TEMPLATES.env.filters["public_id"]=public_id
TEMPLATES.env.filters["formatted"]=chat_format.formatted


def utc_field(value):
    """A datetime-local field carries no zone, so the board labels it UTC. A value with a zone passes unchanged."""
    try: moment=datetime.fromisoformat(value)
    except ValueError: return value  # The ledger refuses it with its own message.
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).isoformat()


COOKIE="__Host-gemba_v2"
DEVICE_COOKIE="__Host-gemba_v2_device"
AREAS=("QA","Factory flow","Usage")
# The largest department WIP limit the board accepts; far above any real department, inside the SQLite range.
MAX_SLOTS=1000
RECEIPT_HELD="This command is awaiting independent protection. Retry the same request; do not enter it again."

# A save with no work item to name returns with ?saved=<name>; the page then shows "Saved: <receipt>" (AF-008).
# Only these fixed receipts are shown, so a link cannot make the board claim a save it did not make up.
SAVES = {
    "grant": "access granted", "revoke": "access revoked",
    "password-reset": "password set", "role": "role saved",
    "drain": "agent taken out of service", "usage-ceiling": "usage ceiling", "limits": "limits",
    "escalation": "exception escalation",
    "notices": "notification and escalation settings",
    "autopilot": "autopilot settings", "model-key": "key of Artificial Analysis", "sonar-key": "Sonar key, sent to GitHub", "model-scores": "lowest scores and highest costs of the models",
    "project": "project added; choose it in the menu",
    "node": "node", "node-removed": "node removed", "node-tested": "the node answers",
    "phone": "phone", "phone-removed": "phone removed",
    "preferences": "personal settings",
    "passkeys": "passkeys",
}

# A triage move the receipt can undo (F-27): between Needs triage and one of these, either way, when it changed only
# the state. Ready is an approval, and a to-do, a duplicate or Later (with its date) carries more than its state, so
# none of them is undone. No item can move to On hold any more, so a move out of it cannot be undone either.
UNDOABLE_TRIAGE = {"discovery", "backlog", "declined"}

def undoable(before, after):
    return {before, after} - {"needs_triage"} <= UNDOABLE_TRIAGE and "needs_triage" in (before, after) and before != after

# A setting save the receipt can undo (F-27), by receipt name: its form, its recorded command and the value in force
# before the first recorded change.
UNDOABLE_SETTINGS = {
    "usage-ceiling": ("/operations/usage-ceiling", "set_usage_ceiling",
                      {"percent": usage_limit.USAGE_CEILING_DEFAULT, "warning": usage_limit.USAGE_WARNING_DEFAULT}),
    "notices": ("/operations/notices", notice_escalation.COMMAND, notice_escalation.DEFAULT),
    "escalation": ("/operations/escalation", escalation.COMMAND, {"direct_to": None}),
}
# How the receipt names a value its Undo restores. A field without a label is sent but not named.
UNDO_LABELS = {"percent": "usage ceiling (percent)", "warning": "usage warning (percent)",
               "backup": "backup ping", "ack_minutes": "acknowledgement deadline (minutes)",
               "route": "exception route", "theme": "theme", "density": "density", "timezone": "time zone"}

def undo_fields(saved, value, who):
    """The fields a setting's own form takes to set a recorded value again, or None when that form cannot set it
    exactly."""
    if saved == "escalation":
        # The form sends exceptions to the person saving it or through Planning; it cannot name anyone else.
        if value["direct_to"] not in (None, who):
            return None
        return {"route": "planning" if value["direct_to"] is None else "direct"}
    return value

def undo_text(value):
    """A form field's value as the form sends it: a checkbox as on or off, nothing as an empty field."""
    if value is True:
        return "on"
    if value is False:
        return "off"
    return "" if value is None else str(value)

def undo_form(route, name, fields, latest_fields):
    """The receipt's Undo: the form fields as text. Its button names each value that differs from now; when the
    form cannot express the value now in force (`latest_fields` is None), it names all."""
    fields = {key: undo_text(value) for key, value in fields.items()}
    latest_fields = latest_fields or {}
    named = [key for key in fields if key in UNDO_LABELS
             and (key not in latest_fields or fields[key] != undo_text(latest_fields[key]))]
    shown = lambda key: (fields[key] or "off").replace("\n", ", ")
    return dict(name=name, route=route, fields=fields,
                before="; ".join(f"{UNDO_LABELS[key]} {shown(key)}" for key in named))

def value_before(events, default):
    """The value of a setting in force before its latest recorded change (the last of `events`)."""
    return events[-2]["payload"] if len(events) > 1 else default

def setting_undo(ledger, project, who, saved):
    """The Undo for a setting this person just saved: the values recorded before their change, to send back through
    the same form, so its role check and validation apply again. The values come from the ledger, never the link, and
    only the person who made the latest change is offered it."""
    if saved not in UNDOABLE_SETTINGS:
        return None
    route, command, default = UNDOABLE_SETTINGS[saved]
    events = settings_overview.recorded(ledger, project, [command])
    if not events or events[-1]["actor"] != who:
        return None
    latest = events[-1]["payload"]
    before = value_before(events, default)
    fields, latest_fields = undo_fields(saved, before, who), undo_fields(saved, latest, who)
    if fields is None or fields == latest_fields:
        return None
    return undo_form(route, saved, fields, latest_fields)

def work_in_view(records, view, who):
    """The work records that a view of the Work page lists: "triage", "completed" or "actions"."""
    if view == "triage":
        return [r for r in records if r["state"] == "needs_triage"]
    if view == "completed":
        return [r for r in records if r["kind"] == "todo" and r["owner"] == who and r["state"] == "done"]
    return [r for r in records if r["owner"] == who and r["state"] not in ("done", "declined", "duplicate")]

def redirect_saved(url, name):
    """The 303 after a save: back to `url`, which then shows the receipt SAVES[name]."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "saved"]
    query.append(("saved", name))
    return RedirectResponse(urlunsplit(parts._replace(query=urlencode(query))), 303)

def protection_status(ledger,project):
    """The agents that work now, and the records that the board saved but the vault has not yet acknowledged."""
    with closing(ledger._connect()) as db:
        db.execute("BEGIN")
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # A table that this board has not made yet holds no rows.
        agents=0
        if "agent_sessions" in tables:
            agents=db.execute("SELECT count(*) FROM agent_sessions WHERE state='working' AND project=?",(project,)).fetchone()[0]
        waiting,oldest=0,None
        if "recovery_events" in tables:
            waiting,oldest=db.execute("SELECT count(*),min(created_at) FROM recovery_events WHERE state='COMMITTED' AND quarantined=0 AND project=?",(project,)).fetchone()
        return {"agents":agents,"waiting":waiting,"oldest":oldest}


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


# ---- The parts of the Measures area "Factory flow" (page_api.Flow). ----

def flow_queue(queue):
    """The work waiting in the queues."""
    return [{**w,"state":work_item.STATE_WORDS[w["state"]]} for w in queue]


def create_app(*, root, project, origin, feed_resolver=None, upstream_crypto=None, upstream_signer=None):
    root=Path(root).resolve()
    origin=origin.rstrip("/")
    parsed=urlsplit(origin)
    # A board that only this computer reaches can use plain HTTP. Each other board needs HTTPS.
    this_computer=parsed.scheme=="http" and parsed.hostname in ("localhost","127.0.0.1")
    if not (parsed.scheme=="https" or this_computer) or not parsed.netloc or parsed.path or parsed.username:
        raise ValueError("Configure the exact board origin: https://..., or http://localhost:<port> for this computer only")
    # A browser refuses a Secure cookie and a "__Host-" cookie name on plain HTTP.
    secure=parsed.scheme=="https"
    session_cookie,device_cookie=(COOKIE,DEVICE_COOKIE) if secure else ("gemba_v2","gemba_v2_device")
    primary=identity(project)
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    access=Access(root/"access.sqlite")
    ledger=Ledger(root/"work.sqlite")
    autopilot=Autopilot(ledger)
    factory_chat=FactoryChat(ledger,autopilot)
    workflow=Workflow(ledger,upstream_crypto=upstream_crypto,upstream_signer=upstream_signer)
    quality=Quality(ledger)
    app=FastAPI(title="Gemba Board",docs_url=None,redoc_url=None,openapi_url=None)
    app.state.access=access
    app.state.ledger=ledger
    app.state.workflow=workflow
    app.state.factory_host=None  # tests set a fake; the board uses the node with the role "agents" or its own machine
    app.state.factory_chat=factory_chat
    app.state.quality=quality
    app.state.operator_receipts=None
    app.state.node_host=Host  # makes the host of a node from its ssh call; tests set a fake

    def repository_visible(project, expected_repo):
        if not expected_repo:
            return False
        try:
            return expected_repo in workflow.grant(project)["repos"]
        except (LedgerConflict, LedgerNotFound, ValueError, TypeError, sqlite3.Error):
            return False

    def passive_feed(project, source):
        # Neither the cache nor the selected project label is permission to
        # disclose a provider. Both grants are re-read for each request.
        scope = feed_resolver(project, source) if feed_resolver is not None else None
        if not isinstance(scope, Scope) or scope.project != project:
            scope = None
        elif not repository_visible(project, scope.repo):
            return dict(read_snapshot(root, project, source, scope=None), status="access denied")
        return read_snapshot(root, project, source, scope=scope)

    def visible_projects(name):
        # The primary project needs no registration. Other projects require a workflow
        # registration AND a live account grant. The owner makes both with the form "Add a project" (add_project).
        with closing(ledger._connect()) as db:
            enrolled={r[0] for r in db.execute("SELECT project FROM wf_projects")} | {primary}
        choices=[]
        for p in access.readable_projects(name):
            if p in enrolled:
                try: choices.append(identity(p))
                except LedgerInvalid: continue
        return choices

    def scope_changed(request):
        # The session ended, switched project, rotated its form token or lost read access since the request began.
        session,expected=request.state.session,request.state.project
        current=access.session(request.cookies.get(session_cookie))
        return (not current or current["project"]!=expected or current["csrf"]!=session["csrf"] or
                expected not in visible_projects(session["name"]) or not access.allows(session["name"],expected,"read"))

    def refused_at_boundary(request):
        """The answer to a request that the board refuses before it reads the session, or None."""
        # Direct legacy LAN bookmarks must reach HTTPS before asking for a password.
        if request.method=="GET" and request.url.path!="/healthz" and request.headers.get("host","").lower()!=parsed.netloc.lower():
            return RedirectResponse(origin+request.url.path+("?"+request.url.query if request.url.query else ""),303)
        if request.method!="POST":
            return None
        if request.headers.get("origin")!=origin:
            return HTMLResponse("Origin refused",status_code=403)
        if request.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded":
            return HTMLResponse("Form data required",status_code=415)
        size=request.headers.get("content-length","")
        if not size.isdigit() or len(size)>10 or int(size)>32768:
            return HTMLResponse("Form exceeds limit. Go back, shorten the text and send it again.",status_code=413)
        return None

    def open_session(request):
        """Read the session into request.state. A session without a project opens the primary or its first project."""
        token=request.cookies.get(session_cookie)
        session=access.session(token)
        choices=visible_projects(session["name"]) if session else []
        if session and session["project"] is None and choices:
            initial=primary if primary in choices else choices[0]
            access.select_project(token,session["csrf"],None,initial)
            session=access.session(token)
        request.state.session=session
        request.state.projects=choices
        # Times on every page are shown in the reader's own zone (personal settings), UTC until they choose one.
        settings_overview.READER_ZONE.set(settings_overview.zone(access.personal_settings(session["name"])["timezone"])
                                          if session else timezone.utc)
        request.state.project=session["project"] if session and session["project"] in choices else None
        return session

    async def finished_receipt(request,response):
        """The response after the operator receipt of a command is finished, or a refusal when it is held."""
        receipt=getattr(request.state,"receipt",None)
        if not receipt or not 200<=response.status_code<400:
            return response
        try:
            await run_in_threadpool(app.state.operator_receipts.finish,*receipt)
        except (Held,RuntimeError,OSError,LedgerConflict):
            return HTMLResponse(RECEIPT_HELD,status_code=503)
        return response

    def add_security_headers(request,response):
        # A bundle file has a hash of its content in its name and holds no board data, so the browser can keep it.
        bundle_file=request.url.path.startswith("/ui/assets/") and response.status_code==200
        response.headers["Cache-Control"]="private, max-age=31536000, immutable" if bundle_file else "no-store"
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Referrer-Policy"]="same-origin"
        response.headers["Content-Security-Policy"]=("default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                     "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; img-src 'self'")

    @app.middleware("http")
    async def boundary(request,call_next):
        refused=refused_at_boundary(request)
        if refused is not None:
            return refused
        session=open_session(request)
        if request.url.path not in ("/healthz",*SIGN_IN_PATHS) and not session:
            return RedirectResponse("/login",303) if request.method=="GET" else error_page(request,401,"Sign in required")
        response=await finished_receipt(request,await call_next(request))
        # Deny a delayed response when revocation or a project switch happened during a read or remote receipt.
        if session and request.url.path not in ("/healthz","/login","/logout","/project") and response.status_code<400:
            if scope_changed(request):
                response=HTMLResponse('Session or project scope changed. <a href="/">Open the board</a>',403)
        add_security_headers(request,response)
        return response

    @app.middleware("http")
    async def policy_unavailable(request,call_next):
        # Registered after boundary, so it wraps it: a stored-policy fault anywhere refuses the request and says why.
        try:
            return await call_next(request)
        except PolicyError as error:
            return PlainTextResponse(str(error),status_code=503,headers={"Cache-Control":"no-store"})

    def actor(request,permission):
        session=request.state.session
        project=request.state.project
        if not session or project is None or not access.allows(session["name"],project,permission):
            raise HTTPException(403,"Access denied")
        return session["name"]

    def editable(name,project,permission):
        return bool(name) and access.allows(name,project,permission)

    def shell(request):
        """What the shell of each page shows: the reader, the project, the menu's counts and the status line.
        board.html reads it for a server page, and GET /api/shell sends it to a React page."""
        sess=request.state.session or {}
        user=sess.get("name")
        project=request.state.project
        status=protection_status(ledger,project) if project else {}
        if user and not access.allows(user,project,"operate"): status={**status,"agents":None,"waiting":None}
        # Sidebar badges: work needing triage and the reader's open actions; no badge when the reader cannot see the project.
        counts={}
        if user and project and access.allows(user,project,"read"):
            counts={"triage":sum(w["state"]=="needs_triage" for w in ledger.list_work(project)),
                    "actions":sum(a["state"]=="open" for a in ledger.list_actions(project,user))+len(workflow.backup_offers(project,user))}
        # The reader's role on this project, shown under their name in the account menu.
        role=next((g["role"] for g in access.project_grants(project)[0] if g["name"]==user),None) if user and project else None
        return {"user":user,"role":role,"csrf":sess.get("csrf"),"project":project,"projects":request.state.projects,
                "status":status,"counts":counts,"autopilot_on":bool(project and autopilot.settings(project)["enabled"]),
                "can_operate":editable(user,project,"operate"),
                # Open alerts of the factory itself, for a reader with the "operate" grant; None hides the menu link.
                "alerts":sum(a["closed_at"] is None for a in autopilot.alerts())
                         if user and project and access.allows(user,project,"operate") else None,
                "personal":access.personal_settings(user) if user else None,
                # The same check the Personal settings page makes, so a role it refuses is not shown the link.
                "can_set_personal":bool(user and project and access.allows(user,project,"own_action"))}

    def page(request,title,screen,**values):
        common=shell(request)
        user,project=common["user"],common["project"]
        # The receipt's Undo (F-27) on whichever page the save returned to.
        undo=setting_undo(ledger,project,user,request.query_params.get("saved","")) if user and project else None
        return TEMPLATES.TemplateResponse(request=request,name="board.html",context={
            "request":request,"origin":origin,"title":title,"page":screen,**common,
            # Set by the sidebar's collapse button (board.js); read here so the page arrives already collapsed.
            "rail_collapsed":request.cookies.get("gemba_rail")=="collapsed",
            "saved_message":SAVES.get(request.query_params.get("saved","")),"setting_undo":undo,
            "key":secrets.token_urlsafe(20),**values})

    async def prepare_receipt(request,protector,who,form):
        """Prepare the operator receipt of this command before it runs. The boundary finishes it after a good answer."""
        try:
            names=operator_fields(request.url.path)
        except Held:
            raise HTTPException(400,"Unknown operator action")
        data={k:str(form[k]) for k in names if k in form}
        if "lizard_csv" in data:
            # A paste can outgrow a receipt; the receipt keeps its digest and the ledger keeps the parsed functions.
            data["lizard_csv"]=hashlib.sha256(data["lizard_csv"].encode()).hexdigest()
        key=_identifier(str(form.get("key","")),"command key")
        receipt=(request.state.project,who,key)
        try:
            await run_in_threadpool(protector.prepare,*receipt,request.url.path,data)
        except (Held,RuntimeError,OSError,LedgerConflict):
            raise HTTPException(503,RECEIPT_HELD)
        request.state.receipt=receipt

    async def write_form(request,permission):
        who=actor(request,permission)
        form=await request.form()
        session=access.session(request.cookies.get(session_cookie))
        if (not session or session["project"]!=request.state.project
                or not valid_csrf(str(form.get("csrf","")),session["csrf"])):
            raise HTTPException(403,"Form expired")
        protector=app.state.operator_receipts
        if protector:
            await prepare_receipt(request,protector,who,form)
        cookie=request.cookies.get(session_cookie)
        project=request.state.project
        submitted=str(form.get("csrf",""))
        live=access.session(cookie)
        if (not live or live["name"]!=who or live["project"]!=project or
                not valid_csrf(submitted,live["csrf"]) or project not in visible_projects(who) or
                not access.allows(who,project,permission)):
            raise HTTPException(403,"This session no longer authorizes the command")
        @contextmanager
        def guard(target,actor_name):
            if target!=project or actor_name!=who:raise PermissionError("Command scope changed")
            with access.command_guard(cookie,submitted,project,who,permission,primary) as verify_access:
                def verify(db):
                    verify_access(db)
                    if protector is not None:
                        protector.check_authority(db)
                yield verify
        command_authorizer.set(guard)
        return who,form

    def require_in_command(check):
        """Run check(db) inside the command's own transaction, after the checks write_form installed."""
        checked=command_authorizer.get()
        @contextmanager
        def guard(target,actor_name):
            with checked(target,actor_name) as verify:
                def both(db):
                    verify(db)
                    check(db)
                yield both
        command_authorizer.set(guard)

    def way_back(request):
        """The page the reader came from on this board, or the board's start page."""
        referer=urlsplit(request.headers.get("referer",""))
        back=referer.path+("?"+referer.query if referer.query else "")
        if f"{referer.scheme}://{referer.netloc}"!=origin or not back.startswith("/") or back.startswith("//"):
            return "/"
        return back

    def error_page(request,status,message,headers=None):
        # A React page reads its data from /api routes and sends its forms with fetch, and shows the reason itself.
        if request.url.path.startswith("/api/") or request.headers.get("accept")=="application/json":
            return JSONResponse({"detail":message},status,headers)
        back=way_back(request)
        bare=html.escape(message)+' <a href="/">Open the board</a>'
        # A refusal or error keeps the board shell and offers a way back. As in the boundary check, a session
        # whose scope changed mid-request gets only the message; so does a fault while rendering the page.
        try:
            if getattr(request.state,"session",None) and scope_changed(request):
                response=HTMLResponse(bare)
            else:
                response=page(request,"Request not completed","error",message=message,back=back)
        except Exception:
            response=HTMLResponse(bare)
        response.status_code=status
        response.headers.update(headers or {})
        return response

    from gemba.work.protection import Held
    @app.exception_handler(Held)
    async def held(request,exc): return error_page(request,409,"Held: "+str(exc))
    @app.exception_handler(LedgerConflict)
    async def conflict(request,exc): return error_page(request,409,str(exc))  # ledger refusals are fixed text naming what is wrong
    @app.exception_handler(LedgerInvalid)
    async def invalid(request,exc): return error_page(request,400,str(exc))
    @app.exception_handler(PermissionError)
    async def denied(request,exc): return error_page(request,403,"Command authority expired.")
    @app.exception_handler(LedgerNotFound)
    async def absent(request,exc): return error_page(request,404,"Record unavailable.")
    @app.exception_handler(sqlite3.OperationalError)
    async def busy(request,exc):
        # The autopilot held the database for longer than the wait. Nothing of this request was saved.
        if "locked" not in str(exc): raise exc
        return error_page(request,503,"The board is busy. Try again.")
    @app.exception_handler(StarletteHTTPException)
    async def refused(request,exc):
        # Browsers get a board page; API and test clients keep FastAPI's JSON body.
        if "text/html" not in request.headers.get("accept",""):
            return await http_exception_handler(request,exc)
        return error_page(request,exc.status_code,str(exc.detail),exc.headers)

    @app.get("/healthz")
    def health():
        return {"service":"gemba-board","version":"2","status":"ready"}

    @app.get("/board.js")
    def board_script():
        return Response(BOARD_SCRIPT,media_type="text/javascript")

    # ---- React pages: one document for each moved page, the bundle's files, and the data as JSON ----

    app.mount("/ui/assets",StaticFiles(directory=BUNDLE/"assets",check_dir=False))

    def react_page(request):
        """The document of a page that React draws. The script in it reads the URL and gets the page's data.
        The document names the reader's theme, so the browser paints the empty page in it and a page change
        does not show a white page in dark mode before React draws."""
        theme=access.personal_settings(actor(request,"read"))["theme"]
        scheme="light dark" if theme=="system" else theme
        page=(BUNDLE/"index.html").read_text()
        return HTMLResponse(page.replace('<meta name="color-scheme" content="light dark">',f'<meta name="color-scheme" content="{scheme}">'))

    @app.get("/api/shell",response_model=page_api.Shell)
    def api_shell(request:Request):
        actor(request,"read")
        common=shell(request)
        status,counts=common["status"],common["counts"]
        # The response model keeps only its own fields. A reader without the "operate" grant has no agent count.
        return {**common,"role":common["role"].replace("_"," ").capitalize() if common["role"] else None,
                "theme":common["personal"]["theme"],"triage":counts["triage"],"actions":counts["actions"],
                "working":status["agents"],
                "unprotected":status["waiting"],
                "unprotected_since":settings_overview.when(status["oldest"]) if status["waiting"] else None}

    # Browsers ask for an icon on their own; answer "no content" so the console shows no 404.
    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.get("/login")
    def login_page(request:Request):
        if first_run.needed(access): return RedirectResponse("/setup",303)
        return page(request,"Sign in","login")

    # ---- The first run: a board with no account shows the set-up page in place of the sign-in page (first_run.py). ----

    @app.get("/setup")
    def setup_page(request:Request):
        if not first_run.needed(access): return RedirectResponse("/login",303)
        return page(request,"Set up the board","setup",project_name=primary,fields={})

    @app.post("/setup")
    async def setup(request:Request):
        if not first_run.needed(access): raise HTTPException(403,"This board is set up. Sign in.")
        fields={name:str(value) for name,value in (await request.form()).items()}
        try:
            name=await run_in_threadpool(partial(first_run.create_owner,root=root,access=access,workflow=workflow,
                                                 autopilot=autopilot,project=primary,form=fields))
        except (ValueError,LedgerInvalid) as problem:
            response=page(request,"Set up the board","setup",project_name=primary,error=str(problem),
                          fields={k:v for k,v in fields.items() if k in ("name","repository","branch")})
            response.status_code=400
            return response
        token=await run_in_threadpool(access.login,name,fields["password"],request.client.host if request.client else "local",None)
        return signed_in(request,token)

    @app.post("/login")
    async def login(request:Request):
        f=await request.form()
        name,pw=str(f.get("name","")),str(f.get("password",""))
        if len(name)>128 or len(pw)>1024: raise HTTPException(401,"Sign-in failed")
        device=request.cookies.get(device_cookie)
        token=await run_in_threadpool(access.login,name,pw,request.client.host if request.client else "local",device)
        response=signed_in(request,token) if token else None
        if not response:
            response=page(request,"Sign in","login",error="Sign-in failed. Check the account and password, or retry later.")
            response.status_code=401
            return response
        # A remembered browser gets its own count of wrong passwords. Only a correct password gives that, not a passkey.
        name=access.session(token)["name"]  # the stored spelling of the name, not the typed one
        response.set_cookie(device_cookie,access.remember_device(name,device),httponly=True,secure=secure,
                            samesite="strict",path="/",max_age=DEVICE_SECONDS)
        return response

    def signed_in(request,token):
        """The answer to a good sign-in: the browser gets its session and goes to the board.
        Returns None, and closes the session, when the account can open no project."""
        if not visible_projects(access.session(token)["name"]):
            access.logout(token)
            return None
        response=RedirectResponse("/",303)
        response.set_cookie(session_cookie,token,httponly=True,secure=secure,samesite="strict",path="/",max_age=28800)
        return response

    # ---- Passkeys: a sign-in without a password. passkey.js asks the browser, passkey.py checks the answer. ----

    @app.get("/login/passkey.js")
    def passkey_script():
        return Response(PASSKEY_SCRIPT,media_type="text/javascript")

    @app.post("/login/challenge")
    def passkey_challenge():
        return JSONResponse({"challenge":access.passkey_challenge()})

    @app.post("/login/passkey")
    async def passkey_login(request:Request):
        form=await request.form()
        token=await run_in_threadpool(passkey_token,*(str(form.get(field,"")) for field in ("id","client_data","authenticator_data","signature")))
        response=signed_in(request,token) if token else None
        if not response:
            raise HTTPException(401,"Sign-in failed")
        return response

    def passkey_token(credential,client_data,authenticator_data,signature):
        """The session token for a good passkey answer, or None. Each argument is text that the browser sent."""
        recorded=access.passkey(credential)
        if not recorded:
            return None
        try:
            challenge,count=passkey.checked_sign_in(recorded["public_key"],origin,passkey.decoded(client_data),
                                                    passkey.decoded(authenticator_data),passkey.decoded(signature))
        except ValueError:
            return None
        return access.passkey_session(credential,challenge,count)

    @app.post("/personal-settings/passkey")
    async def add_passkey(request:Request):
        who=actor(request,"own_action")
        form=await request.form()
        if not valid_csrf(str(form.get("csrf","")),request.state.session["csrf"]):
            raise HTTPException(403,"Form expired")
        # A passkey signs in for as long as it stays on the board, so a session alone must not be enough to add one.
        if not await password_confirms(request,who,str(form.get("password",""))):
            raise HTTPException(403,"Your password did not confirm the new passkey. Enter it again, or retry later.")
        try:
            # The browser's record of the request must name this board and the purpose "make a passkey".
            challenge=passkey.signed_challenge(passkey.decoded(str(form.get("client_data",""))),"webauthn.create",origin)
            public_key=passkey.decoded(str(form.get("public_key","")))
            if not await run_in_threadpool(passkey.usable_key,public_key):
                raise ValueError("The browser sent a key that the board cannot use.")
            # The board takes the key from the browser of a person who gave the password. It does not ask the maker
            # of the device to vouch for it.
            access.add_passkey(who,str(form.get("label","")),str(form.get("id","")),public_key,challenge)
        except ValueError as refused:
            raise HTTPException(400,str(refused))
        return redirect_saved("/personal-settings","passkeys")

    @app.post("/personal-settings/passkey/remove")
    async def remove_passkey(request:Request):
        who=actor(request,"own_action")
        form=await request.form()
        if not valid_csrf(str(form.get("csrf","")),request.state.session["csrf"]):
            raise HTTPException(403,"Form expired")
        access.remove_passkey(who,str(form.get("id","")))
        return redirect_saved("/personal-settings","passkeys")

    @app.post("/project")
    async def switch_project(request:Request):
        actor(request,"read")
        form=await request.form()
        target=str(form.get("project",""))
        if target not in request.state.projects:
            raise HTTPException(403,"Access denied")
        if not access.select_project(request.cookies[session_cookie],str(form.get("csrf","")),request.state.project,target):
            raise HTTPException(403,"Form expired")
        return RedirectResponse("/",303)

    @app.get("/personal-settings")
    def personal_settings(request:Request):
        actor(request,"own_action")
        return react_page(request)

    @app.get("/api/personal-settings",response_model=page_api.PersonalSettings)
    def api_personal_settings(request:Request):
        who=actor(request,"own_action")
        chosen=access.personal_settings(who)
        saved=request.query_params.get("saved")
        # A save's receipt offers to put back the choices it replaced (F-27).
        current={key:chosen[key] for key in ("theme","density","timezone")}
        before=undo_form("/personal-settings","preferences",chosen["previous"],current) if saved=="preferences" and chosen["previous"] not in (None,current) else None
        return {"csrf":request.state.session["csrf"],"saved":SAVES[saved] if saved in ("preferences","passkeys") else None,
                "passkeys":[{"label":key["label"],"added":settings_overview.utc(key["added_s"]),
                             "remove":work_item.form("Remove passkey","/personal-settings/passkey/remove",[work_item.hidden("id",key["id"])])}
                            for key in access.passkeys(who)],
                # passkey.js gives these two values to the browser when it makes a passkey. The browser reads the hex text as base64url.
                "user":who,"passkey_user":hashlib.sha256(who.encode()).hexdigest()[:32],
                "changed":settings_overview.utc(chosen["changed_s"]) if chosen["changed_s"] else None,
                "form":work_item.form("Save personal settings","/personal-settings",[
                    work_item.choice("theme","Theme",THEMES.items(),chosen["theme"]),
                    work_item.choice("density","Density",DENSITIES.items(),chosen["density"]),
                    work_item.choice("timezone","Time zone",[(zone,zone) for zone in time_zones()],chosen["timezone"]),
                ],help="help-personal-settings"),
                "undo":before and work_item.form("Undo",before["route"],[work_item.hidden(k,v) for k,v in before["fields"].items()],
                                                 button=f"Undo · back to {before['before']}")}

    @app.post("/personal-settings")
    async def save_personal_settings(request:Request):
        # A person's own display choice is not project work, so like a project switch it records no ledger command.
        who=actor(request,"own_action")
        form=await request.form()
        if not valid_csrf(str(form.get("csrf","")),request.state.session["csrf"]):
            raise HTTPException(403,"Form expired")
        theme,density,zone=str(form.get("theme","")),str(form.get("density","")),str(form.get("timezone",""))
        try:
            access.set_personal_settings(who,theme,density,zone)
        except ValueError as refused:
            raise HTTPException(400,str(refused))
        return redirect_saved("/personal-settings","preferences")

    @app.post("/logout")
    async def logout(request:Request):
        form=await request.form()
        if not valid_csrf(str(form.get("csrf","")),request.state.session["csrf"]):
            raise HTTPException(403,"Form expired")
        access.logout(request.cookies[session_cookie])
        response=RedirectResponse("/login",303)
        response.delete_cookie(session_cookie,path="/",secure=secure,httponly=True,samesite="strict")
        return response

    def owner_steps(project,actions):
        """What the owner does to close each open action, so My actions shows it in one line with its buttons:
        approve or decline a proposal, answer a question, or mark the action done.
        An action with its own result form ("form") is completed on its item page."""
        waiting={s["work_id"] for s in autopilot.sessions(project) if s["state"]=="needs_you"}
        steps={}
        for a in actions:
            work=ledger.get_work(project,a["work_id"])
            if a["kind"]=="agent" and is_proposal(work): steps[a["id"]]=dict(do="decide",work_version=work["version"])
            elif a["kind"]=="agent" and a["work_id"] in waiting: steps[a["id"]]=dict(do="answer")
            elif a["kind"] in ("agent","todo","blocker","adoption","exception","release") or a["kind"].startswith("path_overlap|"):
                steps[a["id"]]=dict(do="done")
            else: steps[a["id"]]=dict(do="form")
        return steps

    @app.get("/")
    def work(request:Request,view:str="floor"):
        if view not in ("floor","triage","actions","completed"): raise HTTPException(404)
        # React draws each view. GET /api/floor has the data of the floor, and GET /api/work that of the other views.
        return react_page(request)

    def open_work(project,records):
        """The rows of a work list (page_api.OpenWork). Each row names the newest open action on its work item;
        the item page shows the same actions to readers."""
        next_action={}
        for a in ledger.list_actions(project):
            if a["state"]=="open": next_action.setdefault(a["work_id"],a)
        def step(a):
            return {"body":a["body"],"owner":a["owner"] or a["resolver"],"due":settings_overview.when(a["due_at"]),"overdue":overdue(a["due_at"]),"resume_when":a["resume_when"]}
        return [{"id":r["id"],"title":r["title"],"kind":r["kind"],"state":r["state"],"owner":r["owner"],
                 "changed":settings_overview.when(r["updated_at"]),"next":step(next_action[r["id"]]) if r["id"] in next_action else None,
                 # An upstream item keeps its public ID and the link to where it is reviewed (PRD 82).
                 "upstream":f"{r['source'].removeprefix('upstream ')} {public_id(r['origin'])}" if r["source"].startswith("upstream ") else None,
                 "upstream_href":r["origin"] if r["source"].startswith("upstream ") else None} for r in records]

    def agent_sessions(project):
        """The open agent sessions as a page lists them (page_api.AgentSession): the step, the state in everyday words
        and the start of the latest report."""
        states={"working":"Working","needs_you":"Waiting for you","finished":"Finished"}
        return [{"work_id":s["work_id"],"merged":s["merged"],"step":f"{s['purpose'].capitalize()} · {s['tool']}",
                 "state":"Your reply waits for a free agent slot" if s["reply_waits"] else states.get(s["state"],s["state"]),
                 "report_status":s["report_status"] or None,
                 "report":textwrap.shorten(s["report"].strip().split("\n\n",1)[0],240,placeholder="…") or None}
                for s in autopilot.sessions(project)]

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

    def my_actions(project,who):
        """The reader's open actions, and those offered to them as a notice backup (PRD 175), soonest due first
        (page_api.MyAction)."""
        every=ledger.list_actions(project)
        offered=workflow.backup_offers(project,who)
        actions=sorted((a for a in every if a["state"]=="open" and (a["owner"]==who or a["id"] in offered)),key=by_due)
        steps=owner_steps(project,actions)
        notices={a["id"]:n for a in actions for n in workflow.notice_status(project,a["id"]) if n["recipient"]==who}
        can_close,can_answer=editable(who,project,"own_action"),editable(who,project,"operate")
        def do(a):
            step=steps[a["id"]]["do"]
            if a["owner"]!=who or not can_close: return "form"
            if step=="done" and a["kind"]!="agent": return "report"
            if step=="answer" and not can_answer: return "form"
            return step
        rows=[]
        for a in actions:
            # templates/notice_state.html has the words of the notice line; the item page shows the same line.
            line=TEMPLATES.get_template("notice_state.html").render(a=a,notices=notices)
            notice=" ".join(html.unescape(re.sub(r"<[^>]+>","",line)).split())  # React gets the text without the tags
            rows.append({"id":a["id"],"version":a["version"],"work_id":a["work_id"],"title":ledger.get_work(project,a["work_id"])["title"],
                         "body":a["body"],"do":do(a),"work_version":steps[a["id"]].get("work_version"),
                         "backup_for":a["owner"] if a["owner"]!=who else None,
                         "due":settings_overview.when(a["due_at"]) or None,"overdue":overdue(a["due_at"]),"waiting":waited(a["created_at"]),
                         "resume_when":a["resume_when"] or None,"evidence":a["evidence"] or None,"notice":notice or None})
        return rows

    def inventories(project):
        """The lists of GitHub issues that are Ready and that nobody took (page_api.Inventory), for Needs triage."""
        lists=[]
        feed=passive_feed(project,"github_ready")
        status=feed["status"].capitalize()+(f" · {feed['last_error']}" if feed["last_error"] else "")
        if feed["observed_at"]: status+=f" · Last reading {settings_overview.when(feed['observed_at'])}"
        data=feed["data"]
        if data: status+=f" · {data['repo']} · {data['target']} · {len(data['items'])} of {data['scoped_issue_count']} issues are Ready and not taken"
        lists.append({"title":"Ready on GitHub","status":status,
                      "issues":[{"number":row["number"],"title":row["title"],"href":f"https://github.com/{data['repo']}/issues/{row['number']}"}
                                for row in (data["items"] if data else [])]})
        return lists

    @app.get("/api/work",response_model=page_api.WorkList)
    def api_work(request:Request,view:str="actions"):
        """The views "My actions", "Completed" and "New requests" of the Work page (ui/src/WorkList.tsx)."""
        project=request.state.project
        who=actor(request,"read")
        if view not in ("triage","actions","completed"): raise HTTPException(404)
        records=work_in_view(ledger.list_work(project),view,who)
        actions=my_actions(project,who) if view=="actions" else []
        # An item with an action in the list above is not shown a second time.
        listed={a["work_id"] for a in actions}
        return {"view":view,"csrf":shell(request)["csrf"],"key":secrets.token_urlsafe(20),"can_add":editable(who,project,"write"),
                "saved":receipt_json(request),
                "actions":actions,"work":open_work(project,[r for r in records if r["id"] not in listed]),
                "inventories":inventories(project) if view=="triage" else []}

    def floor_attention(project):
        """What the floor opens with: feeds past their freshness window. Nothing when all is well (U-11, U-47)."""
        attention=[]
        feeds={"github_checks":"GitHub checks","github_ready":"GitHub Ready issues","github_repo":"GitHub repository","sonar":"Sonar analysis"}
        for source,name in feeds.items():
            feed=passive_feed(project,source)
            if feed["status"]=="stale":
                attention.append({"mark":"Old data","text":f"{name} · last good reading {settings_overview.when(feed['observed_at']) or 'none'}"
                                  +(f" · {feed['last_error']}" if feed["last_error"] else "")})
        return attention

    @app.get("/api/floor",response_model=page_api.Floor)
    def api_floor(request:Request,department:str="",mine:str=""):
        project=request.state.project
        who=actor(request,"read")
        every=ledger.list_work(project)
        titles={w["id"]:w["title"] for w in every}
        sessions=autopilot.sessions(project)
        reports,merges=autopilot.reports(project,100),autopilot.merges(project,100)
        where=standing(every,sessions,reports,merges,autopilot.queue(project))
        day_ago=datetime.now(timezone.utc)-timedelta(days=1)
        finished_day=(sum(r["report_at"]>day_ago.timestamp() for r in reports)
                      +sum(datetime.fromisoformat(m["at"])>day_ago for m in merges))
        # Only a reader with the "operate" grant sees which tool an agent uses, as on the Departments page.
        identity=access.allows(who,project,"operate")
        working=[{"work_id":s["work_id"],"title":titles.get(s["work_id"],f"GF-{s['work_id']}"),
                  "doing":DOING[s["purpose"]],
                  "tool":s["tool"].capitalize() if identity else None,
                  "working_for":waited(s["started_at"])}
                 for s in sessions if s["state"]=="working"]
        # The reader's open actions, and those offered to them as a notice backup (PRD 175). A to-do is not a decision.
        offered=workflow.backup_offers(project,who)
        actions=sorted((a for a in ledger.list_actions(project) if a["state"]=="open" and (a["owner"]==who or a["id"] in offered)),key=by_due)
        decisions=[{"body":a["body"],"work_id":a["work_id"],"title":titles[a["work_id"]],"due":settings_overview.when(a["due_at"]),
                    "overdue":overdue(a["due_at"]),"waiting":waited(a["created_at"])} for a in actions if a["kind"]!="todo"]
        attention=floor_attention(project)
        records=[r for r in every if r["state"] not in ("done","declined","duplicate")]
        floor=workflow.floor(project)
        departments=[d["role"] for d in floor]
        # A query parameter, so Back, reload and a shared link keep the filter (AF-037). The project filter is the project switch.
        if department: floor=[d for d in floor if d["role"]==department]
        if mine:
            # Mine: work you own or hold an open action on (U-05).
            held={a["work_id"] for a in actions}
            records=[r for r in records if r["owner"]==who or r["id"] in held]
        return {"autopilot_on":bool(autopilot.settings(project)["enabled"]),"working":working,"decisions":decisions,
                "finished_day":finished_day,
                "finished":[{**f,"work_id":f["id"],"at":settings_overview.when(f["at"].isoformat())} for f in where["finished"]],
                "next":[{**n,"work_id":n["id"]} for n in where["next"]],"deferred":where["deferred"],
                "stages":stages(autopilot.settings(project)["plan"],autopilot.target(project)[0]),
                "attention":attention,
                "saved":receipt_json(request),
                "capture":{"csrf":shell(request)["csrf"],"key":secrets.token_urlsafe(20)} if editable(who,project,"write") else None,
                "departments":departments,"department":department,"mine":bool(mine),"floor":floor,
                "work":open_work(project,records)}

    @app.get("/search")
    def search(request:Request,q:str=""):
        project=request.state.project
        actor(request,"read")
        q=q.strip()
        if len(q)>160: raise HTTPException(400)
        work=ledger.list_work(project)
        # A work ID, written GF-42, #42 or 42, opens that item; any other text matches work titles in this project.
        number=re.fullmatch(r"(?:GF-|#)?(\d+)",q,re.IGNORECASE)
        if number and any(w["id"]==int(number[1]) for w in work):
            return RedirectResponse(f"/work/{int(number[1])}",303)
        return react_page(request)

    @app.get("/api/search",response_model=page_api.Search)
    def api_search(request:Request,q:str=""):
        project=request.state.project
        actor(request,"read")
        q=q.strip()
        if len(q)>160: raise HTTPException(400)
        found=[w for w in ledger.list_work(project) if q.casefold() in w["title"].casefold()] if q else []
        return {"q":q,"work":open_work(project,found)}

    @app.post("/work")
    async def capture(request:Request):
        project=request.state.project
        who,f=await write_form(request,"write")
        kind=str(f.get("kind",""))
        if kind not in ("todo","request"): raise HTTPException(400)
        key,title,detail=str(f.get("key","")),str(f.get("title","")),str(f.get("detail",""))
        # A request needs its planned days from the start. A to-do is not on the roadmap.
        if kind=="request": item=ledger.capture_request(project,who,key,title,str(f.get("start","")),str(f.get("target","")),detail=detail)
        else: item=ledger.capture(project,who,key,title,detail=detail,kind=kind)
        return RedirectResponse(f"/work/{item['id']}",303)

    @app.post("/work/upstream")
    async def add_upstream(request:Request):
        """Bring an upstream issue, RFC or pull request into triage by its link. Its review stays upstream."""
        project=request.state.project
        who,f=await write_form(request,"write")
        link=str(f.get("link","")).strip()
        found=upstream_link(link,str(f.get("kind","")))
        # A public item enters private intake only from a repository enrolled in this project (PRD 273).
        if found is None or not repository_visible(project,found["repo"]):
            raise HTTPException(422,"Use the GitHub link of an issue, RFC or pull request in a repository enrolled in this project.")
        # The link is the item's origin, so adding the same link again returns the same receipt.
        item=ledger.capture_request(project,who,str(f.get("key","")),str(f.get("title","")),
                                    str(f.get("start","")),str(f.get("target","")),
                                    detail=str(f.get("detail","")),source=found["source"],origin=link)
        return RedirectResponse(f"/work/{item['id']}",303)

    def by_due(action):
        """Soonest due first, unscheduled last, then oldest first. Writers store due times with Z or +00:00."""
        due=datetime.fromisoformat(action["due_at"]) if action["due_at"] else datetime.max.replace(tzinfo=timezone.utc)
        return (due,action["id"])

    def saved_receipt(request):
        """The last save, named by ?saved=<work id> and for an action result &action=<action id> (FLOW-UX-07)."""
        project=request.state.project
        number=request.query_params.get("saved","")
        if not re.fullmatch("[1-9][0-9]{0,17}",number): return None
        try: rec=ledger.get_work(project,int(number))
        except LedgerNotFound: return None
        action=next((a for a in ledger.list_actions(project)
                     if str(a["id"])==request.query_params.get("action") and a["work_id"]==rec["id"]),None)
        # ?undo=<state> names the state the last triage move left; the receipt offers it only while the move can be undone.
        undo=request.query_params.get("undo","")
        return dict(receipt(rec),title=rec["title"],state=rec["state"],action=action,version=rec["version"],
                    acceptance=rec["acceptance"],undo=undo if undoable(undo,rec["state"]) else None,
                    no_undo=request.query_params.get("no_undo")=="1")

    def after_triage(project,work_id,undo=None,no_undo=False):
        """A triage decision opens the oldest request still awaiting triage, or the empty list (F-10)."""
        waiting=[w["id"] for w in ledger.list_work(project) if w["state"]=="needs_triage" and w["kind"]=="request" and w["id"]!=work_id]
        saved=dict(saved=work_id)
        if undo: saved["undo"]=undo
        if no_undo: saved["no_undo"]=1
        saved=urlencode(saved)
        return RedirectResponse(f"/work/{min(waiting)}?{saved}" if waiting else f"/?view=triage&{saved}",303)

    @app.get("/work/{number}")
    def item(request:Request,number:int):
        document=react_page(request)
        ledger.get_work(request.state.project,number)  # an item that does not exist gets the "not found" page
        return document

    def item_notices(project,who,actions):
        """The reader's notice of each action that they own or that is offered to them as a notice backup."""
        offered=workflow.backup_offers(project,who)
        return {a["id"]:n for a in actions if a["owner"]==who or a["id"] in offered
                for n in workflow.notice_status(project,a["id"]) if n["recipient"]==who}

    def item_decisions(project,rec,open_actions):
        """The triage decisions that the ledger accepts from the item's state, and the departments a backlog can go to."""
        decisions=[d for d in TRIAGE_DECISIONS.get(rec["state"],()) if not (d in ("todo","done") and rec["ever_ready"])]
        # An open blocker holds a blocked item (CONTROLS-03).
        if rec["state"]=="blocked" and open_actions: decisions=[]
        # A backlog belongs to a registered department; with none registered there is nowhere to route it.
        departments=[d["role"] for d in workflow.floor(project)] if "backlog" in decisions else []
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

    def item_messages(project,number,who):
        """The item's messages. A private message is shown only to the person who said or relayed it."""
        return [{"speaker":m["speaker"],"relayed_by":m["actor"] if m["actor"]!=m["speaker"] else None,
                 "private":m["visibility"]=="private","when":settings_overview.when(m["created_at"]),"body":m["body"]}
                for m in ledger.messages(project,number) if m["visibility"]=="public" or who in (m["speaker"],m["actor"])]

    @app.get("/api/work/{number}",response_model=page_api.WorkItem)
    def api_work_item(request:Request,number:int):
        """The work item page. work_item.py describes its forms and its details."""
        project=request.state.project
        who=actor(request,"read")
        rec=ledger.get_work(project,number)
        can=dict(write=editable(who,project,"write"),complete=editable(who,project,"own_action"),
                 triage=editable(who,project,"triage"),operate=editable(who,project,"operate"),
                 personal=is_personal(rec,who) and editable(who,project,"own_action"))
        actions=[a for a in ledger.list_actions(project) if a["work_id"]==number]
        open_actions=[a for a in actions if a["state"]=="open"]
        notices=item_notices(project,who,actions)
        decisions,departments=item_decisions(project,rec,open_actions)
        with closing(ledger._connect()) as db:
            # Who receives the exceptions of a department case (PRD 101).
            exceptions_to=escalation.current(db,project)
        delivery=workflow.delivery(project,number)
        plan,issue=ledger.plan(project,number),ledger.issue_intake(project,number)
        events=ledger.events(project,number)

        steps=owner_steps(project,open_actions)
        def open_action(a):
            return {"body":a["body"],"owner":a["owner"] or a["resolver"],"yours":a["owner"]==who,
                    "due":settings_overview.when(a["due_at"]),"overdue":overdue(a["due_at"]),
                    "note":" · ".join(action_notes(a,notices.get(a["id"]))) or None,
                    "forms":work_item.action_forms(rec,a,who,can,steps.get(a["id"]),notices.get(a["id"]))}

        # The newest session of the item, an open one first.
        sessions=autopilot.sessions(project,number)
        session=sessions[0] if sessions else None
        agent,stop=agent_panel(rec,session,who,can,open_actions,steps) if session else (None,[])
        saved=item_receipt(request)

        # Triage suggests the item's owner only while they can still read the project; the decision would refuse anyone else.
        decide=work_item.triage_form(rec,can,decisions=decisions,departments=departments,plan=plan,
            triage_owner=rec["owner"] if rec["owner"] and access.allows(rec["owner"],project,"read") else who)
        # A new item waits for this decision, so the page shows the form at the top. Later it is a seldom-used form.
        new=rec["state"]=="needs_triage"
        kind="Personal to-do" if rec["kind"]=="todo" else rec["kind"].capitalize()
        return {"id":rec["id"],"title":rec["title"],"kind":kind,"detail":rec["detail"] or "",
                "where":work_item.STATE_WORDS.get(rec["state"],rec["state"]),
                "stage":work_item.STAGES.get(rec["state"]) if rec["kind"]=="request" else None,
                "csrf":shell(request)["csrf"],"saved":saved,"decide":decide if new else None,"actions":[open_action(a) for a in open_actions],"agent":agent,
                "messages":item_messages(project,number,who),
                "message_form":work_item.message_form(rec,can),
                "history":[{"text":work_item.history_text(e),"linked":e["payload"].get("duplicate_of") or e["payload"].get("plan_from"),
                            "who":e["actor"],"when":settings_overview.when(e["created_at"])} for e in reversed(events)],
                "forms":([decide] if decide and not new else [])
                    +work_item.more_forms(rec,who,can,issue=issue,delivery=delivery,exceptions_to=exceptions_to)+stop,
                "facts":work_item.facts(rec,receipt=receipt(rec),
                    issue=issue,plan=plan,delivery=delivery,session=session,
                    # A department case: the Engineering work opened from it.
                    linked=[w for w in ledger.list_work(project) if w["origin"]==f"case/{number}"],
                    proposal=ledger.proposed_change(project,number),closed_actions=[a for a in actions if a["state"]!="open"],
                    artifacts=ledger.artifacts(project,number),
                    requests=autopilot.requests(session["id"]) if session else [])}

    @app.post("/work/{work_id}/personal")
    async def personal(request:Request,work_id:int):
        project=request.state.project
        who,f=await write_form(request,"own_action")
        try: version=int(str(f.get("version","")))
        except ValueError: raise HTTPException(400)
        revise(ledger,project,who,str(f.get("key","")),work_id,version,title=str(f.get("title","")),
               detail=str(f.get("detail","")),reopen=f.get("operation")=="reopen")
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    def triage_plan(project,f,state):
        """The plan that a triage move sends, and the item whose approved plan it reuses, if any."""
        plan={field:str(f.get("plan_"+field,"")) for field in PLAN_FIELDS}
        # Ready approves the plan; a plan sent back to triage is a proposed change.
        if state!="ready" and not (state=="needs_triage" and any(plan.values())): plan=None
        plan_from=str(f.get("plan_from","")).strip()
        plan_from=int(plan_from) if state=="ready" and re.fullmatch("[0-9]{1,18}",plan_from) else None
        if plan_from is not None:
            # Scheduled work may reuse its approved standard (PRD line 84): the earlier item's plan, unchanged.
            plan=ledger.plan(project,plan_from)
            if plan is None: raise HTTPException(422,f"GF-{plan_from} has no approved plan to reuse.")
        return plan,plan_from

    @app.post("/work/{work_id}/triage")
    async def triage(request:Request,work_id:int):
        project=request.state.project
        who,f=await write_form(request,"triage")
        owner=str(f.get("owner","")).strip() or None
        if owner and not access.allows(owner,project,"read"):
            raise HTTPException(422,f"Owner {owner} cannot read this project. Choose someone enrolled in it.")
        try: version=int(str(f.get("version","")))
        except ValueError: raise HTTPException(400)
        state=str(f.get("state",""))
        duplicate_of=str(f.get("duplicate_of","")).strip()
        department=str(f.get("department","")).strip() if state=="backlog" else None
        until=str(f.get("until","")).strip() or None if state=="deferred" else None
        plan,plan_from=triage_plan(project,f,state)
        before=ledger.get_work(project,work_id)
        ledger.transition(project,who,str(f.get("key","")),work_id,version,state,
                          owner=owner,reason=str(f.get("reason","")),acceptance=str(f.get("acceptance","")),
                          plan=plan,duplicate_of=int(duplicate_of) if re.fullmatch("[0-9]{1,18}",duplicate_of) else None,
                          department=department,plan_from=plan_from,until=until)
        after=ledger.get_work(project,work_id)
        # Undo applies the state recorded before this move (F-27).
        # It restores only the state, so a move that also changed the owner or the acceptance criteria has none, and
        # its receipt says why (AF-159).
        if not undoable(before["state"],after["state"]): return after_triage(project,work_id)
        if (before["owner"],before["acceptance"])!=(after["owner"],after["acceptance"]): return after_triage(project,work_id,no_undo=True)
        return after_triage(project,work_id,undo=before["state"])

    @app.post("/work/{work_id}/block")
    async def block(request:Request,work_id:int):
        """The steward holds a request and names its resolver, next action, resume condition and due time (FLOW-02)."""
        project=request.state.project
        who,f=await write_form(request,"triage")
        resolver=str(f.get("resolver","")).strip()
        if not access.allows(resolver,project,"own_action"):
            raise HTTPException(422,"The resolver must be someone enrolled in this project who can take actions.")
        try: version=int(str(f.get("version","")))
        except ValueError: raise HTTPException(400)
        # The form's datetime-local field carries no zone; its label says UTC.
        ledger.block(project,who,str(f.get("key","")),work_id,version,resolver,str(f.get("next_action","")),
                     str(f.get("resume_when","")),str(f.get("due",""))+"+00:00")
        return after_triage(project,work_id)

    @app.post("/api/work/{work_id}/schedule")
    async def schedule(request:Request,work_id:int):
        """A steward sets or clears a request's start and target days on the roadmap. The Roadmap page sends the
        form and reads the answer, so a refusal is JSON too (error_page)."""
        project=request.state.project
        who,f=await write_form(request,"triage")
        try: version=int(str(f.get("version","")))
        except ValueError: raise HTTPException(400)
        if f.get("operation")=="clear": start=target=None
        else: start,target=str(f.get("start","")),str(f.get("target",""))
        ledger.schedule(project,who,str(f.get("key","")),work_id,version,start,target)
        return {}

    @app.post("/work/{work_id}/linked")
    async def link_engineering(request:Request,work_id:int):
        """A department opens Engineering work for its case and keeps the case (PRD 101). The work enters Needs triage."""
        project=request.state.project
        who,f=await write_form(request,"triage")
        if ledger.get_work(project,work_id)["state"]!="backlog":
            raise HTTPException(409,"Open linked Engineering work from a case in a department backlog.")
        linked=ledger.capture(project,who,str(f.get("key","")),str(f.get("title","")),detail=str(f.get("detail","")),
                              source="department case",origin=f"case/{work_id}")
        return RedirectResponse(f"/work/{linked['id']}",303)

    @app.post("/work/{work_id}/exception")
    async def escalate_exception(request:Request,work_id:int):
        project=request.state.project
        who,f=await write_form(request,"triage")
        escalation.escalate(ledger,project,who,str(f.get("key","")),work_id,kind=str(f.get("kind","")),
                            note=str(f.get("note","")))
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/qa-gate")
    async def qa_gate(request:Request,work_id:int):
        project=request.state.project
        who,f=await write_form(request,"triage")
        snapshot=passive_feed(project,"github_checks")
        next_check=(datetime.now(timezone.utc)+timedelta(minutes=30)).isoformat()  # the CI feed's freshness window
        try:
            quality.gate_checks(project,who,str(f.get("key","")),work_id,snapshot,
                                resolver=workflow.grant(project)["steward"],next_check=next_check)
        except (LedgerConflict,LedgerInvalid,LedgerNotFound) as refused:
            raise HTTPException(409,str(refused))  # The gate's refusals are fixed text naming what it needs.
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/issue")
    async def describe_issue(request:Request,work_id:int):
        project=request.state.project
        who,f=await write_form(request,"triage")
        ledger.describe_issue(project,who,str(f.get("key","")),work_id,shepherd=str(f.get("shepherd","")),size=str(f.get("size","")),
                              criteria=str(f.get("criteria","")),requirements=str(f.get("requirements","")))
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/messages")
    async def post_message(request:Request,work_id:int):
        project=request.state.project
        actor(request,"read")
        # A reply on a to-do takes the role that may hold a to-do; a message on other work takes a writer (U-96).
        todo=ledger.get_work(project,work_id)["kind"]=="todo"
        who,f=await write_form(request,"own_action" if todo else "write")
        ledger.post_message(project,who,str(f.get("key","")),work_id,str(f.get("body","")))
        return RedirectResponse(f"/work/{work_id}?saved={work_id}"+("#replies" if todo else ""),303)

    # The board stores the link and its SHA-256 only; the bytes stay in authorized storage (DATA-01).
    @app.post("/work/{work_id}/artifacts")
    async def attach_artifact(request:Request,work_id:int):
        project=request.state.project
        who,f=await write_form(request,"write")
        ledger.attach_artifact(project,who,str(f.get("key","")),work_id,str(f.get("uri","")),
                    str(f.get("sha256","")),scope=str(f.get("scope","")))
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/delivery")
    async def plan_delivery(request:Request,work_id:int):
        project=request.state.project
        who,f=await write_form(request,"triage")
        workflow.plan_delivery(project,who,str(f.get("key","")),work_id,kind=str(f.get("kind","")),
                    verifier_role=str(f.get("verifier_role","")),repo=str(f.get("repo","")),target=str(f.get("target","")),
                    external=f.get("external")=="yes",waivers=f.get("waivers")=="yes")
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/children")
    async def add_child(request:Request,work_id:int):
        project=request.state.project
        who,f=await write_form(request,"triage")
        child=str(f.get("child",""))
        # int() also accepts non-ASCII digits, so the work number is checked as plain digits first.
        if not re.fullmatch("[0-9]{1,18}",child):
            raise HTTPException(400,"Name the child by its work item number.")
        workflow.add_child(project,who,str(f.get("key","")),work_id,int(child),
                    required=f.get("required")=="yes",outcome=str(f.get("outcome","")))
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/children/{child}/accept")
    async def accept_child(request:Request,work_id:int,child:int):
        project=request.state.project
        who,f=await write_form(request,"own_action")
        workflow.accept_child(project,who,str(f.get("key","")),work_id,child,
                    revision=str(f.get("revision","")),evidence=str(f.get("evidence","")))
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/children/{child}/dispose")
    async def dispose_child(request:Request,work_id:int,child:int):
        project=request.state.project
        who,f=await write_form(request,"own_action")
        workflow.dispose_child(project,who,str(f.get("key","")),work_id,child,revision=str(f.get("revision","")),
                    reason=str(f.get("reason","")),scope=str(f.get("scope","")),expires_at=str(f.get("expires_at","")) or None)
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/children/{child}/reopen")
    async def reopen_child(request:Request,work_id:int,child:int):
        project=request.state.project
        who,f=await write_form(request,"own_action")
        workflow.reopen_child(project,who,str(f.get("key","")),work_id,child,reason=str(f.get("reason","")))
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/close")
    async def close_parent(request:Request,work_id:int):
        project=request.state.project
        who,f=await write_form(request,"own_action")
        # The recovery holds on open work end at this disposition (PRD line 158, SVC-02). The journal opens before the close
        # so a journal that cannot open leaves the work open.
        journal=Journal(root/"dispatch-journal",database=ledger.path)
        workflow.close_parent(project,who,str(f.get("key","")),work_id,revision=str(f.get("revision","")),
                    acceptance_event=str(f.get("acceptance_event","")),delivery_event=str(f.get("delivery_event","")) or None)
        # shortcut: a release that fails after the close leaves its hold in place (more retention, never less);
        # a retry with the same key releases the rest. Add an operator release command if that is ever seen.
        for holder in journal.active_pins(project,str(work_id)):
            journal.release_pin(project,str(work_id),holder,who)
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/observations")
    async def observe_delivery(request:Request,work_id:int):
        """A project member records what was observed after delivery (PRD line 72)."""
        project=request.state.project
        who,f=await write_form(request,"own_action")
        workflow.observe_delivery(project,who,str(f.get("key","")),work_id,observation=str(f.get("observation","")))
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/invalidate")
    async def invalidate_delivery(request:Request,work_id:int):
        """The steward records a signed upstream failure of a delivered parent; it opens one linked follow-up (PRD lines 126, 225)."""
        project=request.state.project
        who,f=await write_form(request,"own_action")
        owner=str(f.get("owner","")).strip()
        if not access.allows(owner,project,"own_action"):
            raise HTTPException(422,"The remediation owner must be someone enrolled in this project who can take actions.")
        workflow.invalidate_delivery(project,who,str(f.get("key","")),work_id,revision=str(f.get("revision","")),
                    event=str(f.get("event","")),owner=owner,next_check=utc_field(str(f.get("next_check",""))))
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/actions/{action_id}/recovery")
    async def resolve_invalidation(request:Request,work_id:int,action_id:int):
        project=request.state.project
        who,f=await write_form(request,"own_action")
        if not any(a["id"]==action_id and a["work_id"]==work_id for a in ledger.list_actions(project)):
            raise HTTPException(404,"Not found")
        workflow.resolve_invalidation(project,who,str(f.get("key","")),action_id,event=str(f.get("event","")))
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.post("/work/{work_id}/actions/{action_id}/complete")
    async def complete(request:Request,work_id:int,action_id:int):
        project=request.state.project
        who,f=await write_form(request,"own_action")
        action=next((a for a in ledger.list_actions(project,who) if a["id"]==action_id and a["work_id"]==work_id),None)
        if not action: raise HTTPException(404)
        try: version=int(str(f.get("version","")))
        except ValueError: raise HTTPException(400)
        key=str(f.get("key","")); evidence=str(f.get("evidence",""))
        if action["kind"]=="agent":
            autopilot.close(project,work_id,action_id,who,key,version)
        else:
            ledger.resolve_action(project,who,key,action_id,version,evidence)
        # The result's receipt opens on my next open action by due time, or on My actions (F-11). Done on the
        # My actions list keeps the list open, so the reader can close the next one there.
        mine=[a for a in ledger.list_actions(project,who) if a["state"]=="open" and a["id"]!=action_id]
        saved=f"saved={work_id}&action={action_id}"
        if mine and f.get("from")!="work":
            return RedirectResponse(f"/work/{min(mine,key=by_due)['work_id']}?{saved}",303)
        return RedirectResponse(f"/?view=actions&{saved}",303)

    @app.post("/work/{work_id}/actions/{action_id}/proposal")
    async def decide_proposal(request:Request,work_id:int,action_id:int):
        """The owner approves or declines an agent's improvement proposal, or the autopilot's request for another
        size of a department; the decision closes the action."""
        project=request.state.project
        # Approving puts the item into Needs triage, so it needs triage authority.
        who,f=await write_form(request,"triage")
        # A change of the size needs the same grant as the size on the Departments page.
        if ledger.get_work(project,work_id)["title"].startswith(SIZE_REQUEST) and not editable(who,project,"tune"):
            raise HTTPException(403,"Access denied")
        try: work_version,action_version=int(str(f.get("work_version",""))),int(str(f.get("version","")))
        except ValueError: raise HTTPException(400)
        if f.get("decision") not in ("approve","decline"): raise HTTPException(400)
        autopilot.decide(project,work_id,action_id,who,str(f.get("key","")),work_version,action_version,f.get("decision")=="approve",
                         str(f.get("note","")))
        return RedirectResponse(f"/?view=actions&saved={work_id}&action={action_id}",303)

    @app.post("/work/{work_id}/actions/{action_id}/acknowledge")
    async def acknowledge(request:Request,work_id:int,action_id:int):
        project=request.state.project
        who,f=await write_form(request,"own_action")
        # A backup may acknowledge the notice offered to them; the action stays its owner's.
        if not (action_id in workflow.backup_offers(project,who) or any(a["id"]==action_id and a["work_id"]==work_id
                and a["state"]=="open" for a in ledger.list_actions(project,who))):
            raise HTTPException(404)
        workflow.acknowledge(project,who,str(f.get("key","")),action_id,
            authorize=lambda actor,p,w,a,ch: actor==who and p==project and w==work_id and a==action_id and access.allows(actor,p,"own_action"))
        return RedirectResponse(f"/work/{work_id}?saved={work_id}",303)

    @app.get("/measures")
    def measures(request:Request,area:str="QA"):
        if area not in AREAS: raise HTTPException(404)
        if "project" in request.query_params and request.query_params["project"]!=request.state.project:
            raise HTTPException(403,"Select this project before opening its drilldown")
        return react_page(request)  # React draws each area from its route under /api/measures

    # ---- Measures, the area "Usage". measure_pages.py makes the answers. ----

    def measures_reader(request):
        """The project and the reader of a Measures area."""
        project=request.state.project
        if "project" in request.query_params and request.query_params["project"]!=project:
            raise HTTPException(403,"Select this project before opening its drilldown")
        return project,actor(request,"read")

    @app.get("/api/measures/usage",response_model=page_api.UsageMeasures)
    def api_usage(request:Request):
        project,who=measures_reader(request)
        today=datetime.now(timezone.utc)
        days=[(today-timedelta(days=13-n)).date().isoformat() for n in range(14)]
        return measure_pages.usage(
            days=days,
            # The autopilot's own Claude, Codex and agy readings, as Departments shows them to the same people.
            plans=autopilot.usage() if access.allows(who,project,"operate") else None,
            counted=autopilot.tokens(days[0]),
            runs=autopilot.runs_by_tool(project,(today-timedelta(days=14)).isoformat()),
            titles=autopilot.tool_titles())

    @app.get("/api/measures/flow",response_model=page_api.Flow)
    def api_flow(request:Request):
        """The data of the Measures area "Factory flow"."""
        project,_=measures_reader(request)
        rows,now=autopilot.factory_rows(project),datetime.now(timezone.utc)
        health_status,health_tone,health=factory_measures.health(rows,now)
        return {
            "health_status":health_status,"health_tone":health_tone,"health":health,
            "numbers":factory_measures.flow_numbers(rows,now),"control":factory_measures.flow_charts(rows,now),
            "in_out":factory_measures.in_out(rows["items"],rows["moves"],now),"stages":factory_measures.stages(rows,now),
            "queue":flow_queue(waiting_work(ledger,project,now)),
            "sessions":agent_sessions(project),
            "qa_summary":autopilot.qa_summary()}

    @app.get("/api/measures/quality",response_model=page_api.Quality)
    def api_quality(request:Request):
        """The data of the page "Quality" of Measures. The page sends its own query."""
        project,query=request.state.project,request.query_params
        if "project" in query and query["project"]!=project:
            raise HTTPException(403,"Select this project before opening its drilldown")
        actor(request,"read")
        feeds={name:passive_feed(project,name) for name in ("github_checks","sonar")}
        for feed in feeds.values(): feed["scope_status"]=scope_status(feed)
        checks,sonar=feeds["github_checks"]["data"],feeds["sonar"]["data"]
        findings=findings_view(sonar) if sonar else None
        # The page shows each file of the folder and cuts the list itself, so the ranking has no pages.
        ranking=live_ranking(project,{**query,"show":"all"},sonar) if sonar else None
        status,tone,tiles=quality_page.top(checks,sonar)
        rows,now=autopilot.factory_rows(project),datetime.now(timezone.utc)
        return {
            "status":status,"tone":tone,"warnings":quality_page.warnings(feeds),"tiles":tiles,
            "numbers":factory_measures.quality_numbers(rows,now),
            "process":factory_measures.quality_charts(rows,now),
            "charts":quality_page.charts(sonar,sonar and new_findings_chart(sonar["new_findings"])),
            "hardest":quality_page.hardest_files(sonar),
            "families":[{"name":r["name"],"value":r["value"],"share":r["share"]} for r in findings["rows"]] if findings else [],
            "records":quality_page.records(feeds,findings),
            "files":ranking and quality_page.files(ranking)}

    @app.get("/improvements")
    def improvements_page(request:Request):
        return react_page(request)

    @app.get("/api/improvements",response_model=page_api.Improvements)
    def api_improvements(request:Request):
        """The process improvements that the agents proposed (improvement.py) with the result of each one
        (factory_measures.verdict), and the proposals that wait for the reader's approval in My actions."""
        project=request.state.project
        who=actor(request,"read")
        work=ledger.list_work(project)
        asked={a["work_id"] for a in ledger.list_actions(project) if a["state"]=="open" and a["owner"]==who}
        verdicts=factory_measures.verdicts(work,autopilot.factory_rows(project),datetime.now(timezone.utc))
        return {"rows":[row|verdicts[row["id"]] for row in improvement.rows(work)],
                "waiting":[{"id":w["id"],"title":w["title"].removeprefix("Improvement: ")}
                           for w in work if is_proposal(w) and w["title"].startswith("Improvement: ")
                           and w["id"] in asked],
                "sessions":agent_sessions(project)}

    @app.get("/roadmap")
    def roadmap_page(request:Request):
        return react_page(request)

    @app.get("/api/roadmap",response_model=page_api.Roadmap)
    def api_roadmap(request:Request):
        who=actor(request,"read")
        project=request.state.project
        query=request.query_params
        zoom=query.get("zoom","month")
        if zoom not in ROADMAP_ZOOMS: raise HTTPException(404)
        today=datetime.now(settings_overview.READER_ZONE.get()).date()
        # Two charts: the product's requests, and the Gemba process improvements. The process chart shows what the
        # agents report about the flow of work: the proposals ("Improvement: ") and the flow signals ("Signal: "),
        # as autopilot._fill_forms titles them.
        board=query.get("board","product")
        if board not in ("product","gemba"): raise HTTPException(404)
        gemba=lambda w: w["title"].startswith(("Improvement: ","Signal: "))
        work=[w for w in ledger.list_work(project) if gemba(w)==(board=="gemba")]
        # The reader's day of each time stamp. shortcut: a completed request ends on the day of its last change; give
        # the end its own record when completed requests change later.
        day=lambda stamp: datetime.fromisoformat(stamp).astimezone(settings_overview.READER_ZONE.get()).date()
        started={work_id:day(stamp) for work_id,stamp in autopilot.first_starts(project).items()}
        finished={w["id"]:day(w["updated_at"]) for w in work if w["state"]=="done"}
        chart=roadmap(work,ledger.work_dates(project),today,zoom,query.get("q","")[:160],
                      query.get("done")=="1",autopilot.sessions(project),autopilot.queue(project),board,
                      ledger.first_plans(project),started,finished)
        return {**chart,"can_plan":editable(who,project,"triage"),"csrf":request.state.session["csrf"]}

    @app.get("/help")
    def help_page(request:Request):
        return react_page(request)

    @app.get("/api/help",response_model=page_api.Help)
    def api_help(request:Request):
        actor(request,"read")
        return {"groups":HELP_CONTENTS}

    @app.get("/api/help/search",response_model=page_api.HelpAnswers)
    def api_help_search(request:Request,q:str=""):
        """The form sections of Help that match a question, for the search field of the Help page and for the help
        bubble of each server page (U-93)."""
        actor(request,"read")
        if len(q)>160: raise HTTPException(400)
        return {"answers":best_sections(q,limit=8)}

    @app.get("/departments")
    def departments(request:Request):
        return react_page(request)

    @app.get("/alerts")
    def alerts(request:Request):
        return react_page(request)

    @app.get("/agents")
    def agents(request:Request):
        return react_page(request)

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

    @app.get("/api/agents",response_model=page_api.Agents)
    def api_agents(request:Request):
        actor(request,"operate")
        project=request.state.project
        work,_,active_at=autopilot.qa_work()
        report=work.get("now")
        qa={"name":"Factory QA Agent","state":qa_screen_state(active_at),
            "last_activity":seconds_shown(active_at) if active_at else None,"detail":report["text"] if report else None}
        with closing(ledger._connect()) as db:
            return {"sessions":agents_page.sessions(db,project,settings_overview.when),
                    "background":[agents_page.factory_lead(db,project,settings_overview.when),qa],
                    "jobs":agents_page.scheduled_jobs(db,settings_overview.when)}

    @app.get("/api/alerts",response_model=page_api.Alerts)
    def api_alerts(request:Request):
        actor(request,"operate")
        # What the factory QA lead does (factory_qa.py), so that the owner sees whether each alert is in work.
        work,told,active_at=autopilot.qa_work()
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
                          for a in autopilot.alerts()],
                "waits":[{"at":at(w["at"]),"work_id":w["work_id"],"wait":w["wait"],"action":w["action"]}
                         for w in autopilot.qa_waits()]}

    def department_agents(project,identity):
        """The autopilot sessions and the enrolled agents, by department. Only a reader with `identity` sees who each agent is."""
        # The autopilot's sessions work in the departments too, so the page lists them with the enrolled agents.
        agents=[{"department":DEPARTMENTS[s["purpose"]],"name":"Autopilot" if identity else None,
                 "identity":f"{s['tool'].capitalize()} · agent container · {s['name']}" if identity else None,
                 "state":{"working":"Working","needs_you":"Needs you","finished":"Finished"}[s["state"]]
                         +(f" · {s['reason']}" if s["reason"] else ""),
                 "work_id":s["work_id"],"work_href":f"/work/{s['work_id']}#agent","stage":s["purpose"]}
                for s in autopilot.sessions(project)]
        for r in workflow.roster(project):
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

    def tool_rows():
        """Each session tool with its version, its state, the result of its last update and the open step."""
        return [{"tool":t["title"] or t["tool"].capitalize(),"version":t["version"],
                 "status":"Ready" if t["usable"] else "Not signed in" if t["installed"] else "Not installed",
                 "last_update":f"{t['result']}, {settings_overview.utc(t['tried'])}" if t["tried"] else "",
                 "update_failed":bool(t["tried"]) and t["result"].startswith("Failed"),
                 "next_step":tool_next_step(t)}
                for t in autopilot.tools()]

    @app.get("/api/departments",response_model=page_api.Departments)
    def api_departments(request:Request):
        project=request.state.project
        who=actor(request,"read")
        # Only a reader with the "operate" grant sees who an agent is and how much of each tool's plan is used.
        identity=access.allows(who,project,"operate")
        agents=department_agents(project,identity)
        tools=tool_rows() if identity else []
        usage=autopilot.usage()
        readings=[{**r,"resets":settings_overview.utc(r["resets_at"]),"read":settings_overview.utc(r["observed"])}
                  for r in usage["readings"]]
        settings=autopilot.settings(project)
        departments=[{**d,"noted_at":settings_overview.when(d["noted_at"]) if d["noted_at"] else ""}
                     for d in autopilot.departments(project)]
        return {"departments":departments,"agents":agents,"tools":tools,
                "usage":{**usage,"readings":readings} if identity and readings else None,
                "autopilot_on":bool(settings["enabled"]),"total":settings["max_sessions"],
                "can_change":editable(who,project,"tune"),"csrf":shell(request)["csrf"],"key":secrets.token_urlsafe(20)}

    @app.get("/operations")
    def ops(request:Request):
        return react_page(request)

    @app.get("/settings")
    def settings_address(request:Request):
        """The Settings page has the address /operations: the links of other pages and each save go there."""
        return RedirectResponse("/operations",303)

    @app.get("/api/operations",response_model=page_api.Operations)
    def api_operations(request:Request):
        """What the Settings page shows. This route reads the records; operations_page.py makes each part of the page
        and gives a form only to a reader who may use it."""
        project=request.state.project
        who=actor(request,"read")
        roles=[{"role":d["role"],"slots":d["slots"]} for d in workflow.floor(project)]
        with closing(ledger._connect()) as db:
            limit={"ceiling":usage_limit.usage_ceiling(db),"warning":usage_limit.usage_warning(db)}
            node_rows=nodes.nodes(db)
            limit_values=limits.all_values(db,project)
        with closing(ledger._connect()) as db, db:
            phone_rows=[[name,p["server"],p["topic"]] for name,p in notice_sender.ntfy_accounts(db)[0].items()]
        grants,changes=access.project_grants(project)
        settings=settings_overview.overview(ledger,project,primary,roles,limit,workflow.roster(project),
                                            grants,changes,who,access.allows(who,project,"operate"))
        can_operate,can_tune=editable(who,project,"operate"),editable(who,project,"tune")
        delegated=[r["role"] for r in roles if access.delegated(who,project,r["role"])] if can_tune else []
        auto=autopilot.settings(project)
        saved=request.query_params.get("saved","")
        undo=setting_undo(ledger,project,who,saved)
        return {
            "csrf":request.state.session["csrf"],"saved":SAVES.get(saved),
            "undo":undo and work_item.form("Undo",undo["route"],[work_item.hidden(k,v) for k,v in undo["fields"].items()],
                                           button=f"Undo · back to {undo['before']}"),
            "autopilot_on":bool(auto["enabled"]),"agents_limit":auto["max_sessions"],
            "agents_working":sum(s["state"]=="working" for s in autopilot.sessions(project)),
            "repository":autopilot.target(project)[0],"work_branch":auto["branch"],
            "autopilot_forms":operations_page.autopilot_forms(auto) if can_operate else [],
            # The parts in the order of the page: each group, and in a group the part that the reader uses most.
            "parts":[
                operations_page.usage_limit(settings["workspace"],limit,project==primary and can_operate),
                operations_page.limits(limit_values,limits.KEYS,can_operate),
                operations_page.notices(settings["notices"],can_tune),
                operations_page.exception_escalation(settings["escalation"],who,can_operate),
                operations_page.access(settings["access"],access.active_roles(),
                                       access.unassigned_actions() if access.allows(who,project,"operate") else [],
                                       can_operate),
                operations_page.departments(settings["departments"],delegated,can_operate),
                operations_page.models(autopilot.models(),autopilot.tool_titles(),can_operate),
                operations_page.keys(sonar_key.state(settings_overview.recorded(ledger,project,[sonar_key.COMMAND])),
                                     autopilot.target(project)[0],can_operate),
                operations_page.phones(phone_rows if can_operate else [],project==primary and can_operate),
                operations_page.nodes(node_rows,nodes.authorized_line(root) if can_operate else "",
                                      project==primary and can_operate),
                operations_page.projects([[p,autopilot.target(p)[0]] for p in request.state.projects],primary,
                                         project==primary and can_operate),
            ]}

    def confirm_step(message,button):
        """The answer to a high-impact form that arrives without its confirmation. The page shows the message and a
        button with this label; the button sends the form again with confirm=yes."""
        return JSONResponse({"detail":message,"confirm":button},428)

    async def unconfirmed(request,permission):
        """True when a high-impact form arrives without its confirmation. The route then shows the confirmation step
        before write_form, so the step prepares no receipt and changes nothing."""
        who=actor(request,permission)
        form=await request.form()
        return editable(who,request.state.project,permission) and form.get("confirm")!="yes"

    # Access changes live in access.sqlite with their own history, so like a personal setting they record no ledger
    # command and need no work-mode receipt. The owner confirms each one with their password.
    async def access_form(request):
        """The project owner and their access form, after the same checks as every other board write."""
        who=actor(request,"operate")
        form=await request.form()
        session=request.state.session
        if session["project"]!=request.state.project or not valid_csrf(str(form.get("csrf","")),session["csrf"]):
            raise HTTPException(403,"Form expired")
        return who,form

    async def owner_unconfirmed(request,who,form):
        """Why the owner's reason and password do not confirm the change, or an empty string when they do."""
        if not str(form.get("reason","")).strip():
            return "Give a reason for the access change."
        if not await password_confirms(request,who,str(form.get("owner_password",""))):
            return "Your password did not confirm the change. Enter it again, or retry later."
        return ""

    async def password_confirms(request,who,password):
        """True when this is the password of the signed-in account. The sign-in limiter counts each wrong password."""
        peer=request.client.host if request.client else "local"
        token=await run_in_threadpool(access.login,who,password[:1024],peer)
        if token:
            access.logout(token)
        return bool(token)

    @app.post("/operations/access/grant")
    async def grant_access(request:Request):
        """The owner grants an account a role here, or changes it. A password invites a new account."""
        project=request.state.project
        who,form=await access_form(request)
        name,role=str(form.get("name","")).strip(),str(form.get("role",""))
        days,password=str(form.get("days","")).strip(),str(form.get("password",""))
        if not 1<=len(name)<=128:
            problem="Enter an account name of 1 to 128 characters."
        elif days and not (days.isdigit() and 1<=int(days)<=3650):
            problem="Enter the days until the grant expires, 1 to 3650. Only an owner grant may have no expiry."
        elif password and len(password)<12:
            problem="Use at least 12 characters for the new account's password."
        else:
            problem=await owner_unconfirmed(request,who,form)
        if problem:
            raise HTTPException(400,problem)
        until_s=int(time.time())+int(days)*86400 if days else None
        try:
            access.enroll(name,password_hash(password) if password else None,project,role,until_s,
                          str(form["reason"]).strip(),actor=who)
        except ValueError as refused:
            raise HTTPException(400,str(refused))
        return redirect_saved("/operations#settings-access","grant")

    @app.post("/operations/access/password")
    async def reset_access_password(request:Request):
        """The owner sets a new password for an account of this project. The account's sessions and passkeys end."""
        who,form=await access_form(request)
        name,password=str(form.get("name","")),str(form.get("password",""))
        problem=await owner_unconfirmed(request,who,form)
        if not problem and name not in {g["name"] for g in access.project_grants(request.state.project)[0]}:
            problem="No account of this project has this name."
        if not problem and not 12<=len(password)<=1024:
            problem="Use a password of 12 characters or more."
        if problem:
            raise HTTPException(400,problem)
        access.reset_password(name,password_hash(password))
        return redirect_saved("/operations#settings-access","password-reset")

    @app.post("/operations/access/role")
    async def change_role(request:Request):
        """The owner changes the actions of one role. The change applies to each project of the board."""
        who,form=await access_form(request)
        problem=await owner_unconfirmed(request,who,form)
        if problem:
            raise HTTPException(400,problem)
        roles=access.active_roles()
        role=str(form.get("role",""))
        if role not in roles:
            raise HTTPException(400,"Select a role.")
        actions=[a.strip() for a in str(form.get("actions","")).split(",") if a.strip()]
        try:
            access.change_policy(roles|{role:actions},access.active_policy_version(),who,str(form["reason"]).strip(),"active")
        except ValueError as refused:
            raise HTTPException(400,str(refused))
        return redirect_saved("/operations#settings-access","role")

    @app.post("/operations/access/revoke")
    async def revoke_access(request:Request):
        project=request.state.project
        who,form=await access_form(request)
        name=str(form.get("name",""))
        problem=await owner_unconfirmed(request,who,form)
        if problem:
            raise HTTPException(400,problem)
        try:
            access.revoke(name,project,str(form["reason"]).strip(),actor=who)
        except ValueError as refused:
            raise HTTPException(400,str(refused))
        return redirect_saved("/operations#settings-access","revoke")

    @app.post("/operations/project")
    async def add_project(request:Request):
        """The owner connects one more repository to the factory as a new project, and becomes its owner. The
        owner's password confirms it. The ledger records the command in the new project."""
        who=actor(request,"operate")
        form=await request.form()
        session=request.state.session
        if session["project"]!=request.state.project or not valid_csrf(str(form.get("csrf","")),session["csrf"]):
            raise HTTPException(403,"Form expired")
        if request.state.project!=primary or not editable(who,primary,"operate"):
            raise HTTPException(403,f"Only the owner adds a project, from the {primary} project")
        name,repository=str(form.get("name","")).strip(),str(form.get("repository","")).strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}",name):
            raise HTTPException(400,"Give the project a name of 1 to 40 letters, digits, hyphens, dots or underscores.")
        # The same form that the agent host accepts (gemba/agents/agent_host/gemba-session).
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*",repository) or len(repository)>140:
            raise HTTPException(400,"Give the repository as GitHub names it, for example example/project.")
        if not await password_confirms(request,who,str(form.get("owner_password",""))):
            raise HTTPException(400,"Your password did not confirm the change. Enter it again, or retry later.")
        try: registered=workflow.grant(name)["repos"]
        except LedgerConflict: registered=None  # no project has this name
        if registered not in (None,[repository]):
            raise HTTPException(409,f"A project with the name {name} exists. Choose another name.")
        # The same key makes a second send of the same form safe: the ledger answers it with the first result.
        workflow.register_project(name,who,"add-project",revision=1,steward=who,repos=[repository],hosts=[])
        access.enroll(who,None,name,"owner",reason="Added the project on the board",actor=who)
        return redirect_saved("/operations#settings-projects","project")

    # ---- Nodes: the machines that run the agent sessions (nodes.py). One list holds for all projects. ----

    async def node_form(request):
        """The owner and the form of a change to the nodes or the phones. One list of each holds for all projects,
        so they are set from the primary project."""
        who,f=await write_form(request,"operate")
        if request.state.project!=primary:
            raise HTTPException(403,f"Set this from the {primary} project")
        return who,f

    @app.post("/operations/nodes/add")
    async def add_node(request:Request):
        who,f=await node_form(request)
        try: port=int(str(f.get("port","22")))
        except ValueError: raise HTTPException(400,"The SSH port is a number from 1 to 65535.")
        try:
            nodes.add_node(ledger,primary,who,str(f.get("key","")),str(f.get("name","")).strip(),
                           str(f.get("target","")).strip(),["agents"],port)
        except LedgerInvalid as exc: raise HTTPException(400,str(exc))
        return redirect_saved("/operations#settings-nodes","node")

    @app.post("/operations/nodes/remove")
    async def remove_node(request:Request):
        who,f=await node_form(request)
        try: nodes.remove_node(ledger,primary,who,str(f.get("key","")),str(f.get("name","")))
        except LedgerInvalid as exc: raise HTTPException(400,str(exc))
        return redirect_saved("/operations#settings-nodes","node-removed")

    @app.post("/operations/nodes/test")
    async def test_node(request:Request):
        """Ask the node's session script for its list of sessions. The first test accepts the node's host key."""
        _,f=await node_form(request)
        with closing(ledger._connect()) as db:
            node=next((n for n in nodes.nodes(db) if n["name"]==str(f.get("name",""))),None)
        if node is None: raise HTTPException(400,"No node has this name.")
        try: await run_in_threadpool(app.state.node_host(nodes.ssh_command(root,node,first_contact=True)).list)
        except (OSError,HostError) as exc:
            raise HTTPException(409,f"The board could not reach the node: {exc}")
        return redirect_saved("/operations#settings-nodes","node-tested")

    @app.post("/operations/notices/set")
    async def set_phone(request:Request):
        who,f=await node_form(request)
        try:
            notice_sender.set_phone(ledger,primary,who,str(f.get("key","")),*(str(f.get(name,"")).strip()
                                    for name in ("account","server","topic","token")))
        except LedgerInvalid as exc: raise HTTPException(400,str(exc))
        return redirect_saved("/operations#settings-phones","phone")

    @app.post("/operations/notices/remove")
    async def remove_phone(request:Request):
        who,f=await node_form(request)
        try: notice_sender.remove_phone(ledger,primary,who,str(f.get("key","")),str(f.get("account","")))
        except LedgerInvalid as exc: raise HTTPException(400,str(exc))
        return redirect_saved("/operations#settings-phones","phone-removed")

    @app.post("/operations/usage-ceiling")
    async def usage_ceiling(request:Request):
        project=request.state.project
        who,f=await write_form(request,"operate")
        # One ceiling covers every project, so it is set from the primary project.
        if project!=primary:
            raise HTTPException(403,f"Set the usage ceiling from the {primary} project")
        try: percent,warning=int(str(f.get("percent",""))),int(str(f.get("warning","")))
        except ValueError: raise HTTPException(400,"Enter whole percents from 1 to 100.")
        try: usage_limit.set_usage_ceiling(ledger,project,who,str(f.get("key","")),percent,warning)
        except LedgerInvalid as exc: raise HTTPException(400,str(exc))
        return redirect_saved("/operations#settings-workspace","usage-ceiling")

    @app.post("/operations/limits")
    async def save_limits(request:Request):
        """The owner changes the limits of the autopilot for this project (settings.py)."""
        who,f=await write_form(request,"operate")
        try: values={key:int(str(f.get(key,""))) for key in limits.DEFAULTS}
        except ValueError: raise HTTPException(400,"Give a whole number for each limit.")
        try: limits.set_values(ledger,request.state.project,who,str(f.get("key","")),values)
        except LedgerInvalid as exc: raise HTTPException(400,str(exc))
        return redirect_saved("/operations#settings-limits","limits")

    @app.post("/operations/escalation")
    async def escalation_route(request:Request):
        """PRD 101: department exceptions go through Planning unless an owner has them come to them directly."""
        project=request.state.project
        who,f=await write_form(request,"operate")
        escalation.record(ledger,project,who,str(f.get("key","")),direct=f.get("route")=="direct")
        return redirect_saved("/operations#settings-escalation","escalation")

    @app.post("/operations/autopilot")
    async def autopilot_settings(request:Request):
        """The owner turns autopilot on or off, sets how many agent sessions may work at once, sets the work
        branch of the project's repository, and writes the plan that the Factory floor shows."""
        project=request.state.project
        who,f=await write_form(request,"operate")
        try: count=int(str(f.get("max_sessions","")))
        except ValueError: raise HTTPException(400,"Enter a whole number of sessions.")
        on=f.get("enabled")=="on"
        if on and not autopilot.target(project)[0]:
            raise HTTPException(400,"This project has no repository, so the agents have no place to build. "
                                    "Give the project a repository first.")
        plan=str(f["plan"]).strip() if "plan" in f else None  # a form with no plan field keeps the plan
        try: autopilot.save_settings(project,who,str(f.get("key","")),on,count,str(f.get("branch","")).strip() or None,plan)
        except ValueError as exc: raise HTTPException(400,str(exc))
        return redirect_saved("/operations#autopilot","autopilot")

    @app.post("/operations/models/key")
    async def model_key(request:Request):
        """The owner saves the key of Artificial Analysis for this installation, or removes it with an empty field.
        The field is `api_key`, because `key` is the command key of each form."""
        who,f=await write_form(request,"operate")
        try: autopilot.save_model_key(request.state.project,who,str(f.get("key","")),str(f.get("api_key","")).strip())
        except ValueError as exc: raise HTTPException(400,str(exc))
        return redirect_saved("/operations#settings-models","model-key")

    @app.post("/operations/keys/sonar")
    async def sonar_key_replace(request:Request):
        """The owner enters a new key of SonarQube Cloud. The board checks it and sends it to GitHub through the agent
        container (sonar_key.py); it keeps no copy. The field is `new_key`, because `key` is the command key."""
        project=request.state.project
        who,f=await write_form(request,"operate")
        repository,new_key,expires=autopilot.target(project)[0],str(f.get("new_key","")).strip(),str(f.get("expires","")).strip()
        try: await run_in_threadpool(sonar_key.check,repository,new_key,expires)
        except ValueError as exc: raise HTTPException(400,str(exc))
        try:
            host=app.state.factory_host or agent_host(ledger,root)
            await run_in_threadpool(sonar_key.send,ledger,project,who,str(f.get("key","")),repository,host,new_key,expires)
        except (OSError,HostError) as exc:
            raise HTTPException(502,f"The board could not send the key to GitHub: {exc}")
        return redirect_saved("/operations#keys","sonar-key")

    @app.post("/operations/models/scores")
    async def model_scores(request:Request):
        """The owner sets the two lines of each kind of work: its lowest score, in percent of the best score, and its
        highest cost."""
        who,f=await write_form(request,"operate")
        try:
            lowest={kind:int(str(f.get(kind,""))) for kind in model_choice.KINDS}
            highest_cost={kind:int(str(f.get(f"{kind}_cost",""))) for kind in model_choice.KINDS}
            autopilot.save_model_scores(request.state.project,who,str(f.get("key","")),lowest,highest_cost)
        except ValueError: raise HTTPException(400,"Give each lowest score as a whole number from 1 to 100, and each highest cost as a whole number from 1 to 1000000.")
        return redirect_saved("/operations#settings-models","model-scores")

    @app.post("/work/{work_id}/session")
    async def agent_session(request:Request,work_id:int):
        """A reply, stop or accept for the item's agent session; the autopilot delivers it within a minute."""
        project=request.state.project
        who,f=await write_form(request,"operate")
        try: autopilot.ask(project,work_id,who,str(f.get("key","")),str(f.get("kind","")),str(f.get("body","")))
        except ValueError as exc: raise HTTPException(409,str(exc))
        # An answer from My actions keeps the list open, so the reader can answer the next request there.
        if f.get("from")=="work": return RedirectResponse(f"/?view=actions&saved={work_id}",303)
        return RedirectResponse(f"/work/{work_id}?saved={work_id}#agent",303)

    @app.get("/factory/talk")
    def factory_talk(request:Request):
        """Talk to the factory: the owner's conversation with the factory lead (docs/autopilot-factory.md, section 2)."""
        actor(request,"operate")
        return react_page(request)

    @app.get("/api/factory/talk",response_model=page_api.FactoryTalk)
    def api_factory_talk(request:Request):
        who=actor(request,"operate")
        project=request.state.project
        messages=[{**m,"html":chat_format.formatted(m["body"]) if m["role"]=="lead" else None}
                  for m in factory_chat.messages(project)]
        return {"messages":messages,"csrf":request.state.session["csrf"],"can_send":editable(who,project,"operate")}

    @app.post("/api/factory/talk")
    async def factory_message(request:Request):
        """The owner's message; the page then streams the lead's answer from /factory/talk/{id}/answer."""
        who,f=await write_form(request,"operate")
        try: return {"id":factory_chat.say(request.state.project,who,str(f.get("key","")),str(f.get("body","")))}
        except ValueError as exc: raise HTTPException(409,str(exc))

    @app.post("/api/factory/talk/clear")
    async def factory_clear(request:Request):
        """Starts a new conversation: the page and the lead do not get the earlier messages again."""
        who,f=await write_form(request,"operate")
        factory_chat.clear(request.state.project,who,str(f.get("key","")))
        return {}

    @app.get("/factory/talk/{message_id}/answer")
    def factory_answer(request:Request,message_id:int):
        """The lead's answer as server-sent events: thinking and text pieces as they stream, then done or error."""
        actor(request,"operate")
        def events():
            try:
                host=app.state.factory_host or agent_host(ledger,root)
                yield from factory_chat.answer_to_the_end(request.state.project,message_id,host)
            except OSError as exc:
                yield "error",f"The board cannot reach the machine that runs the agents: {type(exc).__name__}"
        def stream():
            for event,text in events():
                yield f"event: {event}\ndata: {json.dumps(text)}\n\n"
        return StreamingResponse(stream(),media_type="text/event-stream",headers={"Cache-Control":"no-cache"})

    @app.post("/operations/notices")
    async def notice_escalation_settings(request:Request):
        """F-52: the project maintainer sets the backup ping and the acknowledgement deadline."""
        project=request.state.project
        who,f=await write_form(request,"tune")
        if f.get("backup") not in ("on","off"): raise HTTPException(400,"Choose whether a backup owner is pinged.")
        text=str(f.get("ack_minutes","")).strip()
        try: ack_minutes=int(text) if text else None
        except ValueError: raise HTTPException(400,"Enter a whole number, or leave the field blank.")
        try: notice_escalation.record(ledger,project,who,str(f.get("key","")),backup=f["backup"]=="on",
                                      ack_minutes=ack_minutes)
        except LedgerInvalid as exc: raise HTTPException(400,str(exc))
        return redirect_saved("/operations#settings-notices","notices")

    @app.post("/operations/department")
    async def department_capacity(request:Request):
        """The owner sets the size of a department with the plus and minus buttons of the Departments page. The
        factory does not pause for it: each start of an agent run reads the size, so the new size applies to the
        next start and changes no run that works now."""
        project=request.state.project
        who,f=await write_form(request,"tune")
        role=str(f.get("role",""))
        if role not in DEPARTMENTS.values(): raise HTTPException(400,"Choose a department of the factory.")
        try: size=int(str(f.get("slots","")))
        except ValueError: raise HTTPException(400,"Enter a whole number.")
        if not 0<=size<=MAX_SLOTS: raise HTTPException(400,f"Choose a size from 0 to {MAX_SLOTS}.")
        autopilot.set_size(project,who,str(f.get("key","")),role,size)
        # The page sends this form with fetch and shows the new size in place, so the answer is not a redirect.
        return {"role":role,"size":size}

    @app.post("/operations/drain")
    async def drain(request:Request):
        """The owner drains any agent. A maintainer drains only in a department the owner delegated to them."""
        project=request.state.project
        who=actor(request,"tune")
        owner=access.allows(who,project,"operate")
        permission="operate" if owner else "tune"
        if await unconfirmed(request,permission):
            return confirm_step("The agent takes no new work. Work it holds finishes first. This page cannot enroll it "
                                "again.","Take the agent out of service")
        who,f=await write_form(request,permission)
        agent=str(f.get("agent",""))
        if not owner:
            def delegated(db):
                row=db.execute("SELECT role FROM wf_agents WHERE project=? AND agent=?",(project,agent)).fetchone()
                # Read under the access lock the command guard holds, so a withdrawn delegation cannot slip past.
                if not row or not access.delegated(who,project,row["role"]):
                    raise LedgerConflict("No department delegation covers this agent")
            require_in_command(delegated)
        workflow.drain_agent(project,who,str(f.get("key","")),agent)
        return redirect_saved("/operations#settings-departments","drain")
    return app
