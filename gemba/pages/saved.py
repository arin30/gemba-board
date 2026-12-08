"""The receipt of a save and its Undo. A save with no work item returns to a page with ?saved=<name>."""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi.responses import RedirectResponse

from gemba.agents import usage_limit
from gemba.notices import notice_escalation
from gemba.pages import settings_overview
from gemba.work import escalation

# A save with no work item to name returns with ?saved=<name>; the page then shows "Saved: <receipt>" (AF-008).
# Only these fixed receipts are shown, so a link cannot make the board claim a save it did not make up.
SAVES = {
    "grant": "access granted", "revoke": "access revoked",
    "password-reset": "password set", "role": "role saved",
    "drain": "agent taken out of service", "usage-ceiling": "usage ceiling", "limits": "limits",
    "escalation": "exception escalation",
    "notices": "notification and escalation settings",
    "autopilot": "autopilot settings", "model-key": "key of Artificial Analysis", "sonar-key": "Sonar key, sent to GitHub", "model-scores": "lowest scores and highest costs of the models", "model-own": "your choice of the models",
    "project": "project added; choose it in the menu",
    "node": "node", "node-removed": "node removed", "node-tested": "the node answers",
    "phone": "phone", "phone-removed": "phone removed",
    "preferences": "personal settings",
    "passkeys": "passkeys",
}

# A setting save the receipt can undo (F-27), by receipt name: its form, its recorded command and the value in force
# before the first recorded change.
UNDOABLE_SETTINGS = {
    "usage-ceiling": ("/operations/usage-ceiling", "set_usage_ceiling",
                      {"percent": usage_limit.USAGE_CEILING_DEFAULT, "warning": usage_limit.USAGE_WARNING_DEFAULT}),
    "notices": ("/operations/notices", notice_escalation.COMMAND, notice_escalation.DEFAULT),
    "escalation": ("/operations/escalation", escalation.COMMAND, {"direct_to": None}),
}
# How the receipt names a value its Undo restores. A field without a label is sent but not named.
UNDO_LABELS = {"percent": "usage ceiling (percent)", "warning": "usage warning (percent)",
               "backup": "backup ping", "ack_minutes": "acknowledgement deadline (minutes)",
               "route": "exception route", "theme": "theme", "density": "density", "timezone": "time zone"}

def undo_fields(saved, value, who):
    """The fields a setting's own form takes to set a recorded value again, or None when that form cannot set it
    exactly."""
    if saved == "escalation":
        # The form sends exceptions to the person saving it or through Planning; it cannot name anyone else.
        if value["direct_to"] not in (None, who):
            return None
        return {"route": "planning" if value["direct_to"] is None else "direct"}
    return value

def undo_text(value):
    """A form field's value as the form sends it: a checkbox as on or off, nothing as an empty field."""
    if value is True:
        return "on"
    if value is False:
        return "off"
    return "" if value is None else str(value)

def undo_form(route, name, fields, latest_fields):
    """The receipt's Undo: the form fields as text. Its button names each value that differs from now; when the
    form cannot express the value now in force (`latest_fields` is None), it names all."""
    fields = {key: undo_text(value) for key, value in fields.items()}
    latest_fields = latest_fields or {}
    named = [key for key in fields if key in UNDO_LABELS
             and (key not in latest_fields or fields[key] != undo_text(latest_fields[key]))]
    shown = lambda key: (fields[key] or "off").replace("\n", ", ")
    return dict(name=name, route=route, fields=fields,
                before="; ".join(f"{UNDO_LABELS[key]} {shown(key)}" for key in named))

def value_before(events, default):
    """The value of a setting in force before its latest recorded change (the last of `events`)."""
    return events[-2]["payload"] if len(events) > 1 else default

def setting_undo(ledger, project, who, saved):
    """The Undo for a setting this person just saved: the values recorded before their change, to send back through
    the same form, so its role check and validation apply again. The values come from the ledger, never the link, and
    only the person who made the latest change is offered it."""
    if saved not in UNDOABLE_SETTINGS:
        return None
    route, command, default = UNDOABLE_SETTINGS[saved]
    events = settings_overview.recorded(ledger, project, [command])
    if not events or events[-1]["actor"] != who:
        return None
    latest = events[-1]["payload"]
    before = value_before(events, default)
    fields, latest_fields = undo_fields(saved, before, who), undo_fields(saved, latest, who)
    if fields is None or fields == latest_fields:
        return None
    return undo_form(route, saved, fields, latest_fields)

def redirect_saved(url, name):
    """The 303 after a save: back to `url`, which then shows the receipt SAVES[name]."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "saved"]
    query.append(("saved", name))
    return RedirectResponse(urlunsplit(parts._replace(query=urlencode(query))), 303)
