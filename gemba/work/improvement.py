"""The process improvements of the factory, as the Improvements page shows them.

An agent proposes an improvement with the proposal form (autopilot._propose). The proposal names one measure that the
change must make better, and the autopilot writes it into the detail of the item as the line "Measure: <key>". The
title of the item starts with "Improvement: ". The owner approves or declines the proposal in My actions. An approved
proposal is planned, built and merged like other work.

After the change is delivered, factory_measures.verdict measures its result: Better, Worse or No clear change. The
Improvements page shows the result and a chart of the measure before and after the change. When the result is Worse,
the autopilot opens an alert and captures one item that undoes the change.
"""
import re

# The measures that a proposal can name. Lower is better for each one.
MEASURES = {
    "lead_time": "Lead time",
    "rework": "Changes requested for each delivered item",
    "tokens": "Tokens for each delivered item",
    "requests": "Requests to the owner for each item",
}

_MEASURE_LINE = re.compile(r"^Measure: (\w+)\s*$", re.MULTILINE)


def measure_of(detail):
    """The measure that an improvement names in its detail, or None when it names no known measure."""
    found = _MEASURE_LINE.search(detail or "")
    return found.group(1) if found and found.group(1) in MEASURES else None


def is_improvement(work):
    return work["kind"] == "request" and work["title"].startswith("Improvement: ")


def rows(work):
    """Each improvement in `work` (the items of one project, the newest first), with its measure and its state."""
    return [dict(id=w["id"], title=w["title"].removeprefix("Improvement: "), state=w["state"],
                 measure=MEASURES.get(measure_of(w["detail"]), "No measure named"))
            for w in work if is_improvement(w)]
