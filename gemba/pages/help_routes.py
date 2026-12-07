"""The routes of the Help page: /help, its topics and its search."""
from fastapi import APIRouter, HTTPException, Request

from gemba.pages import page_api
from gemba.pages.help_search import CONTENTS as HELP_CONTENTS, best_sections

router=APIRouter()


@router.get("/help")
def help_page(request:Request):
    board=request.app.state.board
    return board.react_page(request)

@router.get("/api/help",response_model=page_api.Help)
def api_help(request:Request):
    board=request.app.state.board
    board.actor(request,"read")
    return {"groups":HELP_CONTENTS}

@router.get("/api/help/search",response_model=page_api.HelpAnswers)
def api_help_search(request:Request,q:str=""):
    """The form sections of Help that match a question, for the search field of the Help page and for the help
    bubble of each server page (U-93)."""
    board=request.app.state.board
    board.actor(request,"read")
    if len(q)>160: raise HTTPException(400)
    return {"answers":best_sections(q,limit=8)}
