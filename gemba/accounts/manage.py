"""Local administrator commands. Supply a password privately or import its existing verifier."""
import argparse
import getpass
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from gemba.accounts.access import Access, ROLE_ACTIONS, password_hash

# Services that submit work from the board host (PRD 82). People use the board form or History, and a contributor's
# issue, RFC or pull request enters through New requests by its upstream link.
SUBMIT_SOURCES=("orchestrator","qa","scheduled")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("action", choices=["owner-from-v1","account","grant","reset-password","revoke","source-project",
                                       "policy-preview","policy-shadow","policy-apply","delegate","undelegate",
                                       "submit"])
    p.add_argument("--data-root", type=Path, required=True)
    p.add_argument("--project")
    p.add_argument("--name", required=True)
    p.add_argument("--owner", help="the current owner who confirms a grant or revoke with their password")
    p.add_argument("--policy", type=Path)
    p.add_argument("--expect")
    p.add_argument("--role", choices=sorted(ROLE_ACTIONS), default="viewer")
    p.add_argument("--until", type=int)
    p.add_argument("--department", help="the department whose agents a delegated maintainer may enroll and drain")
    p.add_argument("--legacy-db", type=Path)
    p.add_argument("--repo",action="append",default=[])
    p.add_argument("--revision",type=int,default=1)
    p.add_argument("--reason",default="")
    # submit: a service sends a request to New requests under its own board account.
    p.add_argument("--source",choices=SUBMIT_SOURCES,help="who submits the request")
    p.add_argument("--key",help="the submitter's own ID for this request; the same key returns the same receipt")
    p.add_argument("--title")
    p.add_argument("--detail",default="")
    p.add_argument("--link",help="an https link to where the request came from, such as a QA report or a run")
    a=p.parse_args()
    if a.action.startswith("policy-"):
        return change_policy(p,a)
    if a.action == "reset-password" and a.project:
        p.error("A password reset applies to the named account across all projects. Omit --project")
    if a.action != "reset-password" and not a.project:
        p.error("--project is required for this action")
    if a.action in ("grant","revoke","delegate","undelegate") and not a.reason.strip():
        p.error("A grant change needs a --reason")
    if a.action in ("delegate","undelegate") and not a.department:
        p.error("--department names the delegated department")
    reason=a.reason or a.action  # Account creation and the V1 owner import explain themselves.
    os.umask(0o077)
    access=Access(a.data_root/"access.sqlite")
    if a.action=="source-project":
        from gemba.work.ledger import Ledger
        from gemba.work.workflow_v2 import Workflow
        if not a.repo or not access.allows(a.name,a.project,"operate"):
            p.error("An existing project owner and at least one repository are required")
        ledger=Ledger(a.data_root/"work.sqlite")
        result=Workflow(ledger).register_project(a.project,a.name,"source-enroll:"+str(a.revision),
                            revision=a.revision,steward=a.name,repos=a.repo,hosts=[])
        print("Recorded repository scope",result["repos"],"with zero host grants")
        return
    if a.action=="submit":
        return submit(p,a,access)
    # A new account on a board that already has accounts is a grant too. Only the first account needs no owner.
    new_account=a.action in ("account","owner-from-v1")
    if a.action in ("grant","revoke","delegate","undelegate") or new_account and access.projects():
        if not a.owner: p.error("A grant change needs --owner, a current owner who confirms it")
        confirm_owner(p,access,a.owner)
    if a.action in ("delegate","undelegate"):
        try:
            if a.action=="delegate": access.delegate(a.name,a.project,a.department,a.until,reason)
            else: access.undelegate(a.name,a.project,a.department,reason)
        except ValueError as error:
            p.error(str(error))
        return
    if a.action in ("revoke","grant"):
        try:
            if a.action=="revoke": access.revoke(a.name,a.project,reason)
            else: access.enroll(a.name,None,a.project,a.role,a.until,reason)
        except ValueError as error:
            p.error(str(error))
        return
    if a.action=="owner-from-v1":
        if not a.legacy_db: p.error("An existing private database is required")
        with closing(sqlite3.connect(a.legacy_db.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            row=db.execute("SELECT value FROM settings WHERE key=?",("password_hash",)).fetchone()
        if not row or not row[0]: p.error("No existing owner verifier; use the private account command")
        access.enroll(a.name,row[0],a.project,"owner",reason=reason)
    else:
        password=getpass.getpass("New password: ")
        if len(password)<12: p.error("Use at least 12 characters")
        if a.action=="reset-password":
            access.reset_password(a.name,password_hash(password))
        else:
            access.enroll(a.name,password_hash(password),a.project,a.role,a.until,reason)

def submit(p,a,access):
    """Record a request in New requests for the orchestrator, QA or a scheduled check, and print its receipt."""
    from gemba.work.ledger import Ledger, LedgerConflict, LedgerInvalid, receipt
    if not (a.source and a.key and a.title):
        p.error("submit needs --source, --key and --title")
    if not access.allows(a.name,a.project,"write"):
        p.error("The submitting account needs write access to this project")
    if a.link is not None and not a.link.startswith("https://"):
        p.error("--link must be an https link")
    try:
        work=Ledger(a.data_root/"work.sqlite").capture(a.project,a.name,"submit:"+a.key,a.title,detail=a.detail,
                                                       source=a.source,origin=a.link)
    except (LedgerConflict,LedgerInvalid) as error:
        p.error(str(error))
    print(json.dumps(receipt(work)))

def confirm_owner(p,access,name):
    """Refuse unless `name` signs in with its password and is a current owner of every project."""
    token=access.login(name,getpass.getpass("Owner password: "),peer="admin-cli")
    if token: access.logout(token)
    if not token or not all(access.allows(name,project,"operate") for project in access.projects()):
        p.error("This change needs the password of a current owner of every project")

def change_policy(p,a):
    """Preview a role table read from a JSON file, then shadow or apply it. A current owner of every project confirms."""
    os.umask(0o077)
    access=Access(a.data_root/"access.sqlite")
    if not a.policy: p.error("--policy names the proposed role table: a JSON object of role to action list")
    try: roles=json.loads(a.policy.read_text())
    except (OSError,ValueError) as error: p.error(f"Cannot read the proposed policy: {error}")
    confirm_owner(p,access,a.name)
    try:
        if a.action=="policy-preview":
            print(json.dumps(access.preview_policy(roles),indent=2))
            return
        if not a.expect: p.error("--expect names the active version that the preview showed")
        state="shadow" if a.action=="policy-shadow" else "active"
        print(state.capitalize(),"policy",access.change_policy(roles,a.expect,a.name,a.reason,state))
    except ValueError as error:
        p.error(str(error))

if __name__=="__main__":
    main()
