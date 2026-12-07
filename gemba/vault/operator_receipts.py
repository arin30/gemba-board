"""Independently protect operator intents and exact committed records before acknowledging a browser write."""
from contextlib import closing, nullcontext
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import time

from gemba.work import fence
from gemba.work.ledger import PLAN_FIELDS
from gemba.work.protection import GPG, Held, Journal, Policy, ProtectionError

# The same field contracts apply at the browser and at the durable custody boundary.
_RECEIPT_ROUTES = {
    r"/work": "kind title detail start target",
    r"/work/upstream": "kind link title detail start target",
    r"/work/[0-9]+/personal": "version title detail operation",
    r"/work/[0-9]+/session": "kind body",
    r"/api/factory/talk": "body",
    r"/api/factory/talk/clear": "",
    r"/operations/autopilot": "enabled max_sessions branch plan",
    r"/operations/models/key": "",  # the key of Artificial Analysis must not be in a receipt
    r"/operations/keys/sonar": "expires",  # the Sonar key must not be in a receipt
    r"/operations/models/scores": "plan small_build build large_build review "
                                  "plan_cost small_build_cost build_cost large_build_cost review_cost",
    r"/work/[0-9]+/triage": "version state owner reason acceptance duplicate_of department plan_from " + " ".join(
        "plan_" + field for field in PLAN_FIELDS),
    r"/work/[0-9]+/issue": "shepherd size criteria requirements",
    r"/work/[0-9]+/block": "version resolver next_action resume_when due",
    r"/api/work/[0-9]+/schedule": "version start target operation",
    r"/work/[0-9]+/linked": "title detail",
    r"/work/[0-9]+/exception": "kind note",
    r"/work/[0-9]+/messages": "body",
    r"/work/[0-9]+/artifacts": "uri sha256 scope",
    r"/work/[0-9]+/delivery": "kind verifier_role repo target external waivers",
    r"/work/[0-9]+/children": "child required outcome",
    r"/work/[0-9]+/children/[0-9]+/accept": "revision evidence",
    r"/work/[0-9]+/children/[0-9]+/dispose": "revision reason scope expires_at",
    r"/work/[0-9]+/children/[0-9]+/reopen": "reason",
    r"/work/[0-9]+/close": "revision acceptance_event delivery_event",
    r"/work/[0-9]+/invalidate": "revision event owner next_check",
    r"/work/[0-9]+/observations": "observation",
    r"/work/[0-9]+/actions/[0-9]+/recovery": "event",
    r"/work/[0-9]+/qa-gate": "",
    r"/work/[0-9]+/actions/[0-9]+/complete": "version evidence",
    r"/work/[0-9]+/actions/[0-9]+/acknowledge": "",
    r"/work/[0-9]+/actions/[0-9]+/proposal": "version work_version decision",
    r"/operations/usage-ceiling": "percent warning",
    r"/operations/limits": "review_rounds merge_tries merge_stop no_check_minutes department_short_minutes "
                           "department_idle_hours size_declined_days qa_agent",
    r"/operations/nodes/add": "name target port",
    r"/operations/nodes/remove": "name",
    r"/operations/nodes/test": "name",
    r"/operations/escalation": "route",
    r"/operations/notices": "backup ack_minutes",
    r"/operations/notices/set": "account server topic",  # never the token
    r"/operations/notices/remove": "account",
    r"/operations/department": "role slots",
    r"/operations/drain": "agent confirm",
}

def operator_fields(path):
    if isinstance(path, str):
        for pattern, names in _RECEIPT_ROUTES.items():
            if re.fullmatch(pattern, path):
                return frozenset(names.split())
    raise Held("No protected contract for this operator action")


def _encoded(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode()

def _sha(value):
    return hashlib.sha256(value).hexdigest()

def _trusted(path,max_bytes):
    p=Path(path)
    if not p.is_absolute() or p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to('/etc/gemba-v2'):
        raise Held("Recovery enrollment must be system-managed")
    for f in [p,*p.parents]:
        st=f.stat()
        if st.st_uid!=0 or st.st_mode&0o022:raise Held("Untrusted recovery enrollment path")
    with p.open("rb") as handle:
        data=handle.read(max_bytes+1)
    if len(data)>max_bytes:raise Held("Recovery enrollment exceeds its size limit")
    return data

class OperatorReceipts:
    def __init__(self,root,ledger,policy,crypto,send,projects,expires,check_authority=None):
        self.ledger=ledger
        self.journal=Journal(Path(root)/"operator-journal")
        self.policy,self.crypto,self.send=policy,crypto,send
        self.projects=frozenset(projects)
        self.expires=expires
        self.check_authority=check_authority or (lambda db=None: None)

    @staticmethod
    def registration(root,ledger,path):
        raw_config=_trusted(path,131072)
        config=json.loads(raw_config)
        crypto=GPG(config["verification_keyring"])
        receipt=_trusted(config["signed_enrollment"],262144)
        registered=crypto.verify(receipt,config["recovery_approver"])
        if (registered.get("kind")!="approved-operator-custody/v2" or
            not isinstance(registered.get("g1_evidence"),str) or not re.fullmatch("[a-f0-9]{64}", registered["g1_evidence"]) or
            registered.get("verified_restore") is not True or registered.get("second_custodian_verified") is not True or
            type(registered.get("expires")) is not int or registered["expires"]<=time.time()):
            raise Held("Workspace recovery registration is incomplete or expired")
        if (registered.get("board") != ledger.installation or type(registered.get("epoch")) is not int or registered["epoch"]<1
                or type(registered.get("generation")) is not int or registered["generation"]<1
                or not isinstance(registered.get("witness"),str) or not registered["witness"]
                or not isinstance(registered.get("primary"),str) or not registered["primary"]
                or Path(root).resolve()/"work.sqlite" != ledger.path.resolve(strict=True)):
            raise Held("Commission custody for this board, epoch, generation and witness")
        policy=Policy(registered["vault"],registered["receipt_signer"],tuple(registered["recipients"]))
        host=registered["ssh_endpoint"]
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*",host):
            raise Held("Invalid vault endpoint")
        if not isinstance(registered.get("projects"),list) or not registered["projects"] or not all(isinstance(p,str) and p for p in registered["projects"]):
            raise Held("Explicit recovery project grants required")
        return raw_config,config,receipt,registered,crypto,policy

    @staticmethod
    def verify_witness(db,ledger,registered):
        authority=db.execute("SELECT installation,generation,mode FROM authority WHERE singleton=1").fetchone()
        if not authority or tuple(authority)!=(registered["board"],registered["generation"],"board"):
            raise Held("Custody enrollment belongs to another board generation")
        client,_=fence.check(db,ledger,required=True,remote=True)
        if not client.remote or client.identity!={"board":registered["board"],"epoch":registered["epoch"],
                                                   "witness":registered["witness"]}:
            raise Held("Recovery witness or authority epoch changed")

    @staticmethod
    def vault_keys(config,registered):
        material=(_trusted(config["ssh_host_keys"],65536),_trusted(config["ssh_identity"],65536))
        if tuple(map(_sha,material))!=(registered["host_keys_sha256"],registered["sender_key_sha256"]):
            raise Held("Restore the enrolled vault connection")
        return material

    @classmethod
    def from_config(cls,root,ledger,path):
        raw_config,config,receipt,registered,crypto,policy=cls.registration(root,ledger,path)
        host=registered["ssh_endpoint"]
        def current(db=None):
            # A cached protection receipt or a late network response must obey the current installation too.
            from gemba.vault.root_files import check_runtime
            try:
                if (_trusted(path,131072)!=raw_config or _trusted(config["signed_enrollment"],262144)!=receipt
                        or registered["expires"]<=time.time()):
                    raise Held("Recovery enrollment changed or expired")
                crypto.verify(receipt,config["recovery_approver"])
                check_runtime({"board_env":"/etc/gemba-v2/board.env","primary":registered["primary"],
                               "data_root":str(ledger.path.resolve(strict=True).parent),"receipts":str(path)})
                with (closing(ledger._connect()) if db is None else nullcontext(db)) as conn:
                    cls.verify_witness(conn,ledger,registered)
            except (OSError,ValueError,KeyError,TypeError,sqlite3.Error) as exc:
                raise Held("Independent custody cannot verify this active installation") from exc
        current()
        def send(bundle):
            current()
            material=cls.vault_keys(config,registered)
            if registered["expires"]<=time.time():raise Held("Recovery approval expired")
            with tempfile.TemporaryDirectory() as d:
                known=Path(d)/"known"; key=Path(d)/"identity"
                for dest,raw in zip((known,key),material):
                    dest.touch(mode=0o600);dest.write_bytes(raw)
                cmd=["ssh","-F","/dev/null","-T","-o","BatchMode=yes","-o","IdentitiesOnly=yes","-o","IdentityAgent=none",
                     "-o","StrictHostKeyChecking=yes","-o",f"UserKnownHostsFile={known}","-o","GlobalKnownHostsFile=/dev/null",
                     "-o","ConnectTimeout=8","-i",str(key),host,"gemba-store-operator-event"]
                try:
                    with bundle.open("rb") as f, tempfile.TemporaryFile() as out:
                        result=subprocess.run(cmd,stdin=f,stdout=out,stderr=subprocess.DEVNULL,timeout=55)
                        if result.returncode or out.tell()>262144:raise Held("Independent storage has not acknowledged this record")
                        current()
                        out.seek(0);return out.read()
                except (OSError,subprocess.TimeoutExpired) as exc:
                    raise Held("Independent storage unavailable") from exc
        return cls(root,ledger,policy,crypto,send,registered["projects"],registered["expires"],current)

    def _identity(self,project,actor,key):
        if project not in self.projects or time.time()>=self.expires:
            raise Held("No current independent protection grant for this project")
        if not isinstance(key,str) or not key or len(key)>256:raise Held("Stable command identity required")
        self.check_authority()
        legacy="operator-"+_sha(_encoded([project,actor,key]))
        scoped="operator-v2-"+_sha(_encoded([self.ledger.installation,project,actor,key]))
        with self.journal._db() as db:
            if db.execute("SELECT 1 FROM recovery_events WHERE project=? AND event IN (?,?)",
                          (project,legacy+"-intent",legacy+"-committed")).fetchone():
                raise Held("Reconcile the retained unbound operator receipt before migration")
            bound=db.execute("SELECT 1 FROM recovery_events WHERE project=? AND event=? AND state='PROTECTED' AND quarantined=0",
                             (project,scoped+"-intent")).fetchone()
        if not bound:
            with closing(self.ledger._connect()) as db:
                if db.execute("SELECT 1 FROM commands WHERE project=? AND key=?",(project,key)).fetchone():
                    raise Held("Restore the original protected intent for this existing command")
        return scoped

    def _save(self,project,event,work,kind,record):
        raw=_encoded(record)
        with tempfile.TemporaryDirectory(dir=self.journal.root) as d:
            payload=Path(d)/"record.json"
            payload.write_bytes(raw)
            self.journal.commit(project,event,work,kind,{"record_sha256":_sha(raw),"board":self.ledger.installation},{"record.json":payload})
        try:
            protected=self.journal.protect(project,event,self.send,self.policy,self.crypto)
        except (OSError,ProtectionError) as exc:
            raise Held("Operator command awaiting independent protection") from exc
        if protected["state"]!="PROTECTED" or protected["quarantined"]:
            raise Held("Operator command awaiting independent protection")
        self.journal.pin(project,work,"operator:"+event,"Open operator receipt; release requires reviewed retention")
        self.check_authority()
        return protected

    def prepare(self,project,actor,key,path,fields):
        ident=self._identity(project,actor,key)
        allowed = operator_fields(path)
        if (not isinstance(fields, dict) or fields.keys() - allowed or
                any(not isinstance(value, str) for value in fields.values()) or len(_encoded(fields)) > 32768):
            raise Held("Invalid protected operator fields")
        return self._save(project,ident+"-intent",ident,"operator-intent",
                          {"project":project,"actor":actor,"command":key,"path":path,"fields":fields})

    def finish(self,project,actor,key):
        ident=self._identity(project,actor,key)
        intent=self.journal.proof(project,ident+"-intent",policy=self.policy,keys=self.crypto)["manifest"]
        if intent["kind"]!="operator-intent" or intent["work"]!=ident or intent["metadata"].get("board")!=self.ledger.installation:
            raise Held("Original intent belongs to a different operator command or board")

        # The immutable event and its command response are authoritative at this command's version.
        # Current mutable work rows could include a later edit from another user.
        with closing(self.ledger._connect()) as db:
            db.execute("BEGIN")
            row=db.execute("""SELECT c.fingerprint,c.response,e.id,e.actor,e.command,e.payload,e.created_at,e.work_id
                    FROM commands c JOIN events e ON e.id=c.event_id AND e.project=c.project
                    WHERE c.project=? AND c.key=?""",(project,key)).fetchone()
            if not row or row["actor"]!=actor:raise Held("Reconcile the canonical operator command before acknowledging it")
            rec=dict(row)
        record={"project":project,"intent":_sha(_encoded(intent)),"command_key":key,"event":rec}
        return self._save(project,ident+"-committed",ident,"operator-committed",record)
