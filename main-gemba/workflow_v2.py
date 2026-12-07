"""Department sizes, enrolled agents, dependency closure and outbox bookkeeping.

These operations record work. No method starts a provider, calls an external
notification service or restores a legacy instruction.
"""
import base64
from contextlib import closing
from datetime import datetime, timedelta
import json
import sqlite3

from .ledger import Ledger, LedgerConflict, LedgerInvalid, LedgerNotFound, _identifier, _instant, _json, _row, _text, _timestamp

# The content stays on the board and the ping carries none (PRD 175).
NTFY_PING_CONTRACT = "board_recheck+content_free_ping"
NTFY_ATTEMPTS = 3
# PRD 175, back off on confirmed failure: after a refusal the second try waits 5 minutes and the third 15.
# Each wait is a minute short so the 5-minute timer's AccuracySec cannot push a try one run later.
NTFY_RETRY_WAIT = {2: timedelta(minutes=4), 3: timedelta(minutes=14)}


_SCHEMA = """
CREATE TABLE IF NOT EXISTS wf_projects (
 project TEXT PRIMARY KEY, revision INTEGER NOT NULL, steward TEXT NOT NULL, repos TEXT NOT NULL, hosts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dispatch_roles (
 project TEXT NOT NULL, role TEXT NOT NULL, slots INTEGER NOT NULL, PRIMARY KEY(project,role)
);
CREATE TABLE IF NOT EXISTS wf_agents (
 project TEXT NOT NULL, agent TEXT NOT NULL, role TEXT NOT NULL, provider TEXT NOT NULL, account TEXT NOT NULL,
 session TEXT NOT NULL, sponsor TEXT NOT NULL, state TEXT NOT NULL, PRIMARY KEY(project,agent),
 UNIQUE(provider,account,session)
);
CREATE TABLE IF NOT EXISTS wf_children (
 project TEXT NOT NULL, parent INTEGER NOT NULL, child INTEGER NOT NULL, required INTEGER NOT NULL,
 outcome TEXT NOT NULL, state TEXT NOT NULL, revision TEXT, evidence TEXT, disposition TEXT, reopen_mark INTEGER,
 PRIMARY KEY(project,parent,child), FOREIGN KEY(project,parent) REFERENCES work(project,id),
 FOREIGN KEY(project,child) REFERENCES work(project,id)
);
CREATE TABLE IF NOT EXISTS wf_delivery (
 project TEXT NOT NULL, work_id INTEGER NOT NULL, kind TEXT NOT NULL, policy_rev INTEGER NOT NULL,
 repo TEXT NOT NULL, target TEXT NOT NULL, external INTEGER NOT NULL, verifier_role TEXT NOT NULL,
 waivers INTEGER NOT NULL, result TEXT, PRIMARY KEY(project,work_id),
 FOREIGN KEY(project,work_id) REFERENCES work(project,id)
);
CREATE TABLE IF NOT EXISTS wf_invalidations (
 project TEXT NOT NULL, work_id INTEGER NOT NULL, event_id TEXT NOT NULL, action_id INTEGER NOT NULL,
 PRIMARY KEY(project,work_id,event_id), FOREIGN KEY(project,action_id) REFERENCES actions(project,id)
);
CREATE TABLE IF NOT EXISTS wf_observations (
 id INTEGER PRIMARY KEY, project TEXT NOT NULL, work_id INTEGER NOT NULL, observer TEXT NOT NULL,
 observation TEXT NOT NULL, observed_at TEXT NOT NULL, FOREIGN KEY(project,work_id) REFERENCES work(project,id)
);
CREATE TABLE IF NOT EXISTS wf_notices (
 project TEXT NOT NULL, action_id INTEGER NOT NULL, recipient TEXT NOT NULL, channel TEXT NOT NULL,
 status TEXT NOT NULL, receipt TEXT, ack TEXT, last_at TEXT, original_owner TEXT NOT NULL,
 PRIMARY KEY(project,action_id,recipient), FOREIGN KEY(project,action_id) REFERENCES actions(project,id)
)"""


# Columns added after their table was first made. An older board gets each one with this default.
_ADDED_COLUMNS = (
    ("wf_children","reopen_mark","INTEGER"),  # an older child was never reopened
)


def _table(db,name):
    return bool(db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",(name,)).fetchone())


def _identifiers(values,label):
    if not isinstance(values,list) or len(set(values))!=len(values):
        raise LedgerInvalid("Expected unique "+label+".")
    return sorted(_identifier(v,label) for v in values)


def _project(db,project):
    row=db.execute("SELECT * FROM wf_projects WHERE project=?",(project,)).fetchone()
    if not row:
        raise LedgerConflict("Project must be explicitly enrolled.")
    return dict(row) | {"repos":json.loads(row["repos"]),"hosts":json.loads(row["hosts"])}


def _load(db,project,role):
    """The items a department holds: the items of the autopilot's sessions in it."""
    from .autopilot import department_work  # here, not at the top: the autopilot imports this module
    return department_work(db,project,role)


def _proof(db,project,work,event,kind,revision):
    if not _table(db,"recovery_events"):
        raise LedgerConflict("Independent protection is unavailable.")
    row=db.execute("""SELECT * FROM recovery_events WHERE project=? AND event=? AND work=?
                AND state='PROTECTED' AND quarantined=0 AND signed_receipt IS NOT NULL""",
                   (project,event,str(work))).fetchone()
    if not row:
        raise LedgerConflict("The required protected evidence is unavailable.")
    manifest=json.loads(row["manifest"])
    metadata=manifest.get("metadata",{})
    if manifest.get("kind")!=kind or metadata.get("revision")!=revision:
        raise LedgerConflict("Protected evidence belongs to a different operation or revision.")
    return metadata


# A notice in one of these states may already be sent, so a new reservation never reads it as unsent.
_NOTICE_IN_FLIGHT=("reserved","unknown","sent","refused")


def _backup_allowed(db,project,action,recipient,backup_for,unacknowledged_before):
    """Whether a backup of the owner may reserve: the owner's notice failed, or was sent at or before the given time
    and is still unacknowledged."""
    owner=action["owner"]
    if backup_for!=owner or recipient==owner:
        return False
    return bool(db.execute("""SELECT 1 FROM wf_notices WHERE project=? AND action_id=? AND recipient=? AND (status IN ('unknown','suppressed','held','refused')
           OR (status='sent' AND ack IS NULL AND last_at<=?))""",
        (project,action["id"],owner,unacknowledged_before)).fetchone())


def _reserved_status(prior,authorized,conditional):
    """The status a reservation records. An unauthorized reservation of a reserved or claimed notice reads unknown."""
    if prior and prior["status"] in _NOTICE_IN_FLIGHT:
        return "unknown" if prior["status"] in ("reserved","unknown") else prior["status"]
    if not authorized:
        return "suppressed"
    return "reserved" if conditional else "held"


def _ping_status(outcome,receipt,attempt):
    """A refused ping stays reserved for another try until the last attempt; only a sent ping with a receipt reads sent."""
    if outcome=="refused":
        return "refused" if attempt>=NTFY_ATTEMPTS else "reserved"
    if outcome=="sent" and receipt:
        return "sent"
    return "unknown"


def _pings(db,project,work_id,action_id,recipient):
    """How many times the sender has pinged ntfy for this action and recipient."""
    return db.execute("""SELECT count(*) FROM events WHERE project=? AND work_id=? AND command='wf_notice_ping'
        AND json_extract(payload,'$.action')=? AND json_extract(payload,'$.recipient')=?""",
        (project,work_id,action_id,recipient)).fetchone()[0]


def _independent_child_receipt(result,verifier,sponsor,creator,outcome):
    """Whether the QA receipt names this verifier and accepts the outcome, and no author or sponsor checks its own work."""
    return bool(result.get("verifier")==verifier and result.get("verifier_sponsor")==sponsor
                and result.get("author_sponsor") and result["author_sponsor"]!=sponsor
                and verifier!=result.get("author") and verifier!=creator and result.get("accepted") is True
                and result.get("outcome")==outcome)


def _check_parent_settled(db,project,parent):
    """A parent closes only with no open action."""
    if db.execute("SELECT 1 FROM actions WHERE project=? AND work_id=? AND state='open'",(project,parent)).fetchone():
        raise LedgerConflict("Resolve the parent’s open actions before delivery.")


def _child_finished(db,project,child,cfg,revision,now):
    """Whether a child is finished at the integrated revision: accepted with its QA proof, an optional child
    cancelled with a disposition, or waived under a waiver policy that has not expired."""
    if child["revision"]!=revision:
        return False
    if child["state"]=="accepted":
        _proof(db,project,child["child"],child["evidence"],"independent_qa",revision)
        return True
    if child["state"]=="cancelled":
        return not child["required"] and bool(child["disposition"])
    if child["state"]=="waived":
        return bool(cfg["waivers"]) and json.loads(child["disposition"])["expires_at"]>now
    return False


def _check_children_finished(db,project,parent,cfg,revision,now):
    """Refuse delivery of the parent while any of its children is not finished at the integrated revision."""
    for c in db.execute("SELECT * FROM wf_children WHERE project=? AND parent=?",(project,parent)).fetchall():
        if not _child_finished(db,project,c,cfg,revision,now):
            raise LedgerConflict("Child outcome, integrated revision or disposition is incomplete.")


def _check_independent_acceptance(db,project,parent,cfg,outcome,acceptance_event,revision):
    """An enrolled verifier of another sponsor than the author accepted the integrated parent outcome."""
    evidence=_proof(db,project,parent,acceptance_event,"independent_qa",revision)
    v=db.execute("SELECT sponsor,role,state FROM wf_agents WHERE project=? AND agent=?",
                 (project,evidence.get("verifier"))).fetchone()
    if (not v or v["state"]!="enrolled" or v["role"]!=cfg["verifier_role"]
            or evidence.get("verifier_sponsor")!=v["sponsor"] or not evidence.get("author_sponsor")
            or evidence["author_sponsor"]==v["sponsor"] or evidence.get("verifier")==evidence.get("author")
            or evidence.get("accepted") is not True or evidence.get("outcome")!=outcome):
        raise LedgerConflict("The independent receipt does not accept the integrated parent outcome.")


def _check_gate_passed(db,project,parent,revision,manifest):
    """Promote only qualified bytes: the work order's last QA gate passed for this revision and manifest."""
    gate=db.execute("""SELECT payload FROM events WHERE project=? AND work_id=? AND command='qa_gate'
                       ORDER BY id DESC LIMIT 1""",(project,parent)).fetchone()
    readiness=json.loads(gate["payload"])["readiness"] if gate else {}
    condition=readiness.get("condition") or {}
    if (readiness.get("eligible") is not True or condition.get("head")!=revision
            or (condition.get("manifest") or {})!=manifest):
        raise LedgerConflict("The released revision and bytes are not the ones the QA gate last passed.")


# A parent takes children only before its execution starts.
SPLIT_STATES=("needs_triage","parked","ready")


class Workflow:
    def __init__(self,ledger,*,upstream_crypto=None,upstream_signer=None):
        self.upstream_crypto=upstream_crypto
        self.upstream_signer=upstream_signer
        self.ledger=ledger if isinstance(ledger,Ledger) else Ledger(ledger)
        with closing(self.ledger._connect()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            for sql in _SCHEMA.split(";"):
                if sql.strip(): db.execute(sql)
            for table,column,definition in _ADDED_COLUMNS:
                if column not in {c["name"] for c in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def register_project(self,project,actor,key,*,revision,steward,repos,hosts):
        if type(revision) is not int or revision<1:
            raise LedgerInvalid("Project grant needs a positive revision.")
        _identifier(steward,"project steward")
        repos=_identifiers(repos,"repository IDs"); hosts=_identifiers(hosts,"host identities")
        if not repos:
            raise LedgerInvalid("Specify at least one repository.")
        config=dict(revision=revision,steward=steward,repos=repos,hosts=hosts)
        def apply(db,now):
            old=db.execute("SELECT revision FROM wf_projects WHERE project=?",(project,)).fetchone()
            if revision!=(old[0]+1 if old else 1):
                raise LedgerConflict("Project grant changed; review its current revision.")
            db.execute("""INSERT INTO wf_projects VALUES (?,?,?,?,?) ON CONFLICT(project) DO UPDATE SET
                       revision=excluded.revision,steward=excluded.steward,repos=excluded.repos,hosts=excluded.hosts""",
                       (project,revision,steward,_json(repos),_json(hosts)))
            return None,config
        return self.ledger._command(project,actor,key,"wf_enroll_project",config,apply)

    def grant(self,project):
        with closing(self.ledger._connect()) as db:
            return _project(db,project)

    def set_capacity(self,project,actor,key,role,slots):
        _identifier(role,"department role")
        if role=="evaluation":  # V1's held-out evaluation chats; without a department, no ordinary route reaches it
            raise LedgerInvalid("Held-out evaluation work stays sealed outside ordinary departments.")
        if type(slots) is not int or slots<0:
            raise LedgerInvalid("Capacity must be nonnegative.")
        def apply(db,now):
            _project(db,project)
            db.execute("""INSERT INTO dispatch_roles VALUES (?,?,?) ON CONFLICT(project,role)
                       DO UPDATE SET slots=excluded.slots""",(project,role,slots))
            return None,{"role":role,"slots":slots,"occupied":len(_load(db,project,role))}
        return self.ledger._command(project,actor,key,"wf_capacity",dict(role=role,slots=slots),apply)

    def enroll_agent(self,project,actor,key,agent,*,role,provider,account,session,sponsor):
        data=dict(agent=agent,role=role,provider=provider,account=account,session=session,sponsor=sponsor)
        for k,v in data.items(): _identifier(v,k)
        def apply(db,now):
            _project(db,project)
            if not db.execute("SELECT 1 FROM dispatch_roles WHERE project=? AND role=?",(project,role)).fetchone():
                raise LedgerConflict("Register this department first.")
            previous=db.execute("SELECT * FROM wf_agents WHERE project=? AND agent=?",(project,agent)).fetchone()
            if previous and (previous["state"]!="drained" or tuple(previous[k] for k in data)!=tuple(data.values())):
                raise LedgerConflict("Drain and reconcile the existing identity before enrollment.")
            try:
                db.execute("""INSERT INTO wf_agents VALUES (?,?,?,?,?,?,?,'enrolled') ON CONFLICT(project,agent)
                           DO UPDATE SET state='enrolled'""",(project,agent,role,provider,account,session,sponsor))
            except sqlite3.IntegrityError as ex:
                raise LedgerConflict("This provider/account/native session already belongs to an enrollment.") from ex
            return None,data | {"state":"enrolled"}
        return self.ledger._command(project,actor,key,"wf_enroll_agent",data,apply)

    def drain_agent(self,project,actor,key,agent):
        def apply(db,now):
            row=db.execute("SELECT * FROM wf_agents WHERE project=? AND agent=?",(project,agent)).fetchone()
            if not row:
                raise LedgerNotFound("Agent unavailable in this project.")
            db.execute("UPDATE wf_agents SET state='drained' WHERE project=? AND agent=?",(project,agent))
            return None,{"agent":agent,"state":"drained"}
        return self.ledger._command(project,actor,key,"wf_drain",dict(agent=agent),apply)

    def roster(self,project):
        with closing(self.ledger._connect()) as db:
            return [dict(r) for r in db.execute("""SELECT a.agent,a.role,a.provider,a.account,a.session,a.sponsor,a.state,c.slots
              FROM wf_agents a JOIN dispatch_roles c ON c.project=a.project AND c.role=a.role
              WHERE a.project=? ORDER BY a.role,a.agent""",(project,))]

    def delivery(self,project,work_id):
        """The delivery plan and child outcomes of one work item, the parents it is a child of, and the steward who decides closure."""
        with closing(self.ledger._connect()) as db:
            plan=db.execute("SELECT * FROM wf_delivery WHERE project=? AND work_id=?",(project,work_id)).fetchone()
            children=db.execute("SELECT * FROM wf_children WHERE project=? AND parent=? ORDER BY child",(project,work_id)).fetchall()
            parents=[r[0] for r in db.execute("SELECT parent FROM wf_children WHERE project=? AND child=? ORDER BY parent",(project,work_id))]
            grant=db.execute("SELECT steward FROM wf_projects WHERE project=?",(project,)).fetchone()
            observations=[dict(r) for r in db.execute("""SELECT observer,observation,observed_at FROM wf_observations
                          WHERE project=? AND work_id=? ORDER BY id""",(project,work_id))]
        if plan:
            plan=dict(plan)
            plan["result"]=json.loads(plan["result"]) if plan["result"] else None
        children=[dict(c) for c in children]
        for c in children:
            c["disposition"]=json.loads(c["disposition"]) if c["disposition"] else None
        return dict(plan=plan,children=children,parents=parents,steward=grant["steward"] if grant else None,
                    observations=observations)

    def observe_delivery(self,project,actor,key,parent,*,observation):
        """Delivery returns a receipt and an observation: record what was seen after the parent was delivered (PRD line 72)."""
        _text(observation,"observation")
        def apply(db,now):
            row=db.execute("SELECT result FROM wf_delivery WHERE project=? AND work_id=?",(project,parent)).fetchone()
            if not row or not row["result"]:
                raise LedgerConflict("Record an observation once the parent is delivered.")
            db.execute("INSERT INTO wf_observations(project,work_id,observer,observation,observed_at) VALUES (?,?,?,?,?)",
                       (project,parent,actor,observation,now))
            return parent,{"work":parent,"observation":observation}
        return self.ledger._command(project,actor,key,"wf_observe_delivery",dict(parent=parent,observation=observation),apply)

    def plan_delivery(self,project,actor,key,work_id,*,kind,verifier_role,repo="",target="",external=True,waivers=False):
        if kind not in ("software","service") or type(external) is not bool or type(waivers) is not bool:
            raise LedgerInvalid("Delivery needs a defined authority and acceptance policy.")
        _identifier(verifier_role,"independent verifier role")
        data=dict(kind=kind,repo=repo,target=target,external=external,waivers=waivers,verifier_role=verifier_role)
        def apply(db,now):
            grants=_project(db,project)
            w=_row(db,"work",project,work_id)
            if w["kind"]!="request" or w["state"] not in ("needs_triage","ready","parked"):
                raise LedgerConflict("Set delivery criteria before execution.")
            if kind=="software" and (repo not in grants["repos"] or not target or not external):
                raise LedgerConflict("Software delivery requires an enrolled repository and authoritative receipt.")
            if db.execute("SELECT 1 FROM wf_delivery WHERE project=? AND work_id=?",(project,work_id)).fetchone():
                raise LedgerConflict("Delivery scope is already recorded; replan using a new approved work item.")
            db.execute("INSERT INTO wf_delivery VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                       (project,work_id,kind,grants["revision"],repo,target,int(external),verifier_role,int(waivers)))
            return work_id,data
        return self.ledger._command(project,actor,key,"wf_delivery_plan",dict(work=work_id,**data),apply)

    def add_child(self,project,actor,key,parent,child,*,required,outcome):
        if type(required) is not bool: raise LedgerInvalid("Mark the child required or optional.")
        _text(outcome,"child outcome")
        def apply(db,now):
            p=_row(db,"work",project,parent)
            c=_row(db,"work",project,child)
            if p["state"] not in SPLIT_STATES or c["kind"]!="request":
                raise LedgerConflict("Child scope must be established before execution.")
            cycle=db.execute("""WITH RECURSIVE descendants(id) AS (
                SELECT ? UNION SELECT c.child FROM wf_children c JOIN descendants d ON c.parent=d.id WHERE c.project=?
            ) SELECT 1 FROM descendants WHERE id=?""",(child,project,parent)).fetchone()
            if cycle: raise LedgerConflict("This child link would introduce a cycle.")
            if db.execute("SELECT 1 FROM wf_children WHERE project=? AND parent=? AND child=?",(project,parent,child)).fetchone():
                raise LedgerConflict("This child is already part of the parent plan.")
            db.execute("INSERT INTO wf_children VALUES (?,?,?,?,?,'pending',NULL,NULL,NULL,NULL)",
                       (project,parent,child,int(required),outcome))
            return parent,{"parent":parent,"child":child,"required":required,"outcome":outcome}
        return self.ledger._command(project,actor,key,"wf_add_child",dict(parent=parent,child=child,required=required,outcome=outcome),apply)

    def accept_child(self,project,actor,key,parent,child,*,revision,evidence):
        def apply(db,now):
            config=db.execute("SELECT * FROM wf_delivery WHERE project=? AND work_id=?",(project,parent)).fetchone()
            rel=db.execute("SELECT * FROM wf_children WHERE project=? AND parent=? AND child=?",(project,parent,child)).fetchone()
            if not config or not rel or config["result"]:
                raise LedgerConflict("Child or acceptance policy is unavailable.")
            child_work=_row(db,"work",project,child)
            a=db.execute("SELECT * FROM wf_agents WHERE project=? AND agent=? AND state='enrolled'",(project,actor)).fetchone()
            if not a or a["role"]!=config["verifier_role"]:
                raise LedgerConflict("A qualified independent verifier must accept the child.")
            result=_proof(db,project,child,evidence,"independent_qa",revision)
            if not _independent_child_receipt(result,actor,a["sponsor"],child_work["creator"],rel["outcome"]):
                raise LedgerConflict("The acceptance receipt is not independently attributable to this outcome.")
            recorded=db.execute("SELECT rowid FROM recovery_events WHERE project=? AND event=?",(project,evidence)).fetchone()[0]
            if rel["reopen_mark"] is not None and recorded<=rel["reopen_mark"]:
                raise LedgerConflict("A reopened child needs acceptance evidence recorded after the reopen.")
            db.execute("UPDATE wf_children SET state='accepted',revision=?,evidence=?,disposition=NULL WHERE project=? AND parent=? AND child=?",
                       (revision,evidence,project,parent,child))
            return parent,{"child":child,"state":"accepted","revision":revision}
        return self.ledger._command(project,actor,key,"wf_accept_child",dict(parent=parent,child=child,revision=revision,evidence=evidence),apply)

    def dispose_child(self,project,actor,key,parent,child,*,revision,reason,scope,expires_at=None):
        _text(reason,"disposition"); _text(scope,"disposition scope")
        expiry=_instant(expires_at) if expires_at else None
        def apply(db,now):
            p=_project(db,project)
            c=db.execute("SELECT * FROM wf_children WHERE project=? AND parent=? AND child=?",(project,parent,child)).fetchone()
            policy=db.execute("SELECT * FROM wf_delivery WHERE project=? AND work_id=?",(project,parent)).fetchone()
            if not c or not policy or policy["result"] or actor!=p["steward"]:
                raise LedgerConflict("Only the enrolled steward can dispose of unfinished child work.")
            if c["required"] and (not policy["waivers"] or not expiry or expiry<=now):
                raise LedgerConflict("This required child cannot be waived under its recorded policy.")
            disposition=dict(issuer=actor,scope=scope,reason=reason,revision=revision,issued_at=now,expires_at=expiry)
            state="waived" if c["required"] else "cancelled"
            db.execute("UPDATE wf_children SET state=?,revision=?,evidence=NULL,disposition=? WHERE project=? AND parent=? AND child=?",
                       (state,revision,_json(disposition),project,parent,child))
            return parent,{"child":child,"state":state,"disposition":disposition}
        return self.ledger._command(project,actor,key,"wf_dispose_child",dict(parent=parent,child=child,revision=revision,
                                                                            reason=reason,scope=scope,expiry=expiry),apply)

    def reopen_child(self,project,actor,key,parent,child,*,reason):
        """A later failure of an accepted child before delivery reopens it; the parent cannot close until it is accepted again."""
        _text(reason,"reason to reopen")
        def apply(db,now):
            p=_project(db,project)
            c=db.execute("SELECT * FROM wf_children WHERE project=? AND parent=? AND child=?",(project,parent,child)).fetchone()
            policy=db.execute("SELECT result FROM wf_delivery WHERE project=? AND work_id=?",(project,parent)).fetchone()
            if not c or c["state"]!="accepted" or not policy or policy["result"] or actor!=p["steward"]:
                raise LedgerConflict("Only the steward can reopen an accepted child before delivery.")
            # The newest protected evidence at the reopen. Evidence rows are only added, so rowid orders them.
            mark=db.execute("SELECT max(rowid) FROM recovery_events").fetchone()[0]
            db.execute("UPDATE wf_children SET state='pending',revision=NULL,evidence=NULL,disposition=?,reopen_mark=? WHERE project=? AND parent=? AND child=?",
                       (_json(dict(issuer=actor,reason=reason,reopened_at=now)),mark,project,parent,child))
            return parent,{"child":child,"state":"pending","reason":reason}
        return self.ledger._command(project,actor,key,"wf_reopen_child",dict(parent=parent,child=child,reason=reason),apply)

    def close_parent(self,project,actor,key,parent,*,revision,acceptance_event,delivery_event=None):
        _identifier(revision,"integrated revision")
        _identifier(acceptance_event,"accepted integrated outcome")
        def apply(db,now):
            p=_project(db,project)
            w=_row(db,"work",project,parent)
            cfg=db.execute("SELECT * FROM wf_delivery WHERE project=? AND work_id=?",(project,parent)).fetchone()
            if not cfg or cfg["result"] or actor!=p["steward"] or cfg["policy_rev"]!=p["revision"]:
                raise LedgerConflict("Current steward and unchanged approved enrollment are required.")
            if w["kind"]!="request" or not w["ever_ready"] or not w["acceptance"]:
                raise LedgerConflict("The parent has no approved acceptance rule.")
            _check_parent_settled(db,project,parent)
            _check_children_finished(db,project,parent,cfg,revision,now)
            _check_independent_acceptance(db,project,parent,cfg,w["acceptance"],acceptance_event,revision)
            if cfg["external"]:
                self._check_external_delivery(db,project,parent,cfg,revision,delivery_event)
            result=dict(revision=revision,independent=acceptance_event,delivery=delivery_event,decision_owner=actor)
            db.execute("UPDATE wf_delivery SET result=? WHERE project=? AND work_id=?",(_json(result),project,parent))
            db.execute("UPDATE work SET state='done',version=version+1,updated_at=? WHERE project=? AND id=?",(now,project,parent))
            return parent,result
        return self.ledger._command(project,actor,key,"wf_close_parent",dict(parent=parent,revision=revision,
                                                                            accepted=acceptance_event,delivery=delivery_event),apply)

    def _verified_upstream(self,encoded,error):
        """The upstream receipt that the configured signer signed. A bad signature is a conflict with the given error."""
        try:
            signed=base64.b64decode(encoded,validate=True)
            return self.upstream_crypto.verify(signed,self.upstream_signer)
        except (ValueError,TypeError) as err:
            raise LedgerConflict(error) from err

    def _check_external_delivery(self,db,project,parent,cfg,revision,delivery_event):
        """The protected receipt of the actual downstream delivery; a software delivery also needs a signed release."""
        if not delivery_event: raise LedgerConflict("The actual downstream delivery receipt is missing.")
        delivery=_proof(db,project,parent,delivery_event,"external_delivery",revision)
        if delivery.get("delivered") is not True or not delivery.get("upstream_receipt"):
            raise LedgerConflict("Upstream delivery is unconfirmed.")
        if cfg["kind"]=="software":
            self._check_software_release(db,project,parent,cfg,revision,delivery)

    def _check_software_release(self,db,project,parent,cfg,revision,delivery):
        """A trusted upstream signature binds the approved destination and the bytes the QA gate last passed."""
        if (delivery.get("repo"),delivery.get("target"))!=(cfg["repo"],cfg["target"]):
            raise LedgerConflict("Receipt belongs to another upstream destination.")
        if (not self.upstream_crypto or not self.upstream_signer or not delivery.get("atomic_policy_receipt")
                or delivery.get("upstream_approved") is not True):
            raise LedgerConflict("A configured trusted upstream release signature is required.")
        receipt=self._verified_upstream(delivery["atomic_policy_receipt"],"Invalid upstream release signature.")
        expected={"kind":"gemba_upstream_delivery_v1","project":project,"work":parent,"repo":cfg["repo"],
                  "target":cfg["target"],"revision":revision,"manifest":delivery.get("manifest",{}),
                  "upstream_receipt":delivery["upstream_receipt"],"conditional":True}
        if receipt!=expected:
            raise LedgerConflict("Signed external receipt does not bind the approved destination and bytes.")
        _check_gate_passed(db,project,parent,revision,receipt["manifest"])

    def invalidate_delivery(self,project,actor,key,parent,*,revision,event,owner,next_check):
        """Preserve the successful delivery; open a distinct action for an authenticated later failure."""
        _identifier(owner,"remediation owner"); _identifier(event,"invalidation event")
        next_check=_instant(next_check)
        def apply(db,now):
            if actor!=_project(db,project)["steward"] or next_check<=now:
                raise LedgerConflict("The steward must assign an owner and future recheck.")
            row=db.execute("SELECT * FROM wf_delivery WHERE project=? AND work_id=?",(project,parent)).fetchone()
            previous=json.loads(row["result"]) if row and row["result"] else {}
            if not row or not previous.get("delivery") or previous.get("revision")!=revision:
                raise LedgerConflict("No matching external delivery was accepted.")
            facts=self._signed_invalidation(db,project,parent,row,revision,event,previous["delivery"])
            old=db.execute("SELECT action_id FROM wf_invalidations WHERE project=? AND work_id=? AND event_id=?",
                           (project,parent,facts["source_id"])).fetchone()
            if old: return parent,{"action_id":old[0],"historical_delivery":previous["delivery"]}
            # The follow-up names the original delivery receipt it reopens (PRD line 225).
            body=f"{facts['reason']} · original delivery receipt {previous['delivery']}"
            aid=db.execute("""INSERT INTO actions(project,work_id,kind,owner,body,resume_when,due_at,state,version,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,'open',1,?,?)""",(project,parent,"wf_invalidation",owner,body,
                "Verify remediation against current upstream evidence.",next_check,now,now)).lastrowid
            db.execute("INSERT INTO outbox(action_id,project,created_at) VALUES (?,?,?)",(aid,project,now))
            db.execute("INSERT INTO wf_invalidations VALUES (?,?,?,?)",(project,parent,facts["source_id"],aid))
            return parent,{"action_id":aid,"historical_delivery":previous["delivery"]}
        return self.ledger._command(project,actor,key,"wf_invalidate",dict(work=parent,revision=revision,event=event,
                                                                          owner=owner,next_check=next_check),apply)

    def _signed_invalidation(self,db,project,parent,delivery,revision,event,delivery_event):
        """The protected facts of an invalidation that the upstream source signed for this exact delivery."""
        facts=_proof(db,project,parent,event,"upstream_invalidation",revision)
        if not self.upstream_crypto or not self.upstream_signer or not facts.get("signed_source_receipt"):
            raise LedgerConflict("Require an authenticated source invalidation.")
        receipt=self._verified_upstream(facts["signed_source_receipt"],"Invalid invalidation signature.")
        if not facts.get("reason") or not facts.get("source_id") or receipt!={
                "kind":"gemba_upstream_invalidation_v1","project":project,"work":parent,"repo":delivery["repo"],
                "target":delivery["target"],"revision":revision,"delivery_event":delivery_event,
                "reason":facts["reason"],"source_id":facts["source_id"]}:
            raise LedgerConflict("Invalidation does not name this delivery.")
        return facts

    def resolve_invalidation(self,project,actor,key,action_id,*,event):
        """Require protected, independently signed upstream recovery for this exact invalidation."""
        def apply(db,now):
            a=_row(db,"actions",project,action_id)
            i=db.execute("""SELECT i.event_id,d.result,d.repo,d.target FROM wf_invalidations i JOIN wf_delivery d
                         ON i.project=d.project AND i.work_id=d.work_id WHERE i.project=? AND i.action_id=?""",
                         (project,action_id)).fetchone()
            if not i or a["state"]!="open" or actor!=a["owner"] or not self.upstream_crypto or not self.upstream_signer:
                raise LedgerConflict("Only the assigned owner can verify this recovery.")
            prior=json.loads(i["result"])
            facts=_proof(db,project,a["work_id"],event,"upstream_recovery",prior["revision"])
            try:
                receipt=self.upstream_crypto.verify(base64.b64decode(facts["signed_source_receipt"],validate=True),self.upstream_signer)
            except (KeyError,ValueError,TypeError) as err:
                raise LedgerConflict("Invalid recovery signature.") from err
            if receipt!={"kind":"gemba_upstream_recovery_v1","project":project,"work":a["work_id"],"repo":i["repo"],
                         "target":i["target"],"revision":prior["revision"],"invalidation":i["event_id"],
                         "upstream_receipt":facts.get("upstream_receipt")} or not facts.get("upstream_receipt"):
                raise LedgerConflict("Verified recovery does not match the current invalidation.")
            db.execute("UPDATE actions SET state='done',evidence=?,version=version+1,updated_at=? WHERE project=? AND id=?",
                       (event,now,project,action_id))
            db.execute("UPDATE outbox SET state='superseded' WHERE project=? AND action_id=? AND state='pending'",
                       (project,action_id))
            return a["work_id"],{"action_id":action_id,"state":"done","event":event}
        return self.ledger._command(project,actor,key,"wf_verify_recovery",dict(action=action_id,event=event),apply)

    def notice_status(self,project,action_id=None):
        with closing(self.ledger._connect()) as db:
            sql="SELECT * FROM wf_notices WHERE project=?"
            params=[project]
            if action_id is not None: sql+=" AND action_id=?"; params.append(action_id)
            notices=[dict(row) for row in db.execute(sql+" ORDER BY action_id,recipient",params)]
            for n in notices:  # The board shows how many tries ntfy has had
                n["attempts"]=_pings(db,project,_row(db,"actions",project,n["action_id"])["work_id"],n["action_id"],n["recipient"])
            return notices

    def backup_offers(self,project,recipient):
        """Open actions whose notice was offered to this recipient as the owner's backup. Ownership does not move (PRD 175)."""
        with closing(self.ledger._connect()) as db:
            return {r[0] for r in db.execute("""SELECT n.action_id FROM wf_notices n JOIN actions a ON a.project=n.project
                AND a.id=n.action_id WHERE n.project=? AND n.recipient=? AND n.recipient!=a.owner AND a.state='open'
                AND n.status NOT IN ('held','suppressed')""",(project,recipient))}

    def reserve_notice(self,project,actor,key,action_id,*,recipient,channel,authorize,conditional=False,backup_for=None,
                       unacknowledged_before=None):
        """Only a destination with conditional delivery may reserve. The caller must enforce that condition again at send.
        A backup may reserve when the owner's notice failed, or was sent at or before unacknowledged_before and
        is still unacknowledged."""
        for value,label in ((recipient,"recipient"),(channel,"authorized channel")): _identifier(value,label)
        if type(conditional) is not bool: raise LedgerInvalid("Destination assurance must be explicit.")
        args=dict(action=action_id,recipient=recipient,channel=channel,conditional=conditional,backup_for=backup_for)
        def apply(db,now):
            a=_row(db,"actions",project,action_id)
            _row(db,"work",project,a["work_id"])
            prior=db.execute("SELECT * FROM wf_notices WHERE project=? AND action_id=? AND recipient=?",
                             (project,action_id,recipient)).fetchone()
            permitted=bool(authorize and authorize(recipient,project,a["work_id"],action_id,channel))
            backup_allowed=_backup_allowed(db,project,a,recipient,backup_for,unacknowledged_before)
            authorized=(a["state"]=="open" and (a["owner"]==recipient or backup_allowed) and permitted)
            if prior and prior["status"] in _NOTICE_IN_FLIGHT and authorized:
                return a["work_id"],{"action_id":action_id,"status":prior["status"],"eligible_to_send":False}
            status=_reserved_status(prior,authorized,conditional)
            if backup_allowed and db.execute("""SELECT 1 FROM wf_notices WHERE project=? AND action_id=? AND
                    recipient NOT IN (?,?) AND status IN ('reserved','unknown','sent')""",
                    (project,action_id,recipient,a["owner"])).fetchone():
                status="held"
            db.execute("""INSERT INTO wf_notices VALUES (?,?,?,?,?,NULL,NULL,?,?) ON CONFLICT(project,action_id,recipient)
                DO UPDATE SET status=excluded.status,channel=excluded.channel,last_at=excluded.last_at""",
                (project,action_id,recipient,channel,status,now,a["owner"]))
            # A prior send may no longer be retractable. Never mark it unsent.
            return a["work_id"],{"action_id":action_id,"status":status,"eligible_to_send":False}
        return self.ledger._command(project,actor,key,"wf_notice_reserve",args,apply)

    def ping_notice(self,project,action_id,recipient,*,run,authorize,destination):
        """Recheck the board, claim one attempt, ping a content-free destination and record what it answered.
        This weaker contract has no protected receipt: a 200 with a message ID reads sent, never delivered."""
        if not destination or getattr(destination,"contract",None)!=NTFY_PING_CONTRACT or not authorize:
            raise LedgerConflict("A content-free ping destination is required.")
        with closing(self.ledger._connect()) as db:
            a=_row(db,"actions",project,action_id)
            n=db.execute("SELECT status,last_at FROM wf_notices WHERE project=? AND action_id=? AND recipient=? AND channel=?",
                         (project,action_id,recipient,destination.channel)).fetchone()
            if not n or n["status"]!="reserved":
                return {"action_id":action_id,"status":n["status"] if n else None}
            attempt=1+_pings(db,project,a["work_id"],action_id,recipient)
            wait=NTFY_RETRY_WAIT.get(attempt)
            if wait and datetime.fromisoformat(_timestamp())<datetime.fromisoformat(n["last_at"])+wait:
                return {"action_id":action_id,"status":"reserved","backing_off":True}
        def claim(db,now):
            # Recheck the action, the notice and the recipient's access inside the transaction that claims this attempt.
            current=_row(db,"actions",project,action_id)
            notice=db.execute("SELECT status,original_owner,channel FROM wf_notices WHERE project=? AND action_id=? AND recipient=?",
                              (project,action_id,recipient)).fetchone()
            if not (notice and notice["status"]=="reserved" and notice["channel"]==destination.channel and
                    current["state"]=="open" and current["owner"]==notice["original_owner"] and
                    authorize(recipient,project,current["work_id"],action_id,notice["channel"])):
                raise LedgerNotFound("Notice unavailable to this recipient.")
            # Claimed reads unknown, so a crash before the outcome is recorded never sends twice.
            db.execute("UPDATE wf_notices SET status='unknown',last_at=? WHERE project=? AND action_id=? AND recipient=?",
                       (now,project,action_id,recipient))
            return current["work_id"],{"action_id":action_id,"attempt":attempt}
        key=f"notice-ping/{action_id}/{recipient}/{attempt}"
        # The run ID makes a second runner's claim of the same attempt conflict instead of replaying the first claim.
        self.ledger._command(project,"notice-sender",key,"wf_notice_ping",
                             dict(action=action_id,recipient=recipient,attempt=attempt,run=run),claim)
        outcome,receipt=destination.ping()
        def settle(db,now):
            status=_ping_status(outcome,receipt,attempt)
            db.execute("UPDATE wf_notices SET status=?,receipt=?,last_at=? WHERE project=? AND action_id=? AND recipient=?",
                       (status,receipt,now,project,action_id,recipient))
            if status!="reserved":
                db.execute("UPDATE outbox SET state=? WHERE project=? AND action_id=?",(status,project,action_id))
            return a["work_id"],{"action_id":action_id,"attempt":attempt,"status":status,"receipt":receipt}
        return self.ledger._command(project,"notice-sender",key+"/outcome","wf_notice_ping_outcome",
                                    dict(action=action_id,recipient=recipient,attempt=attempt,outcome=outcome,receipt=receipt),settle)

    def acknowledge(self,project,actor,key,action_id,*,authorize):
        def apply(db,now):
            a=_row(db,"actions",project,action_id)
            n=db.execute("SELECT * FROM wf_notices WHERE project=? AND action_id=? AND recipient=?",
                         (project,action_id,actor)).fetchone()
            if not n or not authorize or not authorize(actor,project,a["work_id"],action_id,n["channel"]):
                raise LedgerNotFound("Notice unavailable to this recipient.")
            db.execute("UPDATE wf_notices SET ack=coalesce(ack,?) WHERE project=? AND action_id=? AND recipient=?",
                       (now,project,action_id,actor))
            return a["work_id"],{"action_id":action_id,"acknowledged":True,"owner":a["owner"],"delivery":n["status"]}
        return self.ledger._command(project,actor,key,"wf_notice_ack",dict(action=action_id),apply)

    def floor(self,project):
        """Per department: held WIP against its limit, and its backlog."""
        with closing(self.ledger._connect()) as db:
            floor=[]
            for department in db.execute("SELECT role,slots FROM dispatch_roles WHERE project=? ORDER BY role",(project,)).fetchall():
                role=department["role"]
                # Requests that triage routed to this department's backlog, by the department named in their latest move.
                backlog=[r[0] for r in db.execute("""SELECT w.id FROM work w JOIN events e ON e.project=w.project AND e.work_id=w.id
                    WHERE w.project=? AND w.state='backlog' AND json_extract(e.payload,'$.department')=?
                    AND e.id=(SELECT max(id) FROM events WHERE project=w.project AND work_id=w.id AND command='transition')
                    ORDER BY w.id""",(project,role))]
                floor.append(dict(role=role,slots=department["slots"],active=len(_load(db,project,role)),backlog=backlog))
            return floor
