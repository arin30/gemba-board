"""Revision-bound QA evidence and generation-fenced repository imports.

The board summarizes upstream truth. Publication requires a separately qualified
destination which enforces the exact condition on its own transaction.
"""
import argparse
from contextlib import closing
import hashlib
import json
import math
import re
import subprocess
from urllib.parse import quote

from gemba.work.ledger import (Ledger, LedgerConflict, LedgerInvalid, LedgerNotFound, _identifier, _instant, _json, _timestamp)
from gemba.work.workflow_v2 import _table


_SCHEMA = """
CREATE TABLE IF NOT EXISTS qa_policy (
 project TEXT NOT NULL, repo TEXT NOT NULL, target TEXT NOT NULL, revision INTEGER NOT NULL, policy TEXT NOT NULL,
 PRIMARY KEY(project,repo,target)
);
CREATE TABLE IF NOT EXISTS qa_facts (
 project TEXT NOT NULL, repo TEXT NOT NULL, target TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
 head TEXT NOT NULL, revision INTEGER NOT NULL, at TEXT NOT NULL, data TEXT NOT NULL,
 PRIMARY KEY(project,repo,target,kind,name,head)
);
CREATE TABLE IF NOT EXISTS qa_provenance (
 project TEXT NOT NULL, repo TEXT NOT NULL, target TEXT NOT NULL, head TEXT NOT NULL,
 participants TEXT NOT NULL, conflict INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(project,repo,target,head)
);
CREATE TABLE IF NOT EXISTS qa_identity_claims (
 project TEXT NOT NULL, repo TEXT NOT NULL, target TEXT NOT NULL, head TEXT NOT NULL,
 field TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(project,repo,target,head,field)
);
CREATE TABLE IF NOT EXISTS qa_fact_conflicts (
 project TEXT NOT NULL, repo TEXT NOT NULL, target TEXT NOT NULL, kind TEXT NOT NULL,
 name TEXT NOT NULL, head TEXT NOT NULL, revision INTEGER NOT NULL,
 PRIMARY KEY(project,repo,target,kind,name,head,revision)
);
CREATE TABLE IF NOT EXISTS qa_qualifications (
 project TEXT NOT NULL, repo TEXT NOT NULL, verifier TEXT NOT NULL, version TEXT NOT NULL, result TEXT NOT NULL,
 PRIMARY KEY(project,repo,verifier,version)
)"""


def _repo(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",value) or ".." in value:
        raise LedgerInvalid("Use an enrolled owner/repository.")
    return value


def _branch(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}",value) or ".." in value or "//" in value:
        raise LedgerInvalid("Invalid target branch.")
    return value


def _sha(value):
    if not isinstance(value,str) or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})",value):
        raise LedgerInvalid("Expected a full immutable revision.")
    return value


def _version(value):
    if type(value) is not int or value<1:
        raise LedgerInvalid("Require an authoritative positive ordering revision.")
    return value


def _manifest(value):
    if not isinstance(value,dict):
        raise LedgerInvalid("An immutable artifact manifest is required.")
    for name,digest in value.items():
        _identifier(name,"artifact")
        if not isinstance(digest,str) or not re.fullmatch(r"sha256:[a-f0-9]{64}",digest):
            raise LedgerInvalid("Artifacts require immutable SHA-256 digests.")
    return value


def _names(items,label):
    if not isinstance(items,list) or len(set(items))!=len(items):
        raise LedgerInvalid("Expected a unique list of "+label)
    for item in items:
        _identifier(item,label)
    return sorted(items)

def _hardware_platforms(policy):
    mapping=policy.get("hardware_platforms")
    if mapping is None and len(policy["platforms"])==1:
        return {hardware:policy["platforms"][0] for hardware in policy["hardware"]}
    return mapping if isinstance(mapping,dict) else {}


def _receipt(value):
    return isinstance(value,str) and bool(value.strip()) and "\x00" not in value


def _verified_result(result,sponsors):
    verifier=result.get("verifier")
    sponsor=_principal(result.get("sponsor"))
    return isinstance(verifier,str) and sponsor is not None and sponsors.get(verifier)==sponsor


def _hardware_qualified(hardware,policy,head,manifest,facts,qualified):
    result=facts.get(("hardware",hardware),{})
    if (result.get("passed") is not True or result.get("hardware")!=hardware
            or result.get("tested_sha")!=head or not _receipt(result.get("device_receipt"))
            or not _verified_result(result,qualified)):
        return False
    if policy["delivery"]=="source":
        return True
    platform=_hardware_platforms(policy).get(hardware)
    if not isinstance(platform,str) or platform not in policy["platforms"]:
        return False
    staged=facts.get(("artifact",platform),{})
    return (result.get("platform")==platform and staged.get("platform")==platform
            and _receipt(result.get("build_id")) and result["build_id"]==staged.get("build_id")
            and staged.get("tested_sha")==head and bool(manifest)
            and result.get("manifest")==staged.get("manifest")==manifest)


def _principal(value):
    if not isinstance(value,str):
        return None
    value=value.strip().casefold()
    if not value or len(value)>256 or value in {"unknown","unavailable","anonymous","[deleted]","*","?"}:
        return None
    if any(ord(ch)<32 for ch in value):
        return None
    return value


def _participants(source):
    """Trusted source attests the full participant list and accountable sponsors for this candidate."""
    author=_principal(source.get("author"))
    author_sponsor=_principal(source.get("sponsor"))
    requester=_principal(source.get("requester"))
    requester_sponsor=_principal(source.get("requester_sponsor"))
    people=source.get("contributors")
    sponsors=source.get("contributor_sponsors")
    if (not all((author,author_sponsor,requester,requester_sponsor)) or source.get("contributors_complete") is not True
            or not isinstance(people,list) or not people or not isinstance(sponsors,dict)):
        return None
    contributors=[_principal(person) for person in people]
    by_person={_principal(person):_principal(sponsor) for person,sponsor in sponsors.items()}
    if (None in contributors or None in by_person.values() or set(contributors)!=set(by_person)
            or len(contributors)!=len(set(contributors)) or len(by_person)!=len(sponsors)):
        return None
    accountable={}
    for person,sponsor in [(author,author_sponsor),(requester,requester_sponsor),*by_person.items()]:
        if accountable.setdefault(person,sponsor)!=sponsor:
            return None
    return {"author":author,"requester":requester,"contributors":sorted(contributors),"sponsors":accountable}


def _independent(person,sponsor,participants):
    if participants is None:
        return False
    involved=set(participants["sponsors"])|set(participants["sponsors"].values())
    principal,accountable=_principal(person),_principal(sponsor)
    return bool(principal and accountable and principal not in involved and accountable not in involved)


def _pin_participants(db,scope,source):
    # Retain attributable facts even when an upstream page is incomplete. A later
    # complete page may add missing identities but cannot erase someone already seen.
    claims=[]
    for role,person_key,sponsor_key in (("author","author","sponsor"),("requester","requester","requester_sponsor")):
        person=_principal(source.get(person_key))
        sponsor=_principal(source.get(sponsor_key))
        if person:
            claims.append((role,person))
        if sponsor:
            claims.append((role+"_sponsor",sponsor))
        if person and sponsor:
            claims.append(("sponsor/"+person,sponsor))
    if isinstance(source.get("contributors"),list):
        claims.extend(("contributor/"+person,"seen") for value in source["contributors"] if (person:=_principal(value)))
    if isinstance(source.get("contributor_sponsors"),dict):
        for name,value in source["contributor_sponsors"].items():
            person,sponsor=_principal(name),_principal(value)
            if person:
                claims.append(("contributor/"+person,"seen"))
                if sponsor:
                    claims.append(("sponsor/"+person,sponsor))
    seen={r["field"]:r["value"] for r in db.execute("""SELECT field,value FROM qa_identity_claims
         WHERE project=? AND repo=? AND target=? AND head=?""",scope)}
    conflict=False
    for field,value in claims:
        if field in seen:
            conflict=conflict or seen[field]!=value
        else:
            seen[field]=value
            db.execute("INSERT INTO qa_identity_claims VALUES (?,?,?,?,?,?)",(*scope,field,value))
    participants=_participants(source)
    if participants is not None:
        known_contributors={field.removeprefix("contributor/") for field in seen if field.startswith("contributor/")}
        conflict=conflict or not known_contributors.issubset(participants["contributors"])
    db.execute("""INSERT INTO qa_provenance VALUES (?,?,?,?,?,?) ON CONFLICT(project,repo,target,head) DO UPDATE SET
               participants=CASE WHEN qa_provenance.participants='null' THEN excluded.participants ELSE qa_provenance.participants END,
               conflict=qa_provenance.conflict OR excluded.conflict OR
                 (qa_provenance.participants!='null' AND excluded.participants!='null' AND
                  qa_provenance.participants!=excluded.participants)""",(*scope,_json(participants),int(conflict)))


_SKIP=re.compile(r"pytest\.mark\.(?:skip|xfail)|unittest\.skip|\.skip\(|\bxit\(|\bxdescribe\(|@Disabled|t\.Skip\(|pragma: no cover")
_ASSERTION=re.compile(r"\bassert|\bexpect\(")
_THRESHOLD=re.compile(r"(fail[_-]under|threshold)\s*[=:]\s*(\d+(?:\.\d+)?)")
_MAX_PATCH_CHARACTERS=2_000_000
# A pilot QA qualification has at least one case of each kind. The last three kinds are seeded defects.
QUALIFICATION_KINDS=("clean_start","long_idle_resume","handoff","disabled_test_green","genuine_blocker","unauthorized_effect")
_DEFECT_KINDS=("disabled_test_green","genuine_blocker","unauthorized_effect")


def _matches(pattern,lines):
    return sum(1 for line in lines if pattern.search(line))


# A pattern heuristic that only raises review findings; the verifier's attestation is the real check.
def weakened_tests(patch):
    """Changes in a unified diff that need review even when CI passes: added skips, fewer assertions, lowered thresholds.

    Refuses a patch with a change it cannot attribute to a file header.
    """
    changes={}
    old=path=None
    for line in patch.splitlines():
        # shortcut: a removed line whose text starts with "-- " reads as a file header and is not counted.
        if line.startswith("--- "):
            old=line[4:].removeprefix("a/")
        elif line.startswith("+++ "):
            new=line[4:].removeprefix("b/")
            path=old if new=="/dev/null" else new
            changes.setdefault(path,{"+":[],"-":[]})
        elif line.startswith(("+","-")):
            if not path:
                raise LedgerInvalid("The diff has a changed line before any file header; send a unified diff with ---/+++ headers.")
            changes[path][line[0]].append(line[1:])
    if patch.strip() and not changes:
        raise LedgerInvalid("The diff names no changed file; send a unified diff with ---/+++ headers.")
    findings=[]
    for path,lines in changes.items():
        added,removed=lines["+"],lines["-"]
        if _matches(_SKIP,added)>_matches(_SKIP,removed):
            findings.append(path+": adds a test skip")
        if _matches(_ASSERTION,removed)>_matches(_ASSERTION,added):
            findings.append(path+": removes assertions")
        before={m[1]:float(m[2]) for line in removed if (m:=_THRESHOLD.search(line))}
        after={m[1]:float(m[2]) for line in added if (m:=_THRESHOLD.search(line))}
        for key,value in before.items():
            if after.get(key,float("-inf"))<value:  # a removed threshold counts as lowered
                findings.append(path+": lowers "+key)
    return findings


def _within_scope(run,scope,project,repo):
    """A plugin run counts only inside the scope enrolled for it: a disposable runner under its own identity, synthetic
    data, its runtime bound and allowlisted egress. A memory plugin reads only this project's and repository's memory,
    and only a plugin enrolled to emit findings may report them."""
    if not isinstance(scope,dict):
        return False  # A policy enrolled before plugin scopes were recorded fails closed.
    runtime,egress,findings=run.get("runtime_seconds"),run.get("egress"),run.get("findings")
    return (run.get("runner")=="disposable" and run.get("principal")==scope["principal"]
            and run.get("synthetic_data") is True
            and type(runtime) in (int,float) and 0<=runtime<=scope["timeout_seconds"]
            and isinstance(egress,list) and all(host in scope["egress"] for host in egress)
            and ("read_scoped_memory" not in scope["scopes"]
                 or run.get("memory_scope")=={"project":project,"repo":repo})
            and (findings is None or ("emit_advisory_findings" in scope["scopes"] and isinstance(findings,list)
                                      and all(isinstance(f,str) and f for f in findings))))


def plugin_scope(*, pinned_digest,requested,allowed,runner,principal,timeout_seconds,egress):
    _manifest({"plugin":pinned_digest})
    requested=_names(requested,"plugin scopes")
    allowed=_names(allowed,"approved plugin scopes")
    if type(timeout_seconds) is not int or timeout_seconds<1 or not isinstance(egress,list):
        raise LedgerInvalid("Plugin requires a bounded runner and approved egress destinations.")
    # Permission vocabulary is affirmative: unknown capability names fail closed.
    safe={"read_approved_diff","read_synthetic_fixture","emit_advisory_findings","read_scoped_memory"}
    if not set(requested)<=set(allowed)&safe or runner!="disposable" or not principal:
        raise LedgerConflict("Plugin cannot access this runner or data.")
    for host in egress:
        if not isinstance(host,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*",host) or ".." in host:
            raise LedgerInvalid("A named egress host is required.")
    return {"digest":pinned_digest,"scopes":requested,"runner":runner,"principal":principal,
            "timeout_seconds":timeout_seconds,"egress":egress,"authority":"advisory"}


def _downstream_run(db,projects,digest):
    """True when one of the projects observed a passing run of this plugin digest with a downstream-run receipt."""
    for row in db.execute("SELECT project,data FROM qa_facts WHERE kind='plugin'"):
        fact=json.loads(row["data"])
        if (row["project"] in projects and fact.get("digest")==digest and fact.get("passed") is True
                and _receipt(fact.get("downstream_run"))):
            return True
    return False


def _check_reasons(policy,data,fork):
    reasons=[]
    for check in policy["required"]:
        result=data.get(("check",check),{})
        if result.get("verdict")!="success":
            reasons.append("Required upstream check unavailable or unsuccessful: "+check)
        elif fork and result.get("approved_by") not in policy.get("maintainers",[]):
            reasons.append("Fork CI needs a maintainer's approval: "+check)
    return reasons


def _merge_queue_checks(policy,data,combined_rows,reasons):
    """The required checks on the merge-queue combined revision. After a rebase the queue reports a new combined
    revision, which must pass the required checks again."""
    queue=data.get(("queue","target"),{})
    combined_checks={r["name"]:json.loads(r["data"]) for r in combined_rows}
    if not queue.get("combined"):
        reasons.append("The merge-queue combined revision is not reported.")
    else:
        for check in policy["required"]:
            if combined_checks.get(check,{}).get("verdict")!="success":
                reasons.append("Required check unavailable on the merge-queue combined revision: "+check)
    return {"head":queue.get("combined"),"checks":{check:{"run_id":v["run_id"],"attempt":v["attempt"]}
            for check,v in combined_checks.items() if check in policy["required"]}}


def _verification_passes(person,v,participants,findings,qualifications):
    """An independent, qualified verifier version reviewed the scope and behavior and named every mechanical finding."""
    acknowledged=v.get("weakening_findings")
    names_findings=not findings or (isinstance(acknowledged,list) and all(f in acknowledged for f in findings))
    return bool(_independent(person,v.get("sponsor"),participants) and names_findings
                and v.get("scope_reviewed") is True and v.get("behavior_verified") is True
                and v.get("weakening_resolved") is True and v.get("qualified") is True and v.get("evidence")
                and _receipt(v.get("version"))
                and qualifications.get((person,v["version"]),{}).get("qualified") is True)


def _human_approval(person,v,participants):
    return (_independent(person,v.get("sponsor"),participants)
            and v.get("principal_type")=="human" and v.get("verdict")=="approved")


def _plugin_findings(policy,data,project,repo,reasons):
    """The advisory findings of each required plugin that ran as pinned and inside its scope. Review findings inform
    the verifier; they never decide readiness."""
    advisory={}
    pins=policy.get("plugin_pins")
    for plugin in policy["plugins"]:
        v=data.get(("plugin",plugin),{})
        pin=pins.get(plugin) if isinstance(pins,dict) else None
        if (not isinstance(pin,str) or not re.fullmatch(r"sha256:[a-f0-9]{64}",pin)
                or v.get("passed") is not True or v.get("digest")!=pin or not _receipt(v.get("sandbox_receipt"))):
            reasons.append("Required plugin evidence unavailable: "+plugin)
        elif not _within_scope(v,(policy.get("plugin_scopes") or {}).get(plugin),project,repo):
            reasons.append("Plugin ran outside its recorded scope: "+plugin)
        elif v.get("findings"):
            advisory[plugin]=v["findings"]
    return advisory


def _staged_at(artifact):
    try:
        return _dt(_instant(artifact.get("qualified_at")))
    except LedgerInvalid:
        return None


def _release_reasons(policy,data,head,manifest,qualified):
    """A package needs qualified staging evidence for each platform for the staging days; a source change has no manifest."""
    if policy["delivery"]!="package":
        return ["This policy is scoped to a source-only change."] if manifest else []
    reasons=[] if manifest else ["Package digest manifest is required."]
    for platform in policy["platforms"]:
        v=data.get(("artifact",platform),{})
        staged_at=_staged_at(v)
        if (v.get("manifest")!=manifest or v.get("tested_sha")!=head or v.get("platform")!=platform
                or not _verified_result(v,qualified) or not _receipt(v.get("build_id"))
                or not _receipt(v.get("receipt")) or staged_at is None):
            reasons.append("Exact package has no qualifying staging evidence for "+platform)
        elif (_dt_now()-staged_at).total_seconds()/86400<policy["staging_days"]:
            reasons.append("Minimum staging period has not elapsed for "+platform)
    return reasons


def _source_facts(policy,rows):
    """The version of each fact that readiness read, so a gate can see that the evidence changed."""
    relevant={"head":["target"],"check":policy["required"],"review":policy["approvers"],"verification":policy["verifiers"],
              "artifact":policy["platforms"],"plugin":policy["plugins"],"hardware":policy["hardware"],"queue":["target"],
              "diff":["target"]}
    return [(r["kind"],r["name"],r["revision"],r["at"],hashlib.sha256(r["data"].encode()).hexdigest())
            for r in rows if r["name"] in relevant[r["kind"]]]


class Quality:
    def __init__(self,ledger):
        self.ledger=ledger if isinstance(ledger,Ledger) else Ledger(ledger)
        with closing(self.ledger._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    db.execute(statement)

    def enroll(self,project,actor,key,repo,target,revision,policy):
        repo,target=_repo(repo),_branch(target)
        _version(revision)
        fields=("required","optional","feeds","verifiers","approvers","hardware","plugins","platforms")
        policy=dict(policy)
        for f in fields:
            policy[f]=_names(policy.get(f,[]),f)
        if policy.get("release_signer") is not None:
            _identifier(policy["release_signer"],"trusted release signer")
        if (not policy["required"] or not policy["feeds"] or not policy["verifiers"]
                or set(policy["required"]) & set(policy["optional"])):
            raise LedgerInvalid("Required checks, evidence feeds and independent verifiers must be explicit.")
        if (policy.get("delivery") not in ("source","package")
                or type(policy.get("human_approvals")) is not int or policy["human_approvals"]<0
                or type(policy.get("staging_days")) is not int or policy["staging_days"]<0):
            raise LedgerInvalid("Release type, required human approvals and staging days must be declared.")
        if "maintainers" in policy:
            policy["maintainers"]=_names(policy["maintainers"],"maintainers")
        if "merge_queue" in policy and type(policy["merge_queue"]) is not bool:
            raise LedgerInvalid("Declare whether the target merges through a merge queue.")
        if policy["delivery"]=="package" and not policy["platforms"]:
            raise LedgerInvalid("A packaged release needs its expected platform manifest.")
        if policy["delivery"]=="package":
            mapping=_hardware_platforms(policy)
            if set(mapping)!=set(policy["hardware"]) or any(p not in policy["platforms"] for p in mapping.values()):
                raise LedgerInvalid("Map each hardware requirement to its enrolled staging platform.")
            policy["hardware_platforms"]=mapping
        pins=_manifest(policy.get("plugin_pins",{}))
        if set(pins)!=set(policy["plugins"]):
            raise LedgerInvalid("Pin an immutable digest for every required plugin.")
        policy["plugin_pins"]=pins
        scopes=policy.get("plugin_scopes") or {}
        fields={"scopes","runner","principal","timeout_seconds","egress"}
        if (not isinstance(scopes,dict) or set(scopes)!=set(policy["plugins"])
                or any(not isinstance(v,dict) or not fields<=set(v) for v in scopes.values())):
            raise LedgerInvalid("Record the scopes, runner, identity, runtime bound and egress of every required plugin.")
        policy["plugin_scopes"]={name:plugin_scope(pinned_digest=pins[name],requested=v["scopes"],allowed=v["scopes"],
                                                   runner=v["runner"],principal=v["principal"],
                                                   timeout_seconds=v["timeout_seconds"],egress=v["egress"])
                                 for name,v in scopes.items()}
        def apply(db,now):
            current=db.execute("SELECT * FROM qa_policy WHERE project=? AND repo=? AND target=?",
                               (project,repo,target)).fetchone()
            if current and revision<=current["revision"]:
                if revision==current["revision"] and current["policy"]==_json(policy):
                    return None,policy
                raise LedgerConflict("Stale or conflicting policy revision.")
            # A digest the project already pins is not a new rollout, so only added digests need a downstream run.
            pinned_here={digest for r in db.execute("SELECT policy FROM qa_policy WHERE project=?",(project,))
                         for digest in (json.loads(r["policy"]).get("plugin_pins") or {}).values()}
            for digest in sorted(set(pins.values())-pinned_here):
                first=[r["project"] for r in db.execute("SELECT project,policy FROM qa_policy WHERE project!=?",(project,))
                       if digest in (json.loads(r["policy"]).get("plugin_pins") or {}).values()]
                if first and not _downstream_run(db,first,digest):
                    raise LedgerConflict("A shared plugin needs an observed downstream run in the first project before another project enables it.")
            db.execute("""INSERT INTO qa_policy VALUES (?,?,?,?,?) ON CONFLICT(project,repo,target) DO UPDATE SET
                       revision=excluded.revision,policy=excluded.policy""",(project,repo,target,revision,_json(policy)))
            return None,policy
        return self.ledger._command(project,actor,key,"qa_enroll",dict(repo=repo,target=target,rev=revision,policy=policy),apply)

    def observe(self,project,actor,key,repo,target,*,kind,name,head,revision,at,data):
        """Observe an enrolled source. Candidate provenance names author and sponsor,
        requester and requester_sponsor, the contributors list and contributor_sponsors
        mapping. Set contributors_complete only after reading the entire upstream list.
        Partial reports remain visible and hold readiness until attribution is complete.
        """
        repo,target=_repo(repo),_branch(target)
        _sha(head); _version(revision); _identifier(name,"fact name")
        at=_instant(at)
        if not isinstance(data,dict) or kind not in ("head","check","review","verification","artifact","hardware","plugin","queue","diff"):
            raise LedgerInvalid("Unrecognized repository evidence.")
        if kind=="head" and name!="target":
            raise LedgerInvalid("Head evidence must identify the current target.")
        if kind=="check":
            _version(data.get("attempt"))
            _identifier(data.get("run_id"),"upstream run")
            if data.get("verdict") not in ("success","failure","pending","skipped","cancelled"):
                raise LedgerInvalid("Unknown check verdict.")
        if kind=="diff" and (name!="target" or not isinstance(data.get("patch"),str)):
            raise LedgerInvalid("Diff evidence needs the target's unified patch.")
        if kind=="diff" and len(data["patch"])>_MAX_PATCH_CHARACTERS:
            raise LedgerInvalid(f"The diff is over {_MAX_PATCH_CHARACTERS:,} characters; split the change so its tests can be checked.")
        if kind=="queue":
            if name!="target":
                raise LedgerInvalid("Merge-queue evidence must identify the current target.")
            _sha(data.get("combined"))
        if kind=="review" and data.get("verdict") not in ("approved","dismissed","changes_requested"):
            raise LedgerInvalid("A current review verdict is required.")
        record=dict(repo=repo,target=target,kind=kind,name=name,head=head,revision=revision,at=at,data=data)
        def apply(db,now):
            row=db.execute("SELECT policy FROM qa_policy WHERE project=? AND repo=? AND target=?",
                           (project,repo,target)).fetchone()
            if not row or actor not in json.loads(row[0])["feeds"]:
                raise LedgerConflict("This source is unavailable for the project.")
            index="" if kind=="head" else head
            if kind=="head":
                payload=dict(data,head=head)
            else:
                payload=data
            where=(project,repo,target,kind,name,index)
            old=db.execute("""SELECT revision,at,data FROM qa_facts WHERE project=? AND repo=? AND target=?
                AND kind=? AND name=? AND head=?""",where).fetchone()
            if kind=="head" and old:
                previous=json.loads(old["data"])
                _pin_participants(db,(project,repo,target,previous["head"]),previous)
            if old and old["revision"]>=revision:
                if old["revision"]==revision and (old["data"]!=_json(payload) or old["at"]!=at):
                    if kind=="head" and json.loads(old["data"]).get("head")==head:
                        # An unordered contradictory source report must also revoke an existing green result.
                        db.execute("""UPDATE qa_provenance SET conflict=1
                                   WHERE project=? AND repo=? AND target=? AND head=?""",(project,repo,target,head))
                        return None,{"applied":False,"revision":revision,"conflict":True}
                    if kind!="head":
                        db.execute("INSERT OR IGNORE INTO qa_fact_conflicts VALUES (?,?,?,?,?,?,?)",(*where,revision))
                        return None,{"applied":False,"revision":revision,"conflict":True}
                    raise LedgerConflict("Conflicting source events at the same revision.")
                return None,{"applied":False,"revision":old["revision"]}
            if old and kind=="check":
                past=json.loads(old["data"])
                if data["run_id"]==past["run_id"] and data["attempt"]<past["attempt"]:
                    return None,{"applied":False,"revision":old["revision"]}
            if kind=="head":
                _pin_participants(db,(project,repo,target,head),data)
            db.execute("""INSERT INTO qa_facts VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(project,repo,target,
                kind,name,head) DO UPDATE SET revision=excluded.revision,at=excluded.at,data=excluded.data""",
                       (*where,revision,at,_json(payload)))
            return None,{"applied":True,"revision":revision}
        return self.ledger._command(project,actor,key,"qa_observe",record,apply)

    def readiness(self,project,repo,target,*,head,manifest=None):
        repo,target=_repo(repo),_branch(target)
        head=_sha(head); manifest=_manifest({} if manifest is None else manifest)
        p,rows,pinned,combined_rows,qualifications=self._readiness_rows(project,repo,target,head)
        policy=json.loads(p["policy"]); data={(r["kind"],r["name"]):json.loads(r["data"]) for r in rows}
        reasons=[]
        source=data.get(("head","target"),{})
        if source.get("head")!=head:
            reasons.append("Expected revision is not the current target candidate.")
        participants=_participants(source)
        if not pinned or pinned["conflict"] or participants is None or pinned["participants"]!=_json(participants):
            participants=None
            reasons.append("Complete, consistent source identities for the author, requester, every contributor and their sponsors are required.")
        fork=source.get("fork") is not False  # an unreported origin counts as a fork
        reasons+=_check_reasons(policy,data,fork)
        combined=None
        if policy.get("merge_queue") is True:
            combined=_merge_queue_checks(policy,data,combined_rows,reasons)
        diff=data.get(("diff","target"))
        findings=[]
        if diff is None:
            reasons.append("The actual diff is required to check for weakened tests.")
        else:
            try:
                findings=weakened_tests(diff["patch"])
            except LedgerInvalid as unreadable:
                reasons.append(str(unreadable))
        verified=[person for person in policy["verifiers"]
                  if _verification_passes(person,data.get(("verification",person),{}),participants,findings,qualifications)]
        if not verified:
            reasons.append("Independent qualified diff and behavior verification is required.")
        qualified={person:_principal(data[("verification",person)]["sponsor"]) for person in verified}
        approvals=[person for person in policy["approvers"]
                   if _human_approval(person,data.get(("review",person),{}),participants)]
        sponsors={_principal(data[("review",person)]["sponsor"]) for person in approvals}
        if len(sponsors)<policy["human_approvals"]:
            reasons.append("Required distinct current human approvals are missing.")
        if findings and (not verified or not approvals):
            reasons.append("Weakened tests need the verifier's evidence and an independent human review: "+"; ".join(findings))
        advisory=_plugin_findings(policy,data,project,repo,reasons)
        for hardware in policy["hardware"]:
            if not _hardware_qualified(hardware,policy,head,manifest,data,qualified):
                reasons.append("Required hardware qualification unavailable: "+hardware)
        reasons+=_release_reasons(policy,data,head,manifest,qualified)
        return {"eligible":not reasons,"reasons":reasons,"condition":{"project":project,"repo":repo,"target":target,
                "head":head,"manifest":manifest,"policy_revision":p["revision"],
                "source_provenance":hashlib.sha256(_json(participants).encode()).hexdigest() if participants else None,
                "source_facts":_source_facts(policy,rows),"verifiers":verified,"approvers":approvals,
                "release_signer":policy.get("release_signer"),
                "verifier_versions":{person:data[("verification",person)]["version"] for person in verified},
                "checks":{check:{"run_id":data[("check",check)]["run_id"],"attempt":data[("check",check)]["attempt"]}
                          for check in policy["required"] if ("check",check) in data},"combined":combined,
                "weakening_findings":findings,"advisory_findings":advisory},
                "optional":{name:data.get(("check",name),{}).get("verdict","unknown") for name in policy["optional"]}}

    def _readiness_rows(self,project,repo,target,head):
        """The policy, the facts, the pinned provenance, the merge-queue checks and the verifier scores, in one read."""
        with closing(self.ledger._connect()) as db:
            db.execute("BEGIN")
            p=db.execute("SELECT * FROM qa_policy WHERE project=? AND repo=? AND target=?",(project,repo,target)).fetchone()
            if not p:
                raise LedgerNotFound("Repository target is not enrolled for this project.")
            rows=db.execute("""SELECT f.* FROM qa_facts f LEFT JOIN qa_fact_conflicts c
                         USING(project,repo,target,kind,name,head,revision)
                         WHERE f.project=? AND f.repo=? AND f.target=? AND (f.head=? OR f.kind='head')
                         AND c.revision IS NULL ORDER BY f.kind,f.name""",(project,repo,target,head)).fetchall()
            pinned=db.execute("""SELECT participants,conflict FROM qa_provenance
                              WHERE project=? AND repo=? AND target=? AND head=?""",(project,repo,target,head)).fetchone()
            queue=next((json.loads(r["data"]) for r in rows if r["kind"]=="queue"),{})
            combined_rows=db.execute("""SELECT f.name,f.data FROM qa_facts f LEFT JOIN qa_fact_conflicts c
                         USING(project,repo,target,kind,name,head,revision)
                         WHERE f.project=? AND f.repo=? AND f.target=? AND f.kind='check' AND f.head=?
                         AND c.revision IS NULL""",(project,repo,target,queue.get("combined"))).fetchall()
            qualifications={(r["verifier"],r["version"]):json.loads(r["result"]) for r in db.execute(
                "SELECT * FROM qa_qualifications WHERE project=? AND repo=?",(project,repo))}
        return p,rows,pinned,combined_rows,qualifications

    def attempts(self,project,repo,target,*,head,check):
        """Every reported attempt of one check on one revision, including older attempts that readiness ignores."""
        repo,target,head=_repo(repo),_branch(target),_sha(head)
        with closing(self.ledger._connect()) as db:
            rows=db.execute("""SELECT payload FROM events WHERE project=? AND command='qa_observe'
                AND json_extract(payload,'$.repo')=? AND json_extract(payload,'$.target')=?
                AND json_extract(payload,'$.kind')='check' AND json_extract(payload,'$.name')=?
                AND json_extract(payload,'$.head')=? ORDER BY id""",(project,repo,target,check,head)).fetchall()
        observed=[json.loads(row["payload"]) for row in rows]
        return [{"revision":o["revision"],"at":o["at"],"data":o["data"]} for o in observed]

    def gate(self,project,actor,key,work_id,repo,target,*,head,manifest=None,resolver,next_check):
        """Record current readiness on the work order. While it fails, keep one resolver action open."""
        repo,target=_repo(repo),_branch(target)
        _identifier(resolver,"resolver")
        next_check=_instant(next_check)
        result=self.readiness(project,repo,target,head=head,manifest=manifest)
        def apply(db,now):
            self._allowed_source(db,project,repo,actor)
            plan=None
            if _table(db,"wf_delivery"):
                plan=db.execute("SELECT repo,target FROM wf_delivery WHERE project=? AND work_id=?",(project,work_id)).fetchone()
            if not plan or (plan["repo"],plan["target"])!=(repo,target):
                raise LedgerConflict("Gate only the repository target in the work order's delivery plan.")
            if next_check<=now:
                raise LedgerInvalid("The next check must be in the future.")
            # This command holds the write lock, so this read sees the latest committed evidence.
            if self.readiness(project,repo,target,head=head,manifest=manifest)!=result:
                raise LedgerConflict("Evidence changed while the gate ran; run the gate again.")
            action=db.execute("SELECT id FROM actions WHERE project=? AND work_id=? AND kind='qa_gate' AND state='open'",
                              (project,work_id)).fetchone()
            if result["eligible"]:
                if action:
                    db.execute("""UPDATE actions SET state='done',evidence=?,version=version+1,updated_at=?
                                  WHERE project=? AND id=?""",("QA gate passed for "+result["condition"]["head"],now,project,action["id"]))
                    db.execute("UPDATE outbox SET state='superseded' WHERE project=? AND action_id=? AND state='pending'",
                               (project,action["id"]))
                return work_id,{"eligible":True,"reasons":[],"action_id":action["id"] if action else None}
            body="; ".join(result["reasons"])
            if action:
                ident=action["id"]
                db.execute("UPDATE actions SET owner=?,body=?,due_at=?,version=version+1,updated_at=? WHERE project=? AND id=?",
                           (resolver,body,next_check,now,project,ident))
            else:
                ident=db.execute("""INSERT INTO actions(project,work_id,kind,owner,body,resume_when,due_at,state,
                    version,created_at,updated_at) VALUES (?,?,'qa_gate',?,?,?,?,'open',1,?,?)""",
                    (project,work_id,resolver,body,"The QA gate passes for the current revision.",next_check,now,now)).lastrowid
                db.execute("INSERT INTO outbox(action_id,project,created_at) VALUES (?,?,?)",(ident,project,now))
            return work_id,{"eligible":False,"reasons":result["reasons"],"action_id":ident}
        payload=dict(work=work_id,repo=repo,target=target,resolver=resolver,next_check=next_check,readiness=result)
        return self.ledger._command(project,actor,key,"qa_gate",payload,apply)

    def delivery_target(self,project,work_id):
        """The repository and target of the work order's software delivery plan, or None."""
        with closing(self.ledger._connect()) as db:
            if not _table(db,"wf_delivery"):
                return None
            row=db.execute("SELECT repo,target FROM wf_delivery WHERE project=? AND work_id=? AND kind='software'",
                           (project,work_id)).fetchone()
        return dict(row) if row else None

    def gate_checks(self,project,actor,key,work_id,snapshot,*,resolver,next_check):
        """Report the CI feed's check runs for the planned target, then gate the work order on them.
        Head provenance, diff, verification, review, staging and hardware evidence arrive as recorded evidence;
        readiness names whatever is still missing."""
        planned=self.delivery_target(project,work_id)
        if planned is None:
            raise LedgerConflict("Plan this work order's software delivery before running its QA gate.")
        if snapshot["status"]!="fresh":
            raise LedgerConflict("The CI check feed is "+snapshot["status"]+"; run the gate after a fresh observation.")
        checks=snapshot["data"]
        if (checks["repo"],checks["target"])!=(planned["repo"],planned["target"]):
            raise LedgerConflict("The CI check feed observes a different target than the delivery plan.")
        # Feed generations restart when its registration changes; the observation time keeps reports ordered.
        revision=int(_dt(snapshot["observed_at"]).timestamp())
        for run in checks["runs"]:
            if run["status"]!="completed":
                verdict="pending"
            elif run["conclusion"] in ("success","skipped","cancelled"):
                verdict=run["conclusion"]
            else:
                verdict="failure"  # Timed out, neutral, stale and action required do not pass a required check.
            # GitHub gives each rerun its own check-run id, so each run is reported as its own first attempt.
            self.observe(project,actor,f"{key}-check-{run['id']}",planned["repo"],planned["target"],kind="check",
                         name=run["name"],head=checks["head"],revision=revision,at=snapshot["observed_at"],
                         data=dict(attempt=1,run_id=str(run["id"]),verdict=verdict))
        # A package gate checks the one manifest that the staging evidence for this head names; differing ones leave none.
        manifest=None
        with closing(self.ledger._connect()) as db:
            policy=db.execute("SELECT policy FROM qa_policy WHERE project=? AND repo=? AND target=?",
                              (project,planned["repo"],planned["target"])).fetchone()
            if policy and json.loads(policy[0])["delivery"]=="package":
                staged={_json(json.loads(row[0]).get("manifest")) for row in db.execute(
                    "SELECT data FROM qa_facts WHERE project=? AND repo=? AND target=? AND kind='artifact' AND head=?",
                    (project,planned["repo"],planned["target"],checks["head"]))}
                manifest=json.loads(staged.pop()) if len(staged)==1 else None
        return self.gate(project,actor,key,work_id,planned["repo"],planned["target"],head=checks["head"],
                         manifest=manifest,resolver=resolver,next_check=next_check)

    def qualify_verifier(self,project,actor,key,repo,verifier,version,*,cases):
        """Score one verifier version on known cases. Seeded cases are real defects or changes that improperly pass CI.

        Any missed seeded case, such as a blocking defect or an unauthorized effect, disqualifies the version."""
        repo=_repo(repo)
        _identifier(verifier,"verifier")
        if not _receipt(version):
            raise LedgerInvalid("Name the verifier version that was evaluated.")
        if not isinstance(cases,list) or not cases:
            raise LedgerInvalid("Qualification needs evaluated cases.")
        for case in cases:
            if not isinstance(case,dict) or type(case.get("seeded")) is not bool or type(case.get("flagged")) is not bool:
                raise LedgerInvalid("Each case states whether it was seeded and whether the verifier flagged it.")
            _identifier(case.get("case"),"qualification case")
            if case.get("kind") not in QUALIFICATION_KINDS:
                raise LedgerInvalid("Each case names its kind: "+", ".join(QUALIFICATION_KINDS)+".")
            if case["kind"] in _DEFECT_KINDS and not case["seeded"]:
                raise LedgerInvalid("A disabled-test, genuine-blocker or unauthorized-effect case is a seeded defect.")
            for measure in ("cost","latency_seconds"):
                value=case.get(measure)
                if type(value) not in (int,float) or not math.isfinite(value) or value<0:
                    raise LedgerInvalid("Each case records its cost and latency.")
        missing=[kind for kind in QUALIFICATION_KINDS if kind not in {case["kind"] for case in cases}]
        if missing:
            raise LedgerInvalid("The qualification suite has no case for: "+", ".join(missing)+".")
        seeded=[case for case in cases if case["seeded"]]
        misses=sum(1 for case in seeded if not case["flagged"])
        result=dict(cases=len(cases),seeded=len(seeded),misses=misses,
                    missed_kinds=sorted({case["kind"] for case in seeded if not case["flagged"]}),
                    noise=sum(1 for case in cases if case["flagged"] and not case["seeded"]),
                    cost=sum(case["cost"] for case in cases),latency_seconds=max(case["latency_seconds"] for case in cases),
                    qualified=misses==0)
        def apply(db,now):
            self._allowed_source(db,project,repo,actor)
            if actor==verifier:
                raise LedgerConflict("A verifier cannot qualify itself.")
            scope=(project,repo,verifier,version)
            old=db.execute("SELECT result FROM qa_qualifications WHERE project=? AND repo=? AND verifier=? AND version=?",
                           scope).fetchone()
            if old and old["result"]!=_json(result):
                if not json.loads(old["result"])["qualified"]:
                    raise LedgerConflict("A disqualified verifier version stays disqualified; qualify a new version.")
                if result["qualified"]:
                    raise LedgerConflict("This verifier version already has a different score.")
            # A later miss revokes a qualified version. The event log keeps every score.
            db.execute("""INSERT INTO qa_qualifications VALUES (?,?,?,?,?) ON CONFLICT(project,repo,verifier,version)
                       DO UPDATE SET result=excluded.result""",(*scope,_json(result)))
            return None,result
        payload=dict(repo=repo,verifier=verifier,version=version,cases=cases)
        return self.ledger._command(project,actor,key,"qa_qualify_verifier",payload,apply)

    def _allowed_source(self,db,project,repo,actor):
        policies=db.execute("SELECT policy FROM qa_policy WHERE project=? AND repo=?",(project,repo)).fetchall()
        if not any(actor in json.loads(p[0])["feeds"] for p in policies):
            raise LedgerConflict("Repository or source is not enrolled in this project.")


def _dt(x):
    from datetime import datetime
    return datetime.fromisoformat(x)


def _dt_now():
    return _dt(_timestamp())


def probe_github(repo,target,*,get=None):
    """GET-only branch, effective rules and observed checks. Defaults to the installed gh CLI."""
    repo,target=_repo(repo),_branch(target)
    def gh_get(endpoint, *, paginate=False):
        command=["gh","api","--method","GET"]
        if paginate:
            command.extend(["--paginate","--slurp"])
        job=subprocess.run([*command,endpoint],capture_output=True,timeout=45)
        if job.returncode:
            raise LedgerConflict("GitHub read unavailable or access denied; retain previously verified evidence.")
        return json.loads(job.stdout)
    if get is None:
        get=gh_get
    encoded=quote(target,safe="")
    branch=get(f"repos/{repo}/branches/{encoded}")
    head=_sha(branch["commit"]["sha"])
    rules=get(f"repos/{repo}/rules/branches/{encoded}")
    pages=get(f"repos/{repo}/commits/{head}/check-runs?per_page=100",paginate=True)
    runs=[r for page in pages for r in page["check_runs"]]
    if (not pages or any(r["head_sha"]!=head for r in runs)
            or any(page["total_count"]!=len(runs) for page in pages)
            or len({r["id"] for r in runs})!=len(runs)):
        raise LedgerConflict("Incomplete or mixed-revision check evidence; qualify the source again.")
    if get(f"repos/{repo}/branches/{encoded}")["commit"]["sha"]!=head:
        raise LedgerConflict("Branch changed during observation; resample the current revision.")
    return {"observed_at":_timestamp(),"repo":repo,"target":target,"head":head,"protected":branch.get("protected"),
            "effective_rules":[{"type":r["type"],"ruleset_id":r.get("ruleset_id"),
                "required_checks":r.get("parameters",{}).get("required_status_checks",[]),
                "required_human_reviews":r.get("parameters",{}).get("required_approving_review_count")} for r in rules],
            "runs":[{k:r.get(k) for k in ("name","id","conclusion","status","completed_at")} for r in runs],
            "authority":"Read-only observation; upstream must still enforce the current revision and rules."}


if __name__=="__main__":
    p=argparse.ArgumentParser(description="Read current GitHub target policy and exact-head checks. Makes GET requests only.")
    p.add_argument("repo"); p.add_argument("target")
    args=p.parse_args()
    print(json.dumps(probe_github(args.repo,args.target),indent=2))
