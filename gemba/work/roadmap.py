"""The roadmap (U-95): each request as a bar from its start day to its target day, grouped by state.

A steward sets the days on the page itself (ui/src/Roadmap.tsx): a drag of a bar or its ends, and the date
form behind every bar, save them through POST /api/work/{id}/schedule. Each request has days from its creation: the person who asks gives them, or the autopilot plans them. Declined and duplicate requests are left out; completed ones are shown
only when the reader asks for them.

A bar shows the plan and the work together. The bar itself is the days that are planned now.
Behind it, a dashed outline shows the first planned days when the plan moved. On it, a dark strip runs from the day
that the first agent session started to the day that the request was completed, or to today.

The autopilot gives each open request its days (forecast below), from the number of agents that work at once. Days
that a person or an agent set stay as they are. The page shows the last target day as the estimated end.

The autopilot takes work in the roadmap's order (plan_order), so the chart is also the factory's queue: each
row says what an agent is doing on it now, or its place in the autopilot's queue.
"""
from datetime import date, timedelta

from gemba.pages.work_item import STATE_WORDS

# Pixels per day, and the days shown before and after today, at each zoom.
ZOOMS = {
    "month": dict(day=32, before=14, after=63),
    "quarter": dict(day=10, before=28, after=119),
    "year": dict(day=3, before=91, after=364),
}
# The axis grows to show every bar, but no further than a year either side of today; a bar past that stops at the edge.
REACH = timedelta(days=366)
# Groups in page order, and the bar colours that mean something.
ORDER = ("needs_triage", "ready", "active", "blocked", "discovery", "parked", "deferred", "backlog", "todo", "done")
TONES = {"needs_triage": "waiting", "blocked": "blocked", "done": "ok", "ready": "accent", "active": "accent"}
NOW = {"plan": "Agent planning now", "build": "Agent building now", "review": "Agent reviewing now"}


def plan_order(dates):
    """Dated requests by start day, then the undated ones, each by ID. The roadmap lists a group in this order,
    and the autopilot takes its work in it. `dates` is Ledger.work_dates."""
    def key(work):
        start = dates.get(work["id"], {}).get("start")
        return (start is None, start or "", work["id"])
    return key


def forecast(queue, sessions, today):
    """The days on which each request of `queue` can start and end when `sessions` agents work at once:
    {work ID: (start, target)}.

    `queue` is the open requests in the order that the autopilot takes them, each as dict(id, days, waits). `days` is
    the working time of the request. `waits` is the IDs of the unfinished requests that must end first. Each request
    gets days. A request that waits for a request outside the queue, for example a parked one, goes after all the
    work that can be planned.
    """
    free = [0.0] * sessions  # the time, in days from today, at which each agent is free
    ends, plan, left = {}, {}, list(queue)
    while True:
        # Each request that can start now, with the earliest time at which an agent and its needed requests allow it.
        can = [(max(min(free), max((ends[b] for b in r["waits"]), default=0.0)), n)
               for n, r in enumerate(left) if all(b in ends for b in r["waits"])]
        if not left:
            return plan
        # When no request can start, the first one that is left starts after all the planned work.
        begin, n = min(can) if can else (max(free), 0)  # the earliest start; among equal starts, the first in the queue
        r = left.pop(n)
        free[free.index(min(free))] = ends[r["id"]] = begin + r["days"]
        plan[r["id"]] = (today + timedelta(days=int(begin)), today + timedelta(days=int(begin + r["days"])))


def roadmap(work, dates, today, zoom="month", q="", done=False, sessions=(), queue=(), board="product",
            first_plans=None, started=None, finished=None):
    """The chart that GET /api/roadmap sends (page_api.Roadmap). `dates` is Ledger.work_dates; `today` is the
    reader's day; `sessions` and `queue` are the autopilot's open sessions and its queue; `board` names the
    chart, "product" or "gemba", that the caller filtered `work` for. `first_plans` is Ledger.first_plans. `started`
    and `finished` give the reader's day on which the work of a request started and ended: {work ID: date}."""
    first_plans, started, finished = first_plans or {}, started or {}, finished or {}
    agents = {w["id"]: f"Agent queue #{n} · {purpose}" for n, (purpose, w) in enumerate(queue, 1)}
    for s in sessions:
        if s["state"] == "working":
            agents[s["work_id"]] = NOW[s["purpose"]]
        elif s.get("reply_waits"):
            agents[s["work_id"]] = "Your reply waits for a free agent slot"
        elif s["state"] == "needs_you":
            agents[s["work_id"]] = "Agent waiting for you"
    day = ZOOMS[zoom]["day"]
    rows = []
    for w in work:
        # An improvement trial is a to-do unit; the Gemba chart shows it, the product chart shows requests only.
        if (w["kind"] != "request" and board == "product") or w["state"] in ("declined", "duplicate") or (w["state"] == "done" and not done):
            continue
        if q.casefold() not in w["title"].casefold():
            continue
        planned = dates.get(w["id"], {})
        start, target = planned.get("start"), planned.get("target")
        first_plan = first_plans.get(w["id"], {})
        rows.append(dict(id=w["id"], title=w["title"], state=w["state"], version=planned.get("version", 0),
                         agent=agents.get(w["id"]),
                         planned_start=first_plan.get("start"), planned_target=first_plan.get("target"),
                         actual_start=started.get(w["id"]), actual_end=finished.get(w["id"]),
                         start=date.fromisoformat(start) if start else None,
                         target=date.fromisoformat(target) if target else None))

    first = today - timedelta(days=ZOOMS[zoom]["before"])
    last = today + timedelta(days=ZOOMS[zoom]["after"])
    for row in rows:
        if row["start"]:
            first, last = min(first, row["start"]), max(last, row["target"])
    first, last = max(first, today - REACH), min(last, today + REACH)
    first -= timedelta(days=first.weekday())  # the axis starts on a Monday

    def x(when):
        """The left edge of a day's column; a day outside the axis stops at its edge."""
        return (min(max(when, first), last) - first).days * day

    for row in rows:
        if row["start"]:
            row["x"] = x(row["start"])
            row["width"] = x(row["target"]) + day - row["x"]
            row["dates"] = f"{row['start']:%-d %b %Y} to {row['target']:%-d %b %Y}"

    groups = []
    for state in sorted({row["state"] for row in rows}, key=lambda s: (ORDER.index(s) if s in ORDER else len(ORDER), s)):
        members = [row for row in rows if row["state"] == state]
        members.sort(key=plan_order(dates))
        groups.append(dict(state=state, name="New requests" if state == "needs_triage" else STATE_WORDS[state], tone=TONES.get(state, "neutral"), rows=members))

    open_targets = [row["target"] for row in rows if row["target"] and row["state"] in ("needs_triage", "ready", "active")]
    today_x = x(today) + day / 2  # the middle of today's column
    # The scale's top row names months (years at Year zoom); its bottom row numbers the days, weeks or months.
    months = []
    month = first.replace(day=1)
    while month <= last:
        following = (month + timedelta(days=32)).replace(day=1)
        months.append(dict(start=month, x=x(month), width=x(following - timedelta(days=1)) + day - x(month)))
        month = following
    if zoom == "year":
        spans = [dict(x=m["x"], label=f"{m['start']:%Y}") for m in months if m["start"].month == 1 or m is months[0]]
        ticks = [dict(x=m["x"] + m["width"] / 2, label=f"{m['start']:%b}") for m in months if m["width"] >= 36]
        shades = [dict(x=m["x"], width=m["width"]) for m in months[1::2]]  # every other month
    else:
        # A month cut short at the axis's left edge has no room for its name.
        spans = [dict(x=m["x"], label=f"{m['start']:%B %Y}") for m in months if m["width"] >= 96]
        every = 1 if zoom == "month" else 7
        days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
        ticks = [dict(x=x(d) + every * day / 2, label=str(d.day)) for d in days if every == 1 or d.weekday() == 0]
        shades = [dict(x=x(d), width=2 * day) for d in days if d.weekday() == 5]  # weekends
    # Today's marker, 48 px wide, takes the place of the ticks it would cover: half its width, a 4 px gap and
    # half the label, at about 8 px a character.
    ticks = [t for t in ticks if abs(t["x"] - today_x) >= 24 + 4 + 4 * len(t["label"])]
    return dict(board=board, zoom=zoom, q=q, done=done, day=day, first=first, last=last, width=x(last) + day, groups=groups,
                spans=spans, ticks=ticks, shades=shades, lines=[m["x"] for m in months[1:]],
                today_x=today_x, today_label=f"{today:%-d %b}",
                estimated_end=max(open_targets, default=None))
