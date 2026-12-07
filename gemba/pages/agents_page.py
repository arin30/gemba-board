"""The data of the Agents page: each agent session, each background agent and each scheduled job of the board."""
from gemba import jobs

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


def factory_lead(db, project, shown):
    """The agent that answers on the page "Talk to the factory". It runs only while it answers a message."""
    last = db.execute("SELECT MAX(created_at) FROM factory_messages WHERE project=? AND role='lead'", (project,)).fetchone()[0]
    return {"name": "Factory lead", "state": "Answers when you write", "last_activity": shown(last) if last else None,
            "detail": "Answers your messages on the page Talk to the factory."}


def scheduled_jobs(db, shown):
    """Each scheduled job with its interval and how its last run ended. `gemba serve` runs the jobs (jobs.py)."""
    last = {run["job"]: run for run in jobs.last_runs(db)}
    return [{"name": name, "every": f"{seconds // 60} min",
             "last_run": shown(last[name]["started_at"]) if name in last else None,
             "result": last[name]["result"] if name in last else None}
            for name, seconds, _ in jobs.JOBS]
