"""The routes that each page uses: the shell of a React page (/api/shell), the board's script, the health answer
and the icon."""
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import Response

from gemba import jobs
from gemba.pages import page_api, settings_overview

# The board's one script. Every page works without it; it only adds conveniences.
BOARD_SCRIPT=(Path(__file__).with_name("templates")/"board.js").read_text()
router=APIRouter()


@router.get("/healthz")
def health():
    return {"service":"gemba-board","version":"2","status":"ready"}

@router.get("/board.js")
def board_script():
    return Response(BOARD_SCRIPT,media_type="text/javascript")

@router.get("/api/shell",response_model=page_api.Shell)
def api_shell(request:Request):
    board=request.app.state.board
    board.actor(request,"read")
    common=board.shell(request)
    status,counts=common["status"],common["counts"]
    # The response model keeps only its own fields. A reader without the "operate" grant has no agent count.
    return {**common,"role":common["role"].replace("_"," ").capitalize() if common["role"] else None,
            "theme":common["personal"]["theme"],"triage":counts["triage"],"actions":counts["actions"],
            "working":status["agents"],
            # A newer version of the board exists (jobs.update_check_step). Only an operator can update it.
            "update":common["can_operate"] and jobs.update_waits(board.root),
            "unprotected":status["waiting"],
            "unprotected_since":settings_overview.when(status["oldest"]) if status["waiting"] else None}

# Browsers ask for an icon on their own; answer "no content" so the console shows no 404.
@router.get("/favicon.ico")
def favicon():
    return Response(status_code=204)
