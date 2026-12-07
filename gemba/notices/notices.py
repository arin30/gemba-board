"""Send each due action notice as a ping with no content through an ntfy server, or hold it on the board.

The job "notices" runs this (jobs.py). A notice is due when its outbox row is pending and its action is open.
An account gets a ping only if Settings holds a phone for it (set_phone); every other notice is held on the board.
The project's notice escalation settings (notice_escalation.py) decide when a backup owner is pinged.
Each run first captures each new critical Sonar finding (route_critical_findings) and each new complexity rise (route_complexity_signals), so
their actions are pinged in the same run. A routing error still lets the run's pings go out.
Each run also pings the owners one time for each new alert of the factory itself (factory_alerts.py).
"""
import argparse
from contextlib import closing
from datetime import datetime, timedelta
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from gemba.notices import factory_alerts, notice_escalation
from gemba.work import workflow_v2
from gemba.accounts.access import Access
from gemba.measures.feeds import read_enrollment, read_snapshot
from gemba.measures.measures import COMPLEXITY, complexity_chart, complexity_points
from gemba.work.ledger import Ledger, LedgerInvalid, LedgerNotFound, identity
from gemba.work.workflow_v2 import NTFY_PING_CONTRACT, Workflow

TIMEOUT = 10
SENDER = "notice-sender"
MESSAGE = "You have a Gemba action; open the board"
# The ping of an alert names no tool and no fault: ntfy does not check who reads a topic (owner decision 2026-11-06).
ALERT_MESSAGE = "The Gemba factory has an alert; open the board"
FINDINGS = "sonar-findings"
SECURITY = "security"
_SCHEMA = """CREATE TABLE IF NOT EXISTS notice_ntfy(
 account TEXT PRIMARY KEY, server TEXT NOT NULL, topic TEXT NOT NULL, token TEXT NOT NULL
)"""


def ntfy_accounts(db):
    """Return ({account: {"server", "topic", "token"}}, None), or ({}, the reason every notice is held).
    Settings holds the phones (set_phone)."""
    db.execute(_SCHEMA)
    accounts = {row[0]: dict(server=row[1], topic=row[2], token=row[3])
                for row in db.execute("SELECT account,server,topic,token FROM notice_ntfy ORDER BY account")}
    return accounts, None if accounts else "no phone is set up"


def set_phone(ledger, project, actor, key, account, server, topic, token=""):
    """Save where the pings of one account go: the ntfy server, the topic and, when the server asks for one, a token.
    The record of the change does not hold the token."""
    identity(account)
    address = urlsplit(server)
    if address.scheme not in ("http", "https") or not address.hostname or address.path.strip("/") or address.query:
        raise LedgerInvalid("Give the ntfy server as an address with no path, for example https://ntfy.sh")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", topic):
        raise LedgerInvalid("A topic has 1 to 64 letters, digits, - or _")
    if not re.fullmatch(r"[!-~]{0,256}", token):
        raise LedgerInvalid("A token has no spaces and 256 characters or less")
    server = server.rstrip("/")

    def apply(db, now):
        db.execute(_SCHEMA)
        db.execute("INSERT INTO notice_ntfy(account,server,topic,token) VALUES(?,?,?,?) ON CONFLICT(account) DO UPDATE SET "
                   "server=excluded.server,topic=excluded.topic,token=excluded.token", (account, server, topic, token))
        return None, dict(account=account, server=server, topic=topic)

    return ledger._command(project, actor, key, "set_phone", dict(account=account, server=server, topic=topic), apply)


def remove_phone(ledger, project, actor, key, account):
    """Remove the phone of one account. The notices of the account then stay on the board."""
    def apply(db, now):
        if account not in ntfy_accounts(db)[0]:
            raise LedgerInvalid(f"No phone is set up for {account}")
        db.execute("DELETE FROM notice_ntfy WHERE account=?", (account,))
        return None, dict(account=account)

    return ledger._command(project, actor, key, "remove_phone", dict(account=account), apply)


class Ntfy:
    """One account's ntfy topic. The ping says only that the board has an action for them."""
    contract = NTFY_PING_CONTRACT
    channel = "ntfy"

    def __init__(self, entry, board_url, message=MESSAGE):
        self.server, self.topic, self.token = entry["server"], entry["topic"], entry["token"]
        self.board_url, self.message = board_url, message

    def ping(self):
        body = self.message + (f"\n{self.board_url}" if self.board_url else "")
        request = Request(f"{self.server}/{self.topic}", data=body.encode(), method="POST",
                          headers={"Authorization": f"Bearer {self.token}"} if self.token else {})
        # Only a refusal proves ntfy never took the ping, so only a refusal is retried; a timeout or reset may have delivered it.
        try:
            with urlopen(request, timeout=TIMEOUT) as response:
                answer = json.load(response)
        except HTTPError:
            return "refused", None
        except URLError as error:
            return ("refused" if isinstance(error.reason, ConnectionRefusedError) else "unknown"), None
        except (OSError, ValueError, HTTPException):
            return "unknown", None
        message_id = answer.get("id") if isinstance(answer, dict) else None
        if isinstance(message_id, str) and re.fullmatch(r"[A-Za-z0-9]{1,64}", message_id):
            return "sent", message_id
        return "unknown", None


def route_critical_findings(ledger_path, registry, feeds):
    """C-41: an individual critical finding goes straight to Security.

    For each enrolled project, the new BLOCKER or CRITICAL findings of one rule in the last complete list the Sonar feed
    read become one request, once: its origin is sonar/<issue key>+<issue key>... A rule broken in five places needs one
    change, not five plans (GF-573 to GF-577, 2026-12-05). Findings already open in the first complete list the feed
    recorded are not routed; Measures shows them. The project's owner owns it, but it has no due time, so the owner gets
    no action: the agents triage and plan it (My actions holds only the owner's steps). With a security department registered in the project the request moves
    to that department's backlog; otherwise it waits in New requests. Nothing here approves Ready or dispatches work.
    """
    if not feeds:
        return  # No feed cache is configured, so there is no finding to route.
    ledger = Ledger(ledger_path)
    workflow = Workflow(ledger)
    access = Access(ledger_path.parent / "access.sqlite")
    with closing(ledger._connect()) as db:
        projects = [row[0] for row in db.execute("SELECT project FROM wf_projects ORDER BY project")]
    for project in projects:
        scope = read_enrollment(registry, project, "sonar")
        # The same two grants the board checks before it shows this feed.
        if scope is None or scope.repo not in workflow.grant(project)["repos"]:
            continue
        sonar = read_snapshot(feeds, project, "sonar", scope=scope)["data"] or {}
        if sonar.get("baseline_finding_ids") is None:
            continue
        already_open = set(sonar["baseline_finding_ids"])
        with closing(ledger._connect()) as db:
            captured = {"sonar/" + key for row in db.execute("SELECT origin FROM work WHERE project=? AND origin LIKE 'sonar/%'", (project,))
                        for key in row[0].removeprefix("sonar/").split("+")}
            security = db.execute("SELECT 1 FROM dispatch_roles WHERE project=? AND role=?", (project, SECURITY)).fetchone()
        new = [finding for finding in sonar.get("findings") or []
               if finding["severity"] in ("BLOCKER", "CRITICAL") and finding["id"] not in already_open
               and "sonar/" + finding["id"] not in captured]
        # The first current owner by name; the notice escalation settings decide whether another owner hears too.
        owner = next((g["name"] for g in access.project_grants(project)[0]
                      if g["role"] == "owner" and access.allows(g["name"], project, "own_action")), None)
        if new and owner is None:
            print(f"{len(new)} critical Sonar findings held: {project} has no current owner")
            continue
        # (severity, rule): lists of issue keys. Each list fits one key of 256 characters, also with "/security" added.
        groups = {}
        for finding in new:
            keys = groups.setdefault((finding["severity"], finding["rule"]), [[]])
            if len("sonar/" + "+".join(keys[-1] + [finding["id"]]) + "/security") > 256:
                keys.append([])
            keys[-1].append(finding["id"])
        for (severity, rule), lists in groups.items():
            for keys in lists:
                origin = "sonar/" + "+".join(keys)
                title = f"{severity.capitalize()} Sonar finding: {rule}" + (f" ({len(keys)} places)" if len(keys) > 1 else "")
                detail = (f"SonarCloud reports {'this finding' if len(keys) == 1 else 'these findings'} open on {scope.target}"
                          f" at its analysis of {sonar['analysis_at']}.")
                if not security:
                    detail += f" No {SECURITY} department is registered in this project, so it waits in New requests."
                work = ledger.capture(project, FINDINGS, origin, title, detail=detail, owner=owner, origin=origin,
                                      source=("SonarCloud issue " if len(keys) == 1 else "SonarCloud issues ") + ", ".join(keys))
                if security:
                    ledger.transition(project, FINDINGS, origin + "/security", work["id"], work["version"], "backlog",
                                      department=SECURITY)
    

COMPLEXITY_SIGNALS = "complexity-signals"


def route_complexity_signals(ledger_path, registry, feeds):
    """When complexity rises out of control, the agents get work to bring it back.

    For each enrolled project with a Sonar feed, both complexity metrics are charted as XmR control charts
    (measures.complexity_chart). A rise signal at the
    newest point becomes one request for each run of rising points: its origin is complexity/<metric>/<first day of the
    run>. It has no due time, so the owner gets no action: it waits in New requests and the autopilot plans it.
    """
    if not feeds:
        return
    ledger = Ledger(ledger_path)
    workflow = Workflow(ledger)
    access = Access(ledger_path.parent / "access.sqlite")
    with closing(ledger._connect()) as db:
        projects = [row[0] for row in db.execute("SELECT project FROM wf_projects ORDER BY project")]
    for project in projects:
        scope = read_enrollment(registry, project, "sonar")
        if scope is None or scope.repo not in workflow.grant(project)["repos"]:
            continue
        sonar = read_snapshot(feeds, project, "sonar", scope=scope)["data"] or {}
        rows = sonar.get("complexity") or []
        charts = [complexity_chart(complexity_points(rows, metric), metric) for metric in COMPLEXITY]
        signals = [chart["signal"] for chart in charts if chart and chart["signal"]]
        owner = next((g["name"] for g in access.project_grants(project)[0]
                      if g["role"] == "owner" and access.allows(g["name"], project, "own_action")), None)
        if signals and owner is None:
            print(f"{len(signals)} complexity signals held: {project} has no current owner")
            continue
        with closing(ledger._connect()) as db:
            captured = {row[0] for row in db.execute("SELECT origin FROM work WHERE project=? AND origin LIKE 'complexity/%'", (project,))}
        for signal in signals:
            origin = f"complexity/{signal['metric']}/{signal['start']}"
            if origin in captured:
                continue  # This rise already has its request.
            detail = (f"The {signal['name'].lower()} control chart of the board signals: {' and '.join(signal['signals'])}. "
                      f"On {signal['day']} it is {signal['value']:.1f} points per 1,000 lines; the "
                      f"{'fixed' if signal['fixed'] else 'temporary'} limits are {signal['lower']:.1f} to {signal['upper']:.1f} "
                      f"around {signal['center']:.1f}. The rise started on {signal['start']}. Find the merged changes that "
                      f"raised it and simplify them until the chart is back inside its limits. If the rise is intended, "
                      f"record the change in a pull request that adds it to measures.LIMITS_RESTART, so the limits restart.")
            ledger.capture(project, COMPLEXITY_SIGNALS, origin, f"Bring {signal['name'].lower()} back inside its control limits",
                           detail=detail, source="QA complexity control chart", owner=owner, origin=origin)


def send_due_notices(ledger_path, board_url):
    ledger = Ledger(ledger_path)
    workflow = Workflow(ledger)
    access = Access(ledger_path.parent / "access.sqlite")
    authorize = lambda recipient, project, work, action, channel: access.allows(recipient, project, "own_action")
    run = uuid4().hex
    now = datetime.fromisoformat(workflow_v2._timestamp())
    with closing(ledger._connect()) as db, db:
        accounts, reason = ntfy_accounts(db)
        if reason:
            print(f"Every notice held: {reason}")
        # A notice the owner's ntfy refused stays due, so a ping to the owner's backup is still retried.
        due = db.execute("""SELECT o.project,o.action_id,a.owner FROM outbox o JOIN actions a ON a.project=o.project AND a.id=o.action_id
                            WHERE o.state IN ('pending','refused') AND a.state='open' ORDER BY o.action_id""").fetchall()
        # The owner's ping went out (or may have) and nobody else has been offered the action yet.
        unacknowledged = db.execute("""SELECT n.project,n.action_id,n.recipient,n.last_at FROM wf_notices n
            JOIN actions a ON a.project=n.project AND a.id=n.action_id
            WHERE a.state='open' AND n.recipient=a.owner AND n.status IN ('sent','unknown') AND n.ack IS NULL
            AND NOT EXISTS (SELECT 1 FROM wf_notices b WHERE b.project=n.project AND b.action_id=n.action_id AND b.recipient!=n.recipient)
            ORDER BY n.action_id""").fetchall()
        settings = {row[0]: notice_escalation.current(db, row[0]) for row in [*due, *unacknowledged]}

    def offer_backup(project, action_id, owner, unacknowledged_before=None):
        # PRD 175: offer the action once to a backup, another owner of the project, who administers its access.
        # The ping needs their ntfy entry; with no such owner, or with backup escalation off, the action stays on the board.
        if not settings[project]["backup"]:
            return
        backup = next((g["name"] for g in access.project_grants(project)[0] if g["role"] == "owner" and g["name"] != owner
                       and g["name"] in accounts and access.allows(g["name"], project, "own_action")), None)
        if backup:
            notify(workflow, run, authorize, board_url, project, action_id, backup, accounts[backup], backup_for=owner,
                   unacknowledged_before=unacknowledged_before)

    for project, action_id, owner in due:
        status = notify(workflow, run, authorize, board_url, project, action_id, owner, accounts.get(owner))
        if status in ("held", "suppressed", "refused"):
            offer_backup(project, action_id, owner)
    for project, action_id, owner, last_at in unacknowledged:
        minutes = settings[project]["ack_minutes"]
        if not minutes:
            continue
        deadline_missed_before = (now - timedelta(minutes=minutes)).isoformat(timespec="microseconds")
        if last_at <= deadline_missed_before:
            offer_backup(project, action_id, owner, unacknowledged_before=deadline_missed_before)


def send_alert_pings(ledger_path, board_url):
    """Ping each owner one time for each open alert of the factory that has no ping yet. An owner is the person that a
    project's autopilot works for. A ping that ntfy refused is tried again in a later run, PING_TRIES times in all.
    A ping with no answer may be out, so it is never sent again."""
    access = Access(ledger_path.parent / "access.sqlite")
    with closing(Ledger(ledger_path)._connect()) as db:
        accounts, _ = ntfy_accounts(db)
        db.executescript(factory_alerts.SCHEMA)
        recipients = sorted({owner for project, owner in db.execute("SELECT project, owner FROM autopilot_settings")
                             if owner in accounts and access.allows(owner, project, "own_action")})
        due = db.execute("SELECT id FROM factory_alerts WHERE closed_at IS NULL AND notice IN ('pending','refused') "
                         "AND tries<? ORDER BY id", (factory_alerts.PING_TRIES,)).fetchall()
        for (alert,) in due:
            if not recipients:
                outcome = "held"
            else:
                # The try is on record before the ping goes out, so a run that stops here does not ping a second time.
                with db:
                    db.execute("UPDATE factory_alerts SET notice='sending', tries=tries+1 WHERE id=?", (alert,))
                outcomes = {Ntfy(accounts[name], board_url, ALERT_MESSAGE).ping()[0]
                            for name in recipients}
                outcome = next(o for o in ("sent", "unknown", "refused") if o in outcomes)
            with db:
                db.execute("UPDATE factory_alerts SET notice=? WHERE id=?", (outcome, alert))
            print(f"Alert {alert}: {outcome}")


def notify(workflow, run, authorize, board_url, project, action_id, recipient, entry, backup_for=None, unacknowledged_before=None):
    """Reserve one recipient's notice, ping ntfy when they have an entry, and return where the notice stands."""
    channel = "ntfy" if entry else "board"
    reserved = workflow.reserve_notice(project, SENDER, f"notice/{action_id}/{recipient}/{channel}", action_id, recipient=recipient,
                                       channel=channel, authorize=authorize, conditional=bool(entry), backup_for=backup_for,
                                       unacknowledged_before=unacknowledged_before)
    if not entry:
        return reserved["status"]
    try:
        result = workflow.ping_notice(project, action_id, recipient, run=run, authorize=authorize,
                                      destination=Ntfy(entry, board_url))
    except LedgerNotFound:
        print(f"Notice for action {action_id}: recipient no longer qualifies")
        return None
    print(f"Notice for action {action_id}: {result['status']}")
    return result["status"]

def main(argv=None):
    parser = argparse.ArgumentParser(description="Ping due Gemba actions through ntfy and hold the rest")
    parser.add_argument("--send", action="store_true", required=True)
    parser.parse_args(argv)
    data = os.environ.get("GEMBA_V2_DATA")
    path = Path(data) / "work.sqlite" if data else None
    if path is None or path.is_symlink() or not path.is_file():
        parser.error("Supply an existing active V2 ledger")
    try:
        route_critical_findings(path, os.environ.get("GEMBA_V2_FEED_REGISTRY"), os.environ.get("GEMBA_V2_FEEDS"))
        route_complexity_signals(path, os.environ.get("GEMBA_V2_FEED_REGISTRY"), os.environ.get("GEMBA_V2_FEEDS"))
    finally:
        try:
            send_due_notices(path, os.environ.get("GEMBA_V2_ORIGIN"))
        finally:
            send_alert_pings(path, os.environ.get("GEMBA_V2_ORIGIN"))


if __name__ == "__main__":
    main()
