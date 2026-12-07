"""The parts of the board that the route files share. create_app (web.py) makes one Board and keeps it in
`app.state.board`; a route reads it from `request.app.state.board`."""
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from gemba.accounts.access import Access
from gemba.agents.autopilot import Autopilot
from gemba.work.ledger import Ledger
from gemba.work.workflow_v2 import Workflow


@dataclass(frozen=True)
class Board:
    root: Path  # the data folder
    origin: str  # the address that people open, for example https://board.example.test
    primary: str  # the first project of the board; one list of nodes, phones and limits of use holds for all projects
    access: Access
    ledger: Ledger
    workflow: Workflow
    autopilot: Autopilot
    # The checks that each route starts with. create_app defines them, because they read the session of the request.
    actor: Callable  # actor(request, permission): the name of the reader, or a 403 answer
    editable: Callable  # editable(name, project, permission): True when the person may make the change
    write_form: Callable  # await write_form(request, permission): the reader and the form of a recorded change
    require_in_command: Callable  # require_in_command(check): run check(db) in the transaction of the command
    password_confirms: Callable  # await password_confirms(request, who, password): True for the reader's own password
    react_page: Callable  # react_page(request): the document of a page that React draws
    page: Callable  # page(request, title, screen, **values): a page that the server makes from a template
    visible_projects: Callable  # visible_projects(name): the projects that the account can open
    # The cookies of the session and of the remembered browser. A board on plain HTTP (this computer only) cannot
    # use a Secure cookie.
    session_cookie: str
    device_cookie: str
    secure: bool
