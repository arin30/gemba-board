"""Transactional board work. This module has no executor, notification sender or V1 hooks.

Callers authenticate the principal and authorize each operation for the actual project before
calling. The project filter is repeated in the database, including on replays and detail reads.
A rehearsal database is a separate file in fixture mode.
"""

from contextlib import closing
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

if __package__:
    from gemba.work import fence
else:
    import fence


from contextvars import ContextVar
from contextlib import nullcontext

# Trusted internal calls have their own authorization. Web commands install a request-bound
# guard that keeps session/grant revocation serialized through the actual database commit.
command_authorizer = ContextVar("gemba_command_authorizer", default=None)


class LedgerInvalid(ValueError):
    pass


class LedgerConflict(ValueError):
    pass


class LedgerNotFound(LookupError):
    pass


_APP_ID = 0x474D4232
_SCHEMA = """
CREATE TABLE authority (
  singleton INTEGER PRIMARY KEY CHECK(singleton=1), installation TEXT NOT NULL,
  mode TEXT NOT NULL CHECK(mode IN ('board','rehearsal')),
  generation INTEGER NOT NULL CHECK(generation>0)
);
CREATE TABLE work (
  id INTEGER PRIMARY KEY, project TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('request','todo')),
  state TEXT NOT NULL, version INTEGER NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL,
  source TEXT NOT NULL, origin TEXT, creator TEXT NOT NULL, owner TEXT NOT NULL,
  acceptance TEXT NOT NULL DEFAULT '', approved_by TEXT, ever_ready INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(project,id), UNIQUE(project,origin)
);
CREATE TABLE actions (
  id INTEGER PRIMARY KEY, project TEXT NOT NULL, work_id INTEGER NOT NULL, kind TEXT NOT NULL,
  owner TEXT NOT NULL, body TEXT NOT NULL, resume_when TEXT NOT NULL, due_at TEXT,
  state TEXT NOT NULL CHECK(state IN ('open','done')), version INTEGER NOT NULL, evidence TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  FOREIGN KEY(project,work_id) REFERENCES work(project,id), UNIQUE(project,id)
);
CREATE UNIQUE INDEX one_open_action ON actions(project,work_id,kind) WHERE state='open';
CREATE INDEX my_actions ON actions(project,owner,state);
CREATE TABLE outbox (
  action_id INTEGER PRIMARY KEY, project TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT NOT NULL, FOREIGN KEY(project,action_id) REFERENCES actions(project,id)
);
CREATE TABLE events (
  id INTEGER PRIMARY KEY, project TEXT NOT NULL, work_id INTEGER, actor TEXT NOT NULL,
  command TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL,
  FOREIGN KEY(project,work_id) REFERENCES work(project,id)
);
CREATE INDEX item_events ON events(project,work_id,id);
CREATE TABLE commands (
  project TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL, response TEXT NOT NULL,
  event_id INTEGER NOT NULL REFERENCES events(id), PRIMARY KEY(project,key)
);
"""

# _SCHEMA is version 1. Each entry upgrades a ledger from the version before it. Only append:
# boards in service have already applied every released entry.
_MIGRATIONS = {
    2: """
CREATE TABLE messages (
  id INTEGER PRIMARY KEY, project TEXT NOT NULL, work_id INTEGER NOT NULL, speaker TEXT NOT NULL,
  visibility TEXT NOT NULL CHECK(visibility IN ('public','private')), body TEXT NOT NULL,
  actor TEXT NOT NULL, created_at TEXT NOT NULL, FOREIGN KEY(project,work_id) REFERENCES work(project,id)
);
CREATE TABLE artifact_links (
  id INTEGER PRIMARY KEY, project TEXT NOT NULL, work_id INTEGER NOT NULL, uri TEXT NOT NULL,
  sha256 TEXT NOT NULL, scope TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
  FOREIGN KEY(project,work_id) REFERENCES work(project,id)
);
""",
    # A request's roadmap days, YYYY-MM-DD, with their own version: see Ledger.schedule.
    3: """
CREATE TABLE work_dates (
  project TEXT NOT NULL, work_id INTEGER NOT NULL, start_date TEXT, target_date TEXT, version INTEGER NOT NULL,
  PRIMARY KEY(project,work_id), FOREIGN KEY(project,work_id) REFERENCES work(project,id)
);
""",
}
_VERSION = max(_MIGRATIONS)

# What planning records before a request may become Ready. Owner, acceptance criteria and
# the approving principal have their own columns on the work row.
PLAN_FIELDS = (
    "recipient",
    "opportunity",
    "expected_change",
    "slice",
    "exclusions",
    "service_class",
    "dependencies",
    "capacity_estimate",
    "verification_pipeline",
    "downstream_approver",
)

# Where work lands in each state and what happens to it next.
_NEXT_STEPS = {
    "needs_triage": ("Work → New requests", "A steward decides on the request"),
    "todo": ("My actions", "The owner completes the to-do"),
    "ready": ("Work → Factory floor", "A station pulls it from the ready queue"),
    "active": ("Work → Factory floor", "The station makes and verifies it"),
    "blocked": ("Work → Factory floor", "A steward sends it back to New requests once its blocker action is done"),
    # No request moves to parked any more. Old parked requests go back to New requests.
    "parked": ("Work → Factory floor", "The board sends it back to New requests to plan it again"),
    "discovery": ("Work → Factory floor", "The owner investigates, then a steward sends it back to New requests"),
    "deferred": ("Work → Factory floor", "The board sends it back to New requests on its date"),
    "backlog": ("Work → Factory floor", "Its department closes it against agreed criteria, or a steward sends it back to New requests to plan it"),
    "declined": ("Closed", "None · a steward can send it back to New requests"),
    "duplicate": ("Closed", "Work continues on the original item"),
    "done": ("Closed", "None"),
}

# The triage decisions each state accepts, in the order the work item offers them.
TRIAGE_DECISIONS = {
    "needs_triage": ("ready", "discovery", "deferred", "todo", "backlog", "declined", "duplicate"),
    "parked": ("needs_triage", "declined"),
    "discovery": ("needs_triage", "declined"),
    "deferred": ("needs_triage", "declined"),
    "backlog": ("needs_triage", "declined", "done"),
    "duplicate": ("needs_triage",),
    "declined": ("needs_triage",),
    "ready": ("needs_triage",),
    "blocked": ("needs_triage",),
}


def receipt(work):
    """The receipt for captured work: its ID, destination, owner, next step, and its source with a link to it."""
    destination, next_step = _NEXT_STEPS.get(work["state"], (work["state"], ""))
    # A routed flow signal or a trial is assigned work, not a personal to-do (FLOW-UX-16).
    if work.get("source") == "improvement" and work["state"] == "todo":
        next_step = "Each action owner records a result from My actions"
    # A contributor's pull request is reviewed where it was opened and needs no factory assignment (PRD 82).
    if work.get("source") == "upstream pull request" and work["state"] == "needs_triage":
        next_step += " · The pull request stays under review upstream and needs no factory assignment"
    return dict(
        id=work["id"], destination=destination, owner=work["owner"], next_step=next_step,
        source=work["source"], source_link=source_link(work),
    )


def source_link(work):
    """Where captured work came from: its upstream item, or else its own board record."""
    origin = work.get("origin") or ""
    if origin.startswith("https://"):
        return origin
    if origin.startswith("case/"):  # Engineering work a department opened from its case
        return "/work/" + origin.removeprefix("case/")
    return f"/work/{work['id']}"


def _text(value, label, *, optional=False, limit=16384):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise LedgerInvalid(f"Invalid {label}")
    if not optional and not value.strip():
        raise LedgerInvalid(f"Missing {label}")
    return value


def _identifier(value, label):
    return _text(value, label, limit=256)


def identity(value):
    """A name that is safe in a path, a link and a command: a project or a board."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:@/-]{1,160}", value):
        raise LedgerInvalid("Invalid identity")
    return value


def _positive(value, label):
    if type(value) is not int or value < 1:
        raise LedgerInvalid(f"Invalid {label}")
    return value


def _day(value, label):
    """A calendar day written as YYYY-MM-DD."""
    _text(value, label, limit=10)
    try:
        valid = date.fromisoformat(value).isoformat() == value
    except ValueError:
        valid = False
    if not valid:
        raise LedgerInvalid(f"Invalid {label}; use YYYY-MM-DD")
    return value


# A deferred request comes back to New requests on its date, at most this many days after its move (# no request is set aside without a next step).
LATER_DAYS = 90


def _until(value):
    """The day a deferred request comes back: after today, and at most LATER_DAYS from today (UTC)."""
    day = date.fromisoformat(_day(value, "date it comes back"))
    today = datetime.now(timezone.utc).date()
    if not 0 < (day - today).days <= LATER_DAYS:
        raise LedgerInvalid(f"Give Later a date after today and at most {LATER_DAYS} days from today")
    return value


def _days(start, target):
    """A request's roadmap start day and target day, checked."""
    start, target = _day(start, "start date"), _day(target, "target date")
    if target < start:
        raise LedgerInvalid("The target date cannot be before the start date")
    return start, target


def _first_days(conn, project, work_id, now):
    """Each request has roadmap days from its first minute. Until a person or the autopilot
    plans the request, they are the day of its creation, with version 0: nobody set them."""
    conn.execute("INSERT OR IGNORE INTO work_dates VALUES (?,?,?,?,0)", (project, work_id, now[:10], now[:10]))


def _timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _instant(value):
    _text(value, "timestamp", limit=64)
    try:
        result = datetime.fromisoformat(value)
        if result.tzinfo is None:
            raise ValueError
        return result.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError) as exc:
        raise LedgerInvalid("Timestamp requires an explicit timezone") from exc


def _json(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _row(conn, table, project, row_id):
    _positive(row_id, "record ID")
    # Table is selected by internal callers, never from request data.
    row = conn.execute(
        f"SELECT * FROM {table} WHERE project=? AND id=?", (project, row_id)
    ).fetchone()
    if row is None:
        raise LedgerNotFound("Record unavailable in this project")
    return dict(row)


def _expect(row, version):
    if row["version"] != _positive(version, "expected version"):
        raise LedgerConflict("Record changed; reload before trying again")


class Ledger:
    def __init__(self, path, *, rehearsal=False):
        self.path = Path(path)
        mode = "rehearsal" if rehearsal else "board"
        if self.path.is_symlink():
            raise LedgerInvalid("Use a dedicated ledger file")
        # Never open a V1 database for writes, even if an operator points at the wrong file.
        if self.path.is_file() and self.path.stat().st_size:
            with self.path.open("rb") as stream:
                header = stream.read(100)
            if (
                header[:16] != b"SQLite format 3\x00"
                or int.from_bytes(header[68:72], "big") != _APP_ID
            ):
                raise LedgerInvalid("File is not a Gemba work ledger")
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                if conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    raise LedgerInvalid("File already contains another schema")
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute(f"PRAGMA application_id={_APP_ID}")
                conn.execute("PRAGMA user_version=1")
                conn.execute(
                    "INSERT INTO authority VALUES (1,?,?,1)", (str(uuid4()), mode)
                )
                version = 1
            elif (
                version < 0
                or conn.execute("PRAGMA application_id").fetchone()[0] != _APP_ID
            ):
                raise LedgerInvalid("Unsupported work ledger version")
            elif version > _VERSION:
                # Never run an older release against a ledger that a newer release migrated.
                raise LedgerInvalid("This ledger needs a newer release")
            for target in range(version + 1, _VERSION + 1):
                for statement in _MIGRATIONS[target].split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute(f"PRAGMA user_version={target}")
            authority = conn.execute(
                "SELECT mode,installation FROM authority WHERE singleton=1"
            ).fetchone()
            if authority["mode"] != mode:
                raise LedgerInvalid("Board and rehearsal data must use different files")
            self.installation = authority["installation"]

    def _connect(self):
        if self.path.is_symlink():
            raise LedgerInvalid("Ledger path was replaced with a link")
        conn = sqlite3.connect(
            self.path.resolve().as_uri() + "?mode=rw", uri=True, timeout=10
        )
        if hasattr(self, "installation"):
            try:
                if (
                    conn.execute("PRAGMA application_id").fetchone()[0] != _APP_ID
                    or conn.execute(
                        "SELECT installation FROM authority WHERE singleton=1"
                    ).fetchone()[0]
                    != self.installation
                ):
                    raise LedgerConflict(
                        "The enrolled ledger has been replaced; reconciliation required"
                    )
            except BaseException:
                conn.close()
                raise
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA fullfsync=ON")
        return conn

    def list_work(self, project):
        _identifier(project, "project")
        with closing(self._connect()) as conn:
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM work WHERE project=? ORDER BY id DESC", (project,)
                )
            ]

    def work_dates(self, project):
        """Each dated or once-dated request's roadmap days: {work ID: {"start", "target", "version"}}."""
        _identifier(project, "project")
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT work_id,start_date,target_date,version FROM work_dates WHERE project=?", (project,)
            )
            return {r["work_id"]: dict(start=r["start_date"], target=r["target_date"], version=r["version"]) for r in rows}

    def deferred_until(self, project):
        """The date each deferred request comes back: {work ID: YYYY-MM-DD}. A request deferred before dates were
        required has None."""
        _identifier(project, "project")
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT w.id, json_extract(e.payload,'$.until') AS until FROM work w JOIN events e "
                "ON e.project=w.project AND e.work_id=w.id AND e.command='transition' "
                "AND json_extract(e.payload,'$.state')='deferred' WHERE w.project=? AND w.state='deferred' "
                "ORDER BY e.id", (project,)
            )
            return {r["id"]: r["until"] for r in rows}  # the last move to deferred is the last row

    def first_plans(self, project):
        """The first roadmap days that each request got: {work ID: {"start", "target"}}. A later change of the days
        does not change them, so the roadmap can show how far the plan moved."""
        _identifier(project, "project")
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT work_id, json_extract(payload,'$.start') AS start, json_extract(payload,'$.target') AS target "
                "FROM events WHERE project=? AND command='schedule' AND json_extract(payload,'$.start') IS NOT NULL "
                "ORDER BY id DESC", (project,)
            )
            return {r["work_id"]: dict(start=r["start"], target=r["target"]) for r in rows}  # the oldest row is the last

    def scheduled_by(self, project):
        """Who set the roadmap days of each request the last time: {work ID: actor}."""
        _identifier(project, "project")
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT work_id, actor FROM events WHERE project=? AND command='schedule' ORDER BY id",
                                (project,))
            return {r["work_id"]: r["actor"] for r in rows}  # the newest row is the last

    def get_work(self, project, work_id):
        _identifier(project, "project")
        with closing(self._connect()) as conn:
            return _row(conn, "work", project, work_id)

    def list_actions(self, project, owner=None):
        _identifier(project, "project")
        query = "SELECT * FROM actions WHERE project=?"
        params = [project]
        if owner is not None:
            params.append(_identifier(owner, "owner"))
            query += " AND owner=?"
        with closing(self._connect()) as conn:
            return [
                dict(row)
                for row in conn.execute(query + " ORDER BY state DESC,id DESC", params)
            ]

    def plan(self, project, work_id):
        """The plan approved by the latest Ready transition, or None."""
        approved = [
            e["payload"]["plan"]
            for e in self.events(project, work_id)
            if e["command"] == "transition"
            and e["payload"]["state"] == "ready"
            and "plan" in e["payload"]
        ]
        return approved[-1] if approved else None

    def proposed_change(self, project, work_id):
        """A plan proposed back to triage as {field: [approved, proposed]} for each changed field."""
        approved, proposed = {}, None
        for e in self.events(project, work_id):
            if e["command"] != "transition":
                continue
            if e["payload"]["state"] == "ready":
                approved, proposed = e["payload"].get("plan", {}), None
            elif "plan" in e["payload"]:
                proposed = e["payload"]["plan"]
        if proposed is None:
            return {}
        return {
            field: [approved.get(field), proposed[field]]
            for field in PLAN_FIELDS
            if approved.get(field) != proposed[field]
        }

    def issue_intake(self, project, work_id):
        """The latest issue intake recorded by describe_issue, or None."""
        records = [
            e["payload"]
            for e in self.events(project, work_id)
            if e["command"] == "describe_issue"
        ]
        return records[-1] if records else None

    def messages(self, project, work_id):
        _identifier(project, "project")
        with closing(self._connect()) as conn:
            _row(conn, "work", project, work_id)
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM messages WHERE project=? AND work_id=? ORDER BY id",
                    (project, work_id),
                )
            ]

    def artifacts(self, project, work_id):
        _identifier(project, "project")
        with closing(self._connect()) as conn:
            _row(conn, "work", project, work_id)
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM artifact_links WHERE project=? AND work_id=? ORDER BY id",
                    (project, work_id),
                )
            ]

    def events(self, project, work_id):
        _identifier(project, "project")
        with closing(self._connect()) as conn:
            _row(conn, "work", project, work_id)
            rows = conn.execute(
                "SELECT * FROM events WHERE project=? AND work_id=? ORDER BY id",
                (project, work_id),
            )
            return [dict(row) | {"payload": json.loads(row["payload"])} for row in rows]

    def _command(self, project, actor, key, operation, payload, apply):
        _identifier(project, "project")
        _identifier(actor, "actor")
        _identifier(key, "command key")
        fingerprint = sha256(_json([actor, operation, payload]).encode()).hexdigest()
        authorize = command_authorizer.get()
        guard = authorize(project, actor) if authorize else nullcontext(None)
        with guard as verify_scope, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if verify_scope is not None:
                verify_scope(conn)
            try:
                binding = fence.check(conn, self)
            except (ValueError, OSError, sqlite3.Error) as exc:
                raise LedgerConflict(
                    "Independent witness unavailable or ledger rewound; admission held"
                ) from exc

            previous = conn.execute(
                "SELECT fingerprint,response FROM commands WHERE project=? AND key=?",
                (project, key),
            ).fetchone()
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise LedgerConflict(
                        "Command key already belongs to a different request"
                    )
                return json.loads(previous["response"])
            now = _timestamp()
            work_id, result = apply(conn, now)
            event = conn.execute(
                "INSERT INTO events(project,work_id,actor,command,payload,created_at) VALUES (?,?,?,?,?,?)",
                (project, work_id, actor, operation, _json(payload), now),
            )
            conn.execute(
                "INSERT INTO commands VALUES (?,?,?,?,?)",
                (project, key, fingerprint, _json(result), event.lastrowid),
            )
            try:
                fence.advance(
                    conn,
                    binding,
                    _json([project, actor, key, fingerprint, event.lastrowid, result]),
                )
            except (ValueError, OSError, sqlite3.Error) as exc:
                raise LedgerConflict(
                    "Independent witness did not confirm the commit; reconcile before retry"
                ) from exc
            return result

    def capture(
        self,
        project,
        actor,
        key,
        title,
        *,
        detail="",
        source="board",
        owner=None,
        kind="request",
        origin=None,
    ):
        if kind not in ("request", "todo"):
            raise LedgerInvalid("Use request or todo")
        _text(title, "title", limit=500)
        _text(detail, "detail", optional=True)
        _text(source, "source", limit=1000)
        owner = _identifier(owner if owner is not None else actor, "owner")
        if origin is not None:
            _identifier(origin, "legacy source identity")
        if origin is not None and kind != "request":
            raise LedgerInvalid("Adopt historical work into New requests before assignment")
        payload = dict(
            title=title,
            detail=detail,
            source=source,
            owner=owner,
            kind=kind,
            origin=origin,
        )

        def apply(conn, now):
            if origin is not None:
                prior = conn.execute(
                    "SELECT * FROM work WHERE project=? AND origin=?", (project, origin)
                ).fetchone()
                if prior:
                    return prior["id"], dict(prior)
            state = "todo" if kind == "todo" else "needs_triage"
            work_id = conn.execute(
                "INSERT INTO work(project,kind,state,version,title,detail,source,origin,creator,owner,created_at,updated_at) "
                "VALUES (?,?,?,1,?,?,?,?,?,?,?,?)",
                (
                    project,
                    kind,
                    state,
                    title,
                    detail,
                    source,
                    origin,
                    actor,
                    owner,
                    now,
                    now,
                ),
            ).lastrowid
            work = _row(conn, "work", project, work_id)
            if kind == "request":
                _first_days(conn, project, work_id, now)
            if kind == "todo":
                action_id = conn.execute(
                    "INSERT INTO actions(project,work_id,kind,owner,body,resume_when,state,version,created_at,updated_at) "
                    "VALUES (?,?,'todo',?,?,'','open',1,?,?)",
                    (project, work_id, owner, title, now, now),
                ).lastrowid
                work["action_id"] = action_id
            return work_id, work

        return self._command(project, actor, key, "capture", payload, apply)

    def transition(
        self,
        project,
        actor,
        key,
        work_id,
        expected_version,
        state,
        *,
        owner=None,
        reason="",
        acceptance="",
        plan=None,
        duplicate_of=None,
        department=None,
        plan_from=None,
        until=None,
    ):
        """Triage a request. Ready approves a plan; a plan sent back to triage is a proposal.
        Backlog routes the request to a registered `department`'s backlog (PRD 82).
        `plan_from` names an earlier work item whose approved plan this Ready reuses unchanged: scheduled work
        may reuse its approved standard (PRD line 84).
        `until` is the day a deferred request comes back to New requests (YYYY-MM-DD): Later needs it."""
        _identifier(state, "state")
        _text(reason, "reason", optional=True)
        _text(acceptance, "acceptance", optional=True)
        if owner is not None:
            _identifier(owner, "owner")
        if plan is not None:
            if not isinstance(plan, dict) or set(plan) != set(PLAN_FIELDS):
                raise LedgerInvalid("A plan records " + ", ".join(PLAN_FIELDS))
            for field in PLAN_FIELDS:
                _text(plan[field], field.replace("_", " "), limit=2000)
            if state not in ("ready", "needs_triage"):
                raise LedgerInvalid("Approve a plan as Ready or send it back to New requests")
        if state == "ready" and (
            not acceptance.strip() or owner is None or plan is None
        ):
            raise LedgerInvalid(
                "Ready needs agreed acceptance criteria, an owner and a plan"
            )
        if (state == "duplicate") != (duplicate_of is not None):
            raise LedgerInvalid("A duplicate names the work item it duplicates")
        if (state == "deferred") != (until is not None):
            raise LedgerInvalid("Later needs the date it comes back, and only Later has one")
        if until is not None:
            _until(until)
        if (state == "backlog") != (department is not None):
            raise LedgerInvalid("A department backlog names its department")
        if department is not None:
            _identifier(department, "department")
        if plan_from is not None and (state != "ready" or plan is None or type(plan_from) is not int):
            raise LedgerInvalid("A reused plan is approved as Ready with the plan it reuses")
        payload = dict(
            id=work_id,
            version=expected_version,
            state=state,
            owner=owner,
            reason=reason,
            acceptance=acceptance,
        )
        # Commands recorded before these fields existed keep their original fingerprints.
        if plan is not None:
            payload["plan"] = plan
        if duplicate_of is not None:
            payload["duplicate_of"] = duplicate_of
        if department is not None:
            payload["department"] = department
        if plan_from is not None:
            payload["plan_from"] = plan_from
        if until is not None:
            payload["until"] = until

        def apply(conn, now):
            work = _row(conn, "work", project, work_id)
            _expect(work, expected_version)
            if plan_from is not None:
                reused = conn.execute(
                    "SELECT json_extract(payload,'$.plan') FROM events WHERE project=? AND work_id=?"
                    " AND command='transition' AND json_extract(payload,'$.state')='ready' ORDER BY id DESC LIMIT 1",
                    (project, plan_from),
                ).fetchone()
                if reused is None or reused[0] is None or json.loads(reused[0]) != plan:
                    raise LedgerConflict("Reuse the plan approved for that work item, unchanged")
            if work["kind"] != "request" or state not in TRIAGE_DECISIONS.get(
                work["state"], ()
            ):
                raise LedgerConflict("This transition is unavailable")
            # A department closes routine work against criteria it agreed (PRD 101).
            if state == "done" and not acceptance.strip():
                raise LedgerInvalid("Closing department work records the criteria it met")
            if duplicate_of is not None:
                original = _row(conn, "work", project, duplicate_of)
                if original["id"] == work_id or original["state"] == "duplicate":
                    raise LedgerConflict("Link the duplicate to the original work item")
                # A duplicate's latest transition names its original; that original
                # may not become a duplicate itself, or the link would chain.
                if conn.execute(
                    "SELECT 1 FROM work w JOIN events e"
                    " ON e.project=w.project AND e.work_id=w.id"
                    " WHERE w.project=? AND w.state='duplicate'"
                    " AND json_extract(e.payload,'$.duplicate_of')=?"
                    " AND e.id=(SELECT max(id) FROM events WHERE project=w.project"
                    " AND work_id=w.id AND command='transition')",
                    (project, work_id),
                ).fetchone():
                    raise LedgerConflict(
                        "Other work is a duplicate of this item; it stays the original"
                    )
            # Departments are registered by the workflow in this same database (dispatch_roles).
            if department is not None and not (
                conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='dispatch_roles'").fetchone()
                and conn.execute("SELECT 1 FROM dispatch_roles WHERE project=? AND role=?", (project, department)).fetchone()
            ):
                raise LedgerConflict("Choose a department registered in this project")
            if (
                work["state"] == "blocked"
                and conn.execute(
                    "SELECT 1 FROM actions WHERE project=? AND work_id=? AND state='open'",
                    (project, work_id),
                ).fetchone()
            ):
                raise LedgerConflict("Assigned blocker is still open")
            if state in ("todo", "done") and work["ever_ready"]:
                raise LedgerConflict(
                    "Previously approved work retains its delivery requirements"
                )
            if state == "todo" and not owner:
                raise LedgerInvalid("Choose an owner for this to-do")
            target_owner = owner or work["owner"]
            conn.execute(
                "UPDATE work SET state=?,version=version+1,owner=?,acceptance=?,approved_by=?,"
                "ever_ready=?,kind=?,updated_at=? WHERE project=? AND id=?",
                (
                    state,
                    target_owner,
                    acceptance,
                    actor if state == "ready" else None,
                    int(state == "ready" or work["ever_ready"]),
                    "todo" if state == "todo" else "request",
                    now,
                    project,
                    work_id,
                ),
            )
            result = _row(conn, "work", project, work_id)
            if state == "todo":
                result["action_id"] = conn.execute(
                    "INSERT INTO actions(project,work_id,kind,owner,body,resume_when,state,version,created_at,updated_at) "
                    "VALUES (?,?,'todo',?,?,'','open',1,?,?)",
                    (project, work_id, target_owner, work["title"], now, now),
                ).lastrowid
            return work_id, result

        return self._command(project, actor, key, "transition", payload, apply)

    def describe_issue(
        self, project, actor, key, work_id, *, shepherd, size, criteria, requirements
    ):
        """Record a coding issue's Shepherd, size, criteria and contributor or hardware
        requirements at intake. A later record replaces the earlier one."""
        _identifier(shepherd, "Shepherd")
        _text(size, "size", limit=64)
        _text(criteria, "criteria")
        _text(requirements, "contributor or hardware requirements")
        payload = dict(
            id=work_id,
            shepherd=shepherd,
            size=size,
            criteria=criteria,
            requirements=requirements,
        )

        def apply(conn, now):
            if _row(conn, "work", project, work_id)["kind"] != "request":
                raise LedgerConflict("Only a request carries issue intake")
            return work_id, payload

        return self._command(project, actor, key, "describe_issue", payload, apply)

    def post_message(
        self, project, actor, key, work_id, body, *, speaker=None, visibility="public"
    ):
        """Record a message on a work item. A relayed message keeps its original speaker."""
        _text(body, "message")
        speaker = _identifier(speaker if speaker is not None else actor, "speaker")
        if visibility not in ("public", "private"):
            raise LedgerInvalid("Use public or private visibility")
        payload = dict(id=work_id, body=body, speaker=speaker, visibility=visibility)

        def apply(conn, now):
            _row(conn, "work", project, work_id)
            message_id = conn.execute(
                "INSERT INTO messages(project,work_id,speaker,visibility,body,actor,created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (project, work_id, speaker, visibility, body, actor, now),
            ).lastrowid
            return work_id, {"message_id": message_id}

        return self._command(project, actor, key, "post_message", payload, apply)

    def attach_artifact(self, project, actor, key, work_id, uri, checksum, *, scope):
        """Link evidence by location and SHA-256. Its bytes stay in authorized storage."""
        _text(uri, "artifact link", limit=2000)
        _text(checksum, "checksum", limit=64)
        _identifier(scope, "artifact scope")
        if len(checksum) != 64 or set(checksum) - set("0123456789abcdef"):
            raise LedgerInvalid("Use a lowercase hex SHA-256 checksum")
        payload = dict(id=work_id, uri=uri, sha256=checksum, scope=scope)

        def apply(conn, now):
            _row(conn, "work", project, work_id)
            link_id = conn.execute(
                "INSERT INTO artifact_links(project,work_id,uri,sha256,scope,actor,created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (project, work_id, uri, checksum, scope, actor, now),
            ).lastrowid
            return work_id, {"artifact_id": link_id}

        return self._command(project, actor, key, "attach_artifact", payload, apply)

    def block(
        self,
        project,
        actor,
        key,
        work_id,
        expected_version,
        resolver,
        next_action,
        resume_when,
        due_at,
    ):
        _identifier(resolver, "resolver")
        _text(next_action, "next action")
        _text(resume_when, "resume condition")
        due_at = _instant(due_at)
        payload = dict(
            id=work_id,
            version=expected_version,
            resolver=resolver,
            next_action=next_action,
            resume_when=resume_when,
            due_at=due_at,
        )

        def apply(conn, now):
            work = _row(conn, "work", project, work_id)
            _expect(work, expected_version)
            if work["kind"] != "request" or work["state"] not in (
                "needs_triage",
                "ready",
            ):
                raise LedgerConflict("Only unclaimed open work can be blocked here")
            action_id = conn.execute(
                "INSERT INTO actions(project,work_id,kind,owner,body,resume_when,due_at,state,version,created_at,updated_at) "
                "VALUES (?,?,'blocker',?,?,?,?,'open',1,?,?)",
                (
                    project,
                    work_id,
                    resolver,
                    next_action,
                    resume_when,
                    due_at,
                    now,
                    now,
                ),
            ).lastrowid
            conn.execute(
                "INSERT INTO outbox(action_id,project,created_at) VALUES (?,?,?)",
                (action_id, project, now),
            )
            conn.execute(
                "UPDATE work SET state='blocked',updated_at=?,version=version+1 WHERE project=? AND id=?",
                (now, project, work_id),
            )
            return work_id, _row(conn, "work", project, work_id) | {
                "action_id": action_id
            }

        return self._command(project, actor, key, "block", payload, apply)

    def capture_request(self, project, actor, key, title, start, target, **more):
        """Capture a request with the roadmap days that its author plans. `more` goes to capture."""
        start, target = _days(start, target)  # wrong days are refused before the request exists
        work = self.capture(project, actor, key, title, **more)
        try:
            self.schedule(project, actor, f"{key}/days", work["id"], 0, start, target)
        except LedgerConflict:
            pass  # the same request came in before, and its days stay
        return work

    def rewrite(self, project, actor, key, work_id, expected_version, detail):
        """Replace the text of a request that is in New requests. A request past New requests keeps its text,
        because its plan and its approval refer to that text."""
        _text(detail, "detail", optional=True)
        payload = dict(id=work_id, version=expected_version, detail=detail)

        def apply(conn, now):
            work = _row(conn, "work", project, work_id)
            if work["kind"] != "request" or work["state"] != "needs_triage":
                raise LedgerConflict("Only a request in New requests takes a new text")
            if work["version"] != expected_version:
                raise LedgerConflict("Record changed; reload before trying again")
            conn.execute("UPDATE work SET detail=?,version=version+1,updated_at=? WHERE project=? AND id=?",
                         (detail, now, project, work_id))
            return work_id, _row(conn, "work", project, work_id)

        return self._command(project, actor, key, "rewrite", payload, apply)

    def schedule(self, project, actor, key, work_id, expected_version, start, target):
        """Set a request's roadmap start and target days, or clear both by passing None for each.

        The days live in their own table with their own version, which is 0 until they are first set. The work row
        is left as it is, so a change of the days does not change the version of the work.
        """
        if (start is None) != (target is None):
            raise LedgerInvalid("Give both a start and a target date, or clear both")
        if start is not None:
            start, target = _days(start, target)
        if type(expected_version) is not int or expected_version < 0:
            raise LedgerInvalid("Invalid expected version")
        payload = dict(id=work_id, version=expected_version, start=start, target=target)

        def apply(conn, now):
            work = _row(conn, "work", project, work_id)
            # Personal to-dos are rebuilt from their own history, which has no roadmap step.
            if work["kind"] != "request":
                raise LedgerConflict("Only requests go on the roadmap")
            dated = conn.execute(
                "SELECT version FROM work_dates WHERE project=? AND work_id=?", (project, work_id)
            ).fetchone()
            if (dated["version"] if dated else 0) != expected_version:
                raise LedgerConflict("Record changed; reload before trying again")
            conn.execute(
                "INSERT INTO work_dates VALUES (?,?,?,?,1) ON CONFLICT(project,work_id) DO UPDATE SET "
                "start_date=excluded.start_date,target_date=excluded.target_date,version=version+1",
                (project, work_id, start, target),
            )
            return work_id, dict(id=work_id, start=start, target=target, version=expected_version + 1)

        return self._command(project, actor, key, "schedule", payload, apply)

    def resolve_action(
        self, project, actor, key, action_id, expected_version, evidence
    ):
        _text(evidence, "completion evidence")
        payload = dict(action=action_id, version=expected_version, evidence=evidence)

        def apply(conn, now):
            action = _row(conn, "actions", project, action_id)
            _expect(action, expected_version)
            # An inferred path overlap only warns, so the steward closes it with evidence like a blocker.
            if action["kind"] not in ("todo", "blocker", "adoption", "exception", "release") and not action["kind"].startswith("path_overlap|"):
                raise LedgerConflict(
                    "Complete this action with its domain evidence and check"
                )
            if action["state"] != "open" or action["owner"] != actor:
                raise LedgerConflict(
                    "Only the assigned owner can complete an open action"
                )
            work_id = action["work_id"]
            conn.execute(
                "UPDATE actions SET state='done',evidence=?,updated_at=?,version=version+1 WHERE id=?",
                (evidence, now, action_id),
            )
            if action["kind"] == "todo":
                conn.execute(
                    "UPDATE work SET state='done',updated_at=?,version=version+1 WHERE project=? AND id=?",
                    (now, project, work_id),
                )
            else:
                conn.execute(
                    "UPDATE outbox SET state='superseded' WHERE action_id=? AND state='pending'",
                    (action_id,),
                )
            return work_id, _row(conn, "actions", project, action_id)

        return self._command(project, actor, key, "resolve_action", payload, apply)
