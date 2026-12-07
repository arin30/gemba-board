"""What the Operations settings section shows for each setting: current value, default, who may change it,
the last change and the change history.

Values come from the department tables and the usage limit. Who changed a setting, and when, comes from the
ledger's command events and the access grant log, so this module adds no record of its own.
"""
from contextlib import closing
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import time
from zoneinfo import ZoneInfo

from gemba.work import escalation as escalation_route
from gemba.notices import notice_escalation
from gemba.agents.usage_limit import USAGE_CEILING_DEFAULT, USAGE_WARNING_DEFAULT

# The PRD role that holds the access action a setting's form requires: tune for a maintainer, operate for the owner.
MAINTAINER = "Project maintainer"
OWNER = "Workspace owner"
# A history shows recorded events. A later release may rename or drop a field, so every history reads with .get().
NOT_RECORDED = "Not recorded"


# The reader's time zone from their personal settings, set by the board for each request (F-53). UTC by default.
READER_ZONE = ContextVar("reader_zone", default=timezone.utc)


def zone(name):
    """The tzinfo for a zone name the person chose; UTC needs no tz database."""
    return timezone.utc if name == "UTC" else ZoneInfo(name)


# How the board writes a time: year, month, day, then a 12-hour clock, as the owner asked.
SHOWN = "%Y %b %-d, %-I:%M %p %Z"


def utc(seconds):
    """Seconds since the epoch as the board shows a time: '2026 Nov 6, 8:15 PM UTC', or in the reader's own zone.
    The name is older than the personal time zone; every template uses it."""
    return datetime.fromtimestamp(seconds, READER_ZONE.get()).strftime(SHOWN)


def when(value):
    """An ISO time, '2026-11-06T20:15:03.123456+00:00', as the board shows it: '2026 Nov 6, 8:15 PM UTC', or in the
    reader's own zone. A time without a zone is UTC, as the board records it. Anything else passes unchanged."""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(READER_ZONE.get()).strftime(SHOWN)


def recorded(ledger, project, commands):
    """The project's recorded commands of these kinds, oldest first."""
    marks = ",".join("?" * len(commands))
    with closing(ledger._connect()) as db:
        rows = db.execute(f"SELECT id,actor,command,payload,created_at FROM events WHERE project=? AND command IN ({marks}) "
                          "ORDER BY id", (project, *commands)).fetchall()
    return [dict(r) | {"payload": json.loads(r["payload"])} for r in rows]


def last_change(events, *fields):
    """'actor, time' of the latest event that gave any of these fields a new value, such as a weight or only its
    expiry; '' when no event set them."""
    last, values = None, None
    for event in events:
        if not any(field in event["payload"] for field in fields):
            continue
        recorded_values = [event["payload"].get(field) for field in fields]
        if last is None or recorded_values != values:
            last, values = event, recorded_values
    return f"{last['actor']}, {when(last['created_at'])}" if last else ""


def departments(roles, events, roster):
    """Department WIP limits, from the recorded wf_capacity commands, their change history, and the agents enrolled
    in each department."""
    rows = []
    for r in roles:
        own = [e for e in events if e["payload"].get("role") == r["role"]]
        rows.append(dict(name=f"{r['role']} department", current=f"{r['slots']} at one time",
                         default="None: a department starts with the size it is registered with", editor=MAINTAINER,
                         expires="", changed=last_change(own, "slots")))
    history = [dict(when=when(e["created_at"]), actor=e["actor"], role=e["payload"].get("role", NOT_RECORDED),
                    slots=e["payload"].get("slots", NOT_RECORDED))
               for e in reversed(events)]
    agents = [dict(agent=a["agent"], role=a["role"], state=a["state"]) for a in roster]
    summary = ", ".join(f"{r['role']} {r['slots']}" for r in roles) or "No departments registered"
    return dict(rows=rows, history=history, agents=agents, summary=summary)


def escalation(events):
    """Where department exceptions go: through Planning by default, or directly to the owner who chose that (PRD 101)."""
    def route(event):
        return f"Directly to {event['payload']['direct_to']}" if event["payload"]["direct_to"] else "Through Planning"
    current = route(events[-1]) if events else "Through Planning"
    rows = [dict(name="Exception escalation", current=current, default="Through Planning", editor=OWNER, expires="",
                 changed=last_change(events, "direct_to"))]
    history = [dict(when=when(e["created_at"]), actor=e["actor"], route=route(e)) for e in reversed(events)]
    return dict(rows=rows, history=history, summary=current)


def notices(events):
    """F-52: when a backup owner is pinged."""
    current = events[-1]["payload"] if events else notice_escalation.DEFAULT
    default = notice_escalation.DEFAULT

    def backup(value):
        return "On: another project owner is pinged if the first ping fails" if value else "Off: nobody else is pinged"

    def minutes(value):
        return f"{value} minutes without an acknowledgement" if value else "None: a backup is pinged only if the first ping fails"

    rows = [dict(name="Backup owner ping", current=backup(current["backup"]), default=backup(default["backup"]),
                 editor=MAINTAINER, expires="", changed=last_change(events, "backup")),
            dict(name="Acknowledgement deadline", current=minutes(current["ack_minutes"]),
                 default=minutes(default["ack_minutes"]), editor=MAINTAINER, expires="", changed=last_change(events, "ack_minutes"))]
    history = [dict(when=when(e["created_at"]), actor=e["actor"], backup="On" if e["payload"]["backup"] else "Off",
                    ack_minutes=e["payload"]["ack_minutes"] or "None")
               for e in reversed(events)]
    summary = "Backup ping " + ("on" if current["backup"] else "off") + (
        f", deadline {current['ack_minutes']} minutes" if current["ack_minutes"] else "")
    return dict(rows=rows, history=history, summary=summary, current=current)


def workspace(limit, ceilings):
    """The usage ceiling and its warning for the whole board. They are set from the workspace project."""
    rows = [dict(name="Usage ceiling", current=f"{limit['ceiling']}% of a provider account's usage window",
                 default=f"{USAGE_CEILING_DEFAULT}%", editor=OWNER, expires="", changed=last_change(ceilings, "percent")),
            dict(name="Usage warning", current=f"{limit['warning']}%", default=f"{USAGE_WARNING_DEFAULT}%",
                 editor=OWNER, expires="", changed=last_change(ceilings, "warning"))]
    # A ceiling saved before the warning existed records only its percent.
    ceiling_history = [dict(when=when(e["created_at"]), actor=e["actor"], change=f"Usage ceiling {e['payload']['percent']}%"
                            + (f", warning {e['payload']['warning']}%" if "warning" in e["payload"] else ""))
                       for e in reversed(ceilings)]
    return dict(rows=rows, ceiling_history=ceiling_history,
                summary=f"Stop at {limit['ceiling']}% · warn at {limit['warning']}%")


def access_grants(grants, changes, who, show_all, now):
    """Account grants for this project. Only an owner sees every account; everyone sees their own role."""
    def role(value):
        # A delegation change records a department, not a role.
        if not value:
            return "None"
        change = json.loads(value)
        return change.get("role") or change.get("department") or NOT_RECORDED

    def expiry(until_s):
        if not until_s:
            return "No expiry"
        return utc(until_s) + (" (expired)" if until_s <= now else "")
    mine = next((g for g in grants if g["name"] == who), None)
    own = f"{mine['role']}, {'expires ' + expiry(mine['until_s']) if mine['until_s'] else 'no expiry'}" if mine else "None"
    if not show_all:
        return dict(own=own, grants=None, history=None, summary=f"Your role: {own}")
    shown = [dict(name=g["name"], role=g["role"], expires=expiry(g["until_s"])) for g in grants]
    history = [dict(when=utc(c["at_s"]), actor=c["actor"], action=c["action"], name=c["name"],
                    change=f"{role(c['previous'])} → {role(c['new'])}", reason=c["reason"]) for c in changes]
    return dict(own=own, grants=shown, history=history, summary=f"{len(grants)} accounts · your role: {own}")


def overview(ledger, project, primary, roles, limit, roster, grants, changes, who, show_all_access,
             now=None):
    """Everything the settings section shows, read from the records that already exist. `roles` is each department
    with its size, and `limit` is the usage ceiling and its warning."""
    now = int(time.time()) if now is None else now
    return dict(
        departments=departments(roles, recorded(ledger, project, ["wf_capacity"]), roster),
        escalation=escalation(recorded(ledger, project, [escalation_route.COMMAND])),
        workspace=workspace(limit, recorded(ledger, primary, ["set_usage_ceiling"])),
        access=access_grants(grants, changes, who, show_all_access, now),
        notices=notices(recorded(ledger, project, [notice_escalation.COMMAND])),
    )
