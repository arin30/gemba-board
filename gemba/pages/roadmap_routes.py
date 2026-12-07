"""The routes of the Improvements page (/improvements) and of the Roadmap page (/roadmap).

A route gets the shared parts of the board (board.py) from `request.app.state.board`.
"""
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from gemba.agents.autopilot import is_proposal
from gemba.measures import factory_measures
from gemba.pages import page_api, settings_overview
from gemba.pages.work_view import agent_sessions
from gemba.work import improvement
from gemba.work.roadmap import ZOOMS as ROADMAP_ZOOMS, roadmap

router=APIRouter()


@router.get("/improvements")
def improvements_page(request:Request):
    board=request.app.state.board
    return board.react_page(request)

@router.get("/api/improvements",response_model=page_api.Improvements)
def api_improvements(request:Request):
    """The process improvements that the agents proposed (improvement.py) with the result of each one
    (factory_measures.verdict), and the proposals that wait for the reader's approval in My actions."""
    board=request.app.state.board
    project=request.state.project
    who=board.actor(request,"read")
    work=board.ledger.list_work(project)
    asked={a["work_id"] for a in board.ledger.list_actions(project) if a["state"]=="open" and a["owner"]==who}
    verdicts=factory_measures.verdicts(work,board.autopilot.factory_rows(project),datetime.now(timezone.utc))
    return {"rows":[row|verdicts[row["id"]] for row in improvement.rows(work)],
            "waiting":[{"id":w["id"],"title":w["title"].removeprefix("Improvement: ")}
                       for w in work if is_proposal(w) and w["title"].startswith("Improvement: ")
                       and w["id"] in asked],
            "sessions":agent_sessions(board,project)}

@router.get("/roadmap")
def roadmap_page(request:Request):
    board=request.app.state.board
    return board.react_page(request)

@router.get("/api/roadmap",response_model=page_api.Roadmap)
def api_roadmap(request:Request):
    board=request.app.state.board
    who=board.actor(request,"read")
    project=request.state.project
    query=request.query_params
    zoom=query.get("zoom","month")
    if zoom not in ROADMAP_ZOOMS: raise HTTPException(404)
    today=datetime.now(settings_overview.READER_ZONE.get()).date()
    # Two charts: the product's requests, and the Gemba process improvements. The process chart shows what the
    # agents report about the flow of work: the proposals ("Improvement: ") and the flow signals ("Signal: "),
    # as autopilot._fill_forms titles them.
    chart_name=query.get("board","product")
    if chart_name not in ("product","gemba"): raise HTTPException(404)
    gemba=lambda w: w["title"].startswith(("Improvement: ","Signal: "))
    work=[w for w in board.ledger.list_work(project) if gemba(w)==(chart_name=="gemba")]
    # The reader's day of each time stamp. shortcut: a completed request ends on the day of its last change; give
    # the end its own record when completed requests change later.
    day=lambda stamp: datetime.fromisoformat(stamp).astimezone(settings_overview.READER_ZONE.get()).date()
    started={work_id:day(stamp) for work_id,stamp in board.autopilot.first_starts(project).items()}
    finished={w["id"]:day(w["updated_at"]) for w in work if w["state"]=="done"}
    chart=roadmap(work,board.ledger.work_dates(project),today,zoom,query.get("q","")[:160],
                  query.get("done")=="1",board.autopilot.sessions(project),board.autopilot.queue(project),chart_name,
                  board.ledger.first_plans(project),started,finished)
    return {**chart,"can_plan":board.editable(who,project,"triage"),"csrf":request.state.session["csrf"]}
