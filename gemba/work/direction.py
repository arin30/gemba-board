"""Where things stand: a plain-language summary at the top of the Factory floor.

The stages are the plan of the project. The owner writes the plan in Settings, so a change of direction needs no
change of the code (the stages were constants here and showed an old plan). Everything else comes
from the board on each page load: what the agents work on now, what they finished last, what comes next and how many
items wait for a later stage.
"""
from datetime import datetime, timezone
import re

from gemba.agents.autopilot import headline

DOING = {"plan": "planning", "build": "building", "review": "reviewing"}


def stages(plan, repository):
    """The stages of the plan, as the Factory floor shows them. `plan` is the text that the owner wrote in Settings:
    one stage in each line, as "Name: what it means". A line that starts with "*" is a stage in work now. The stages
    before the first such line are done, and the other stages come later. With no "*", the first stage is in work.
    A number such as #262 in a line gives a link to that issue of `repository` (owner/name on GitHub)."""
    lines = [line.strip() for line in plan.splitlines() if line.strip()]
    marked = [i for i, line in enumerate(lines) if line.startswith("*")] or [0]
    result = []
    for i, line in enumerate(lines):
        name, _, text = line.lstrip("* ").partition(":")
        issues = re.findall(r"#(\d+)", text) if repository else []
        result.append(dict(name=name.strip(), text=text.strip(),
                           issues=[f"https://github.com/{repository}/issues/{n}" for n in issues],
                           state="now" if i in marked else "done" if i < marked[0] else "later"))
    return result


def standing(work, sessions, reports, merges, queue):
    """What the floor's "Where things stand" panel shows. `sessions` are the autopilot's open sessions, `reports` its
    newest done reports, `merges` its newest merged pull requests and `queue` its queue of (purpose, item).
    "Finished last" mixes the reports and the merges by time: a merge is not a session report, and without it the
    panel showed no change for hours while pull requests merged."""
    titles = {w["id"]: w["title"] for w in work}
    return dict(
        now=[dict(id=s["work_id"], title=titles.get(s["work_id"], f"GF-{s['work_id']}"), doing=DOING[s["purpose"]])
             for s in sessions if s["state"] == "working"],
        finished=sorted(
            [dict(id=r["work_id"], title=titles.get(r["work_id"], f"GF-{r['work_id']}"), doing=DOING[r["purpose"]],
                  at=datetime.fromtimestamp(r["report_at"], timezone.utc), note=headline(r["report"]), url=None)
             for r in reports]
            + [dict(id=m["work_id"], title=titles.get(m["work_id"], f"GF-{m['work_id']}"), doing="merged",
                    at=datetime.fromisoformat(m["at"]), note="pull request #" + m["url"].rsplit("/", 1)[-1], url=m["url"])
               for m in merges],
            key=lambda f: f["at"], reverse=True)[:5],
        next=[dict(id=w["id"], title=w["title"], doing=DOING[purpose]) for purpose, w in queue[:3]],
        deferred=sum(1 for w in work if w["kind"] == "request" and w["state"] == "deferred"),
    )
