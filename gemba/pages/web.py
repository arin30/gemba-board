"""The web application of the board. create_app makes the application, the records and the shared parts (board.py),
and adds the checks of each request (boundary.py) and the routes of each group of pages (the *_routes.py files)."""
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.staticfiles import StaticFiles

from gemba.accounts.access import Access
from gemba.agents.autopilot import Autopilot, Host
from gemba.agents.factory_chat import FactoryChat
from gemba.measures.quality import Quality
from gemba.pages import (account_routes, boundary, factory_routes, help_routes, measures_routes, project_routes, roadmap_routes,
                         settings_routes, shell_routes, work_routes)
from gemba.pages.board import BUNDLE, Board
from gemba.work.ledger import Ledger, identity
from gemba.work.workflow_v2 import Workflow

COOKIE="__Host-gemba_v2"
DEVICE_COOKIE="__Host-gemba_v2_device"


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
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    access=Access(root/"access.sqlite")
    ledger=Ledger(root/"work.sqlite")
    autopilot=Autopilot(ledger)
    workflow=Workflow(ledger,upstream_crypto=upstream_crypto,upstream_signer=upstream_signer)
    app=FastAPI(title="Gemba Board",docs_url=None,redoc_url=None,openapi_url=None)
    app.state.access=access
    app.state.ledger=ledger
    app.state.workflow=workflow
    app.state.factory_host=None  # tests set a fake; the board uses the node with the role "agents" or its own machine
    app.state.factory_chat=FactoryChat(ledger,autopilot)
    app.state.quality=Quality(ledger)
    app.state.operator_receipts=None
    app.state.node_host=Host  # makes the host of a node from its ssh call; tests set a fake
    app.state.board=Board(root=root,origin=origin,primary=identity(project),access=access,ledger=ledger,workflow=workflow,
                          autopilot=autopilot,feed_resolver=feed_resolver,session_cookie=session_cookie,
                          device_cookie=device_cookie,secure=secure)
    boundary.install(app)
    # The files of the built React pages. A page gets its one document from Board.react_page.
    app.mount("/ui/assets",StaticFiles(directory=BUNDLE/"assets",check_dir=False))
    for routes in (shell_routes,work_routes,measures_routes,roadmap_routes,help_routes,factory_routes,account_routes,project_routes,
                   settings_routes):
        app.include_router(routes.router)
    return app
