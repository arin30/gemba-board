"""The routes of the accounts: the first-run set-up, sign-in and sign-out, passkeys, the choice of the project
and the personal settings.

A route gets the shared parts of the board (board.py) from `request.app.state.board`.
"""
from functools import partial
import hashlib
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from gemba.accounts import first_run, passkey
from gemba.accounts.access import DENSITIES, DEVICE_SECONDS, THEMES, time_zones, valid_csrf
from gemba.pages import page_api, settings_overview, work_item
from gemba.pages.saved import SAVES, redirect_saved, undo_form
from gemba.work.ledger import LedgerInvalid

PASSKEY_SCRIPT=(Path(__file__).with_name("templates")/"passkey.js").read_text()
router=APIRouter()


@router.get("/login")
def login_page(request:Request):
    board=request.app.state.board
    if first_run.needed(board.access): return RedirectResponse("/setup",303)
    return board.page(request,"Sign in","login")

# ---- The first run: a board with no account shows the set-up page in place of the sign-in page (first_run.py). ----

@router.get("/setup")
def setup_page(request:Request):
    board=request.app.state.board
    if not first_run.needed(board.access): return RedirectResponse("/login",303)
    return board.page(request,"Set up the board","setup",project_name=board.primary,fields={})

@router.post("/setup")
async def setup(request:Request):
    board=request.app.state.board
    if not first_run.needed(board.access): raise HTTPException(403,"This board is set up. Sign in.")
    fields={name:str(value) for name,value in (await request.form()).items()}
    try:
        name=await run_in_threadpool(partial(first_run.create_owner,root=board.root,access=board.access,
                                             workflow=board.workflow,autopilot=board.autopilot,
                                             project=board.primary,form=fields))
    except (ValueError,LedgerInvalid) as problem:
        response=board.page(request,"Set up the board","setup",project_name=board.primary,error=str(problem),
                      fields={k:v for k,v in fields.items() if k in ("name","repository","branch")})
        response.status_code=400
        return response
    token=await run_in_threadpool(board.access.login,name,fields["password"],request.client.host if request.client else "local",None)
    return signed_in(request,token)

@router.post("/login")
async def login(request:Request):
    board=request.app.state.board
    f=await request.form()
    name,pw=str(f.get("name","")),str(f.get("password",""))
    if len(name)>128 or len(pw)>1024: raise HTTPException(401,"Sign-in failed")
    device=request.cookies.get(board.device_cookie)
    token=await run_in_threadpool(board.access.login,name,pw,request.client.host if request.client else "local",device)
    response=signed_in(request,token) if token else None
    if not response:
        response=board.page(request,"Sign in","login",error="Sign-in failed. Check the account and password, or retry later.")
        response.status_code=401
        return response
    # A remembered browser gets its own count of wrong passwords. Only a correct password gives that, not a passkey.
    name=board.access.session(token)["name"]  # the stored spelling of the name, not the typed one
    response.set_cookie(board.device_cookie,board.access.remember_device(name,device),httponly=True,secure=board.secure,
                        samesite="strict",path="/",max_age=DEVICE_SECONDS)
    return response

def signed_in(request,token):
    """The answer to a good sign-in: the browser gets its session and goes to the board.
    Returns None, and closes the session, when the account can open no project."""
    board=request.app.state.board
    if not board.visible_projects(board.access.session(token)["name"]):
        board.access.logout(token)
        return None
    response=RedirectResponse("/",303)
    response.set_cookie(board.session_cookie,token,httponly=True,secure=board.secure,samesite="strict",path="/",max_age=28800)
    return response

# ---- Passkeys: a sign-in without a password. passkey.js asks the browser, passkey.py checks the answer. ----

@router.get("/login/passkey.js")
def passkey_script():
    return Response(PASSKEY_SCRIPT,media_type="text/javascript")

@router.post("/login/challenge")
def passkey_challenge(request:Request):
    board=request.app.state.board
    return JSONResponse({"challenge":board.access.passkey_challenge()})

@router.post("/login/passkey")
async def passkey_login(request:Request):
    board=request.app.state.board
    form=await request.form()
    token=await run_in_threadpool(passkey_token,board,*(str(form.get(field,"")) for field in ("id","client_data","authenticator_data","signature")))
    response=signed_in(request,token) if token else None
    if not response:
        raise HTTPException(401,"Sign-in failed")
    return response

def passkey_token(board,credential,client_data,authenticator_data,signature):
    """The session token for a good passkey answer, or None. Each argument is text that the browser sent."""
    recorded=board.access.passkey(credential)
    if not recorded:
        return None
    try:
        challenge,count=passkey.checked_sign_in(recorded["public_key"],board.origin,passkey.decoded(client_data),
                                                passkey.decoded(authenticator_data),passkey.decoded(signature))
    except ValueError:
        return None
    return board.access.passkey_session(credential,challenge,count)

@router.post("/personal-settings/passkey")
async def add_passkey(request:Request):
    board=request.app.state.board
    who=board.actor(request,"own_action")
    form=await request.form()
    if not valid_csrf(str(form.get("csrf","")),request.state.session["csrf"]):
        raise HTTPException(403,"Form expired")
    # A passkey signs in for as long as it stays on the board, so a session alone must not be enough to add one.
    if not await board.password_confirms(request,who,str(form.get("password",""))):
        raise HTTPException(403,"Your password did not confirm the new passkey. Enter it again, or retry later.")
    try:
        # The browser's record of the request must name this board and the purpose "make a passkey".
        challenge=passkey.signed_challenge(passkey.decoded(str(form.get("client_data",""))),"webauthn.create",board.origin)
        public_key=passkey.decoded(str(form.get("public_key","")))
        if not await run_in_threadpool(passkey.usable_key,public_key):
            raise ValueError("The browser sent a key that the board cannot use.")
        # The board takes the key from the browser of a person who gave the password. It does not ask the maker
        # of the device to vouch for it.
        board.access.add_passkey(who,str(form.get("label","")),str(form.get("id","")),public_key,challenge)
    except ValueError as refused:
        raise HTTPException(400,str(refused))
    return redirect_saved("/personal-settings","passkeys")

@router.post("/personal-settings/passkey/remove")
async def remove_passkey(request:Request):
    board=request.app.state.board
    who=board.actor(request,"own_action")
    form=await request.form()
    if not valid_csrf(str(form.get("csrf","")),request.state.session["csrf"]):
        raise HTTPException(403,"Form expired")
    board.access.remove_passkey(who,str(form.get("id","")))
    return redirect_saved("/personal-settings","passkeys")

@router.post("/project")
async def switch_project(request:Request):
    board=request.app.state.board
    board.actor(request,"read")
    form=await request.form()
    target=str(form.get("project",""))
    if target not in request.state.projects:
        raise HTTPException(403,"Access denied")
    if not board.access.select_project(request.cookies[board.session_cookie],str(form.get("csrf","")),request.state.project,target):
        raise HTTPException(403,"Form expired")
    return RedirectResponse("/",303)

@router.get("/personal-settings")
def personal_settings(request:Request):
    board=request.app.state.board
    board.actor(request,"own_action")
    return board.react_page(request)

@router.get("/api/personal-settings",response_model=page_api.PersonalSettings)
def api_personal_settings(request:Request):
    board=request.app.state.board
    who=board.actor(request,"own_action")
    chosen=board.access.personal_settings(who)
    saved=request.query_params.get("saved")
    # A save's receipt offers to put back the choices it replaced (F-27).
    current={key:chosen[key] for key in ("theme","density","timezone")}
    before=undo_form("/personal-settings","preferences",chosen["previous"],current) if saved=="preferences" and chosen["previous"] not in (None,current) else None
    return {"csrf":request.state.session["csrf"],"saved":SAVES[saved] if saved in ("preferences","passkeys") else None,
            "passkeys":[{"label":key["label"],"added":settings_overview.utc(key["added_s"]),
                         "remove":work_item.form("Remove passkey","/personal-settings/passkey/remove",[work_item.hidden("id",key["id"])])}
                        for key in board.access.passkeys(who)],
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

@router.post("/personal-settings")
async def save_personal_settings(request:Request):
    board=request.app.state.board
    # A person's own display choice is not project work, so like a project switch it records no ledger command.
    who=board.actor(request,"own_action")
    form=await request.form()
    if not valid_csrf(str(form.get("csrf","")),request.state.session["csrf"]):
        raise HTTPException(403,"Form expired")
    theme,density,zone=str(form.get("theme","")),str(form.get("density","")),str(form.get("timezone",""))
    try:
        board.access.set_personal_settings(who,theme,density,zone)
    except ValueError as refused:
        raise HTTPException(400,str(refused))
    return redirect_saved("/personal-settings","preferences")

@router.post("/logout")
async def logout(request:Request):
    board=request.app.state.board
    form=await request.form()
    if not valid_csrf(str(form.get("csrf","")),request.state.session["csrf"]):
        raise HTTPException(403,"Form expired")
    board.access.logout(request.cookies[board.session_cookie])
    response=RedirectResponse("/login",303)
    response.delete_cookie(board.session_cookie,path="/",secure=board.secure,httponly=True,samesite="strict")
    return response
