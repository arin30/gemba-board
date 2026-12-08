"""The data of the Agents page: each agent session, each background agent and each scheduled job of the board."""
from gemba import jobs
from gemba.agents import settings

SESSIONS_SHOWN = 100


def sessions(db, project, shown):
    """The newest sessions of the project, open and closed. `shown` makes a recorded time into the reader's time."""
    rows = db.execute("SELECT work_id,name,purpose,tool,model,effort,state,reason,started_at,updated_at FROM agent_sessions "
                      "WHERE project=? ORDER BY id DESC LIMIT ?", (project, SESSIONS_SHOWN))
    return [{"work_id": r["work_id"], "name": r["name"], "stage": r["purpose"], "tool": r["tool"],
             "model": " ".join(filter(None, (r["model"], r["effort"]))) or "The usual model of the tool",
             "state": r["state"].replace("_", " ").capitalize() + (f" · {r['reason']}" if r["reason"] else ""),
             "open": r["state"] not in ("stopped", "closed"), "started": shown(r["started_at"]), "changed": shown(r["updated_at"])}
            for r in rows]


def factory_lead(db, project, shown, has_opencode):
    """The agent that answers on the page "Talk to the factory". It runs only while it answers a message, and it
    runs in OpenCode."""
    last = db.execute("SELECT MAX(created_at) FROM factory_messages WHERE project=? AND role='lead'", (project,)).fetchone()[0]
    row = {"name": "Factory lead", "last_activity": shown(last) if last else None}
    if not has_opencode:
        return row | {"state": "Needs OpenCode", "link": None, "link_text": None,
                      "detail": "Install OpenCode on the computer that runs the agents and sign in. The lead uses its low-cost models."}
    return row | {"state": "Answers when you write", "detail": "It starts when you send a message.",
                  "link": "/factory/talk", "link_text": "Talk to the factory"}


def factory_qa(db, project, state, active, doing):
    """The Factory QA Agent: one session that is always on while its setting is 1 (settings.py, qa_agent)."""
    row = {"name": "Factory QA Agent", "last_activity": active}
    if settings.get(db, project, "qa_agent"):
        return row | {"state": state, "detail": doing, "link": "/alerts", "link_text": "See its work on Alerts"}
    return row | {"state": "Off", "detail": "It looks for work that does not move and repairs the cause. It uses Claude Code.",
                  "link": "/operations#settings-limits", "link_text": "Turn it on in Settings, Limits"}


def scheduled_jobs(db, shown):
    """Each scheduled job with its interval and how its last run ended. `gemba serve` runs the jobs (jobs.py)."""
    last = {run["job"]: run for run in jobs.last_runs(db)}
    return [{"name": name, "every": f"{seconds // 60} min",
             "last_run": shown(last[name]["started_at"]) if name in last else None,
             "result": last[name]["result"] if name in last else None}
            for name, seconds, _ in jobs.JOBS]
