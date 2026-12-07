"""Passive, independently refreshed project feeds. No commands, claims or work-ledger writes.

The isolated collector supports public REST/analysis reads and one explicitly
enrolled, optional GitHub read credential. The V1 database is outside its authority.
"""
from __future__ import annotations

import argparse
import hashlib
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from http.client import HTTPException
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from gemba.measures.quality import _branch, _repo, _sha, probe_github


class Incomplete(ValueError):
    """The observation cannot replace the last known good snapshot."""


class MissingCredential(Incomplete):
    """A project inventory requires a specifically enrolled read credential."""


@dataclass(frozen=True)
class Scope:
    project: str
    repo: str
    target: str
    project_number: int
    sonar: str
    connection: str

    def __post_init__(self):
        if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", self.project)
            or type(self.project_number) is not int or self.project_number <= 0
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,199}", self.sonar)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}", self.connection)):
            raise ValueError("Invalid source registration")
        _repo(self.repo)
        _branch(self.target)

    @property
    def identity(self):
        return json.dumps([self.repo, self.target, self.project_number, self.sonar, self.connection])


SOURCES = ("github_checks", "github_ready", "github_repo", "sonar")
MAX_PAGES = 50
MAX_BYTES = 8 * 1024 * 1024
MAX_SCAN_AGE = 900
NEEDS_GITHUB_TOKEN = "This source requires a project-scoped GitHub read credential"
METRICS = ("complexity", "cognitive_complexity", "ncloc", "code_smells", "bugs",
           "vulnerabilities", "duplicated_lines_density", "coverage")


def _file(root):
    return Path(root) / "feeds.sqlite"


def _utc(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def _seconds(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise Incomplete("Timestamp has no timezone")
    return dt.timestamp()


def read_registry(path):
    """The document of the registry file, or None when the file is not safe to use. The file belongs to root or to
    the user of the board, and no other user can write it."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            metadata = os.fstat(fd)
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid not in (0, os.getuid())
                    or metadata.st_mode & 0o022 or metadata.st_size > 65536):
                return None
            return json.loads(handle.read(65537))
    except (OSError, ValueError):
        return None


def read_enrollment(path, project, source):
    """Resolve the current source grant from the registry file each time; unknown schemas deny."""
    if not path or source not in SOURCES:
        return None
    try:
        return registry_scope(read_registry(path), project, source)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def registry_scope(document, project, source):
    if set(document) != {"version", "enrollments"} or type(document["version"]) is not int or document["version"] != 1:
        return None
    allowed = {}
    for entry in document["enrollments"]:
        fields = dict(entry)
        sources = fields.pop("sources")
        scope = Scope(**fields)
        if not isinstance(sources, list) or not sources or not set(sources) <= set(SOURCES):
            return None
        for enabled in sources:
            key = (scope.project, enabled)
            if key in allowed:
                return None
            allowed[key] = scope
    return allowed.get((project, source))


class Snapshots:
    def __init__(self, root, *, clock=time.time):
        self.file, self.clock = _file(root), clock
        with closing(sqlite3.connect(self.file)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS snapshots_v2(
                project TEXT NOT NULL, source TEXT NOT NULL, scope TEXT NOT NULL,
                generation INTEGER NOT NULL, started REAL NOT NULL, error TEXT,
                good_generation INTEGER, observed REAL, body TEXT,
                PRIMARY KEY(project,source,scope))""")
            db.execute("""CREATE TABLE IF NOT EXISTS snapshot_history_v2(
                project TEXT NOT NULL, source TEXT NOT NULL, scope TEXT NOT NULL,
                generation INTEGER NOT NULL, observed REAL NOT NULL, body TEXT NOT NULL,
                PRIMARY KEY(project,source,scope,generation))""")

    def begin(self, scope, source):
        if source not in SOURCES:
            raise ValueError("Unknown feed")
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT generation,body FROM snapshots_v2 WHERE project=? AND source=? AND scope=?",
                               (scope.project, source, scope.identity)).fetchone()
            generation = (prior[0] if prior else 0) + 1
            db.execute("""INSERT INTO snapshots_v2(project,source,scope,generation,started) VALUES(?,?,?,?,?)
                       ON CONFLICT(project,source,scope) DO UPDATE SET
                       generation=excluded.generation,started=excluded.started,error=NULL""",
                       (scope.project, source, scope.identity, generation, self.clock()))
            return generation, (json.loads(prior[1]) if prior and prior[1] else {})

    def finish(self, scope, source, generation, data=None, *, error=None):
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            key = (scope.project, source, scope.identity, generation)
            row = db.execute("""SELECT started,good_generation,error,body FROM snapshots_v2
                              WHERE project=? AND source=? AND scope=? AND generation=?""", key).fetchone()
            if not row or row[1] == generation or row[2] is not None:
                return False  # superseded or already closed
            age = self.clock() - row[0]
            if not 0 <= age <= MAX_SCAN_AGE:
                error = "observation expired"
            if error:
                db.execute("UPDATE snapshots_v2 SET error=? WHERE project=? AND source=? AND scope=? AND generation=?",
                           (error, *key))
                return False
            body = json.dumps(data, allow_nan=False, separators=(',', ':'))
            db.execute("""UPDATE snapshots_v2 SET good_generation=generation,observed=started,body=?,error=NULL
                        WHERE project=? AND source=? AND scope=? AND generation=?""", (body, *key))
            # History keeps each published change of source state; a new observation time alone is no change.
            current = json.loads(body) or {}
            previous = json.loads(row[3] or "{}") or {}
            current.pop("observed_at", None)
            previous.pop("observed_at", None)
            if current != previous:
                db.execute("INSERT INTO snapshot_history_v2 VALUES (?,?,?,?,?,?)", (*key, row[0], body))
            return True


def read_snapshot(data_root, project, source, *, scope, max_age=1800, now=None):
    """Read-only; caller must first authorize this project and view. Age is observation age."""
    if source not in SOURCES or max_age <= 0:
        raise ValueError("Unknown feed or invalid freshness window")
    output = dict(project=project, source=source, status="unavailable", generation=None,
                  good_generation=None, observed_at=None, last_error=None, data=None)
    if not isinstance(scope, Scope) or scope.project != project:
        return output
    file = _file(os.environ.get("GEMBA_V2_FEEDS") or data_root)
    try:
        if not file.is_file():
            return output
        with closing(sqlite3.connect(file.resolve().as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
            row = db.execute("""SELECT generation,started,error,good_generation,observed,body FROM snapshots_v2
                                WHERE project=? AND source=? AND scope=?""", (project, source, scope.identity)).fetchone()
            history = db.execute("""SELECT body FROM snapshot_history_v2 WHERE project=? AND source=? AND scope=?
                                    ORDER BY generation""", (project, source, scope.identity)).fetchall()
        if not row:
            return output
        current, started, error, good, observed, body = row
        payload = json.loads(body) if body is not None else None
        if payload is not None:
            if source == "sonar":
                in_scope = payload.get("component") == scope.sonar and payload.get("branch") == scope.target
            else:
                in_scope = payload.get("repo") == scope.repo and payload.get("target") == scope.target
            if not in_scope:
                return output
            payload = _public_payload(source, payload, history, scope)
        now = time.time() if now is None else now
        status = _snapshot_status(current, started, error, good, observed, now=now, max_age=max_age)
        output.update(status=status, generation=current, good_generation=good,
                      observed_at=_utc(observed) if observed is not None else None,
                      last_error=error, data=payload)
    except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error):
        return output
    return output


# Only explicitly projected fields leave the collector. Private
# cursors, issue history and mixed-project page counts stay local.
PUBLIC_FIELDS = {
    "github_ready": ("repo","target","scoped_issue_count","items","authority"),
    "github_checks": ("repo","target","head","observed_at","protected","effective_rules","rules_visible","runs",
                      "codeql","codecov","scorecard","authority"),
    "github_repo": ("repo","target","since","open_issues","open_pull_requests","merged_pull_requests_30d",
                    "commits_30d","pushed_at","authority"),
    "sonar": ("component","branch","analysis_at","analysis_id","revision","metrics","unavailable_metrics","authority"),
}


def _public_payload(source, payload, history, scope):
    public = {k:payload[k] for k in PUBLIC_FIELDS[source] if k in payload}
    if source=="sonar":
        public.update(sonar_detail(payload))
        bodies=[json.loads(body) for (body,) in history]
        public["open_issues"]=sonar_open_issues(bodies, scope)
        public["new_findings"]=sonar_new_findings(bodies, scope)
        public["complexity"]=sonar_complexity(bodies, scope)
        public["baseline_finding_ids"]=sonar_baseline_finding_ids(bodies, scope)
    if source=="github_checks":
        nightly=payload.get("nightly")
        if (isinstance(nightly,dict) and nightly.get("context")=="server/nightly"
                and nightly.get("revision")==public.get("head") and nightly.get("state") in ("pending","success","error","failure")):
            public["nightly"]={k:nightly[k] for k in ("context","state","revision","id","updated_at")}
    return public


def _snapshot_status(current, started, error, good, observed, *, now, max_age):
    """A scan in progress reads refreshing; otherwise the last good generation is fresh, stale or absent."""
    refreshing = current != good and not error and 0 <= now - started <= MAX_SCAN_AGE
    fresh = observed is not None and 0 <= now - observed <= max_age
    if refreshing and (fresh or good is None):
        return "refreshing"
    if good is None:
        return "unavailable"
    return "fresh" if fresh and current == good and not error else "stale"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Reader:
    def __init__(self, scope, credential, *, authorize, opener=None):
        self.scope, self.credential, self.authorize = scope, credential, authorize
        self.opener = opener or build_opener(ProxyHandler({}), _NoRedirect())

    def _request(self, host, path, *, query=None):
        if (host not in ("api.github.com", "sonarcloud.io", "api.codecov.io", "api.securityscorecards.dev")
                or not path.startswith("/") or path.startswith("//")):
            raise Incomplete("Outside registered provider")
        # Codecov and Scorecard are public, credential-free sub-reads of the github_checks enrollment.
        source = ("sonar" if host == "sonarcloud.io" else "github_checks" if query is None
                  else "github_repo" if query["query"] == _REPOSITORY else "github_ready")
        if not self.authorize(self.scope, source):
            raise Incomplete("Provider connection revoked")
        url = "https://" + host + path
        headers = {"User-Agent": "Gemba-V2-passive-reader", "Accept": "application/json"}
        if host == "api.github.com":
            headers.update(self._github_headers(graphql=query is not None))
        if query is not None:
            if host != "api.github.com" or path != "/graphql" or query["query"] not in (_INVENTORY, _REMOVED, _REPOSITORY):
                raise Incomplete("Unregistered GraphQL operation")
            headers["Content-Type"] = "application/json"
        req = Request(url, data=json.dumps(query).encode() if query is not None else None, headers=headers)
        with self.opener.open(req, timeout=15) as response:
            if response.geturl() != url or response.status != 200:
                raise Incomplete("Unexpected provider response")
            buf = response.read(MAX_BYTES + 1)
            if len(buf) > MAX_BYTES:
                raise Incomplete("Provider response exceeds bound")
            return json.loads(buf), response.headers

    def _github_headers(self, *, graphql):
        """A GraphQL read needs the enrolled token; a REST read uses it when one is enrolled."""
        headers = {}
        token = self.credential(self.scope)
        if not token and graphql:
            raise MissingCredential(NEEDS_GITHUB_TOKEN)
        if token is not None:
            if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._=-]{1,1024}", token):
                raise Incomplete("Invalid enrolled credential")
            headers["Authorization"] = "Bearer " + token
        headers["X-GitHub-Api-Version"] = "2022-11-28"
        return headers

    def get(self, endpoint, *, paginate=False):
        repo = self.scope.repo
        branch = quote(self.scope.target, safe="")
        codeql = f"ref=refs/heads/{branch}&tool_name=CodeQL"
        latest_analysis = f"repos/{repo}/code-scanning/analyses?{codeql}&per_page=1"
        open_alerts = f"repos/{repo}/code-scanning/alerts?{codeql}&state=open&per_page=100"
        exact = {f"repos/{repo}", f"repos/{repo}/branches/{branch}", f"repos/{repo}/rules/branches/{branch}", latest_analysis}
        check_path = re.fullmatch(re.escape(f"repos/{repo}/commits/") +
                                  r"([a-f0-9]{40}|[a-f0-9]{64})/check-runs\?per_page=100", endpoint)
        status_path = re.fullmatch(re.escape(f"repos/{repo}/commits/") +
                                   r"([a-f0-9]{40}|[a-f0-9]{64})/status\?per_page=100", endpoint)
        paged = bool(check_path) or endpoint == open_alerts
        if (not paged and not status_path and endpoint not in exact) or paginate != paged:
            raise Incomplete("Endpoint outside registered source")
        pages = []
        for page in range(1, MAX_PAGES + 1):
            path = "/"+endpoint + (f"&page={page}" if paginate else "")
            result, headers = self._request("api.github.com", path)
            if not paginate:
                # Analyses are listed newest first, so the first page alone holds the latest one.
                if 'rel="next"' in headers.get("Link", "") and endpoint != latest_analysis:
                    raise Incomplete("Uncollected scope pages")
                return result
            pages.append(result)
            if 'rel="next"' not in headers.get("Link", ""):
                return pages
        raise Incomplete("Check pagination exceeds bound")

    def graphql(self, query, variables):
        body, _ = self._request("api.github.com", "/graphql", query={"query": query, "variables": variables})
        if body.get("errors") or not isinstance(body.get("data"), dict):
            raise Incomplete("Incomplete graph data")
        return body["data"]

    def sonar_gate(self,analysis_id):
        rows=self.sonar_get("project_analyses/search",{"project":self.scope.sonar,"branch":self.scope.target,"ps":1})
        if not isinstance(analysis_id,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}",analysis_id) or rows["analyses"][0]["key"]!=analysis_id:
            raise Incomplete("Unregistered or stale Sonar gate")
        return self._request("sonarcloud.io","/api/qualitygates/project_status?"+urlencode({"analysisId":analysis_id}))[0]

    def sonar_get(self, path, params):
        if path not in ("project_analyses/search", "measures/component", "measures/component_tree", "project_branches/list",
                        "issues/search") or (path != "project_branches/list" and params.get("branch") != self.scope.target):
            raise Incomplete("Unregistered Sonar source")
        if path=="issues/search" and (
                set(params)!={"componentKeys","branch","statuses","p","ps"} or params["statuses"]!=",".join(FINDING_STATUSES)
                or type(params["p"]) is not int or not 1<=params["p"]<=10 or params["ps"]!=500):
            raise Incomplete("Unregistered findings query")
        if path=="measures/component_tree" and (
                set(params)!={"component","branch","metricKeys","qualifiers","strategy","p","ps"}
                or params["metricKeys"]!="complexity,cognitive_complexity" or params["qualifiers"]!="FIL"
                or params["strategy"]!="leaves" or type(params["p"]) is not int or not 1<=params["p"]<=10 or params["ps"]!=500):
            raise Incomplete("Unregistered file inventory query")
        if params.get("project", params.get("component", params.get("componentKeys"))) != self.scope.sonar:
            raise Incomplete("Unregistered Sonar component")
        return self._request("sonarcloud.io", "/api/" + path + "?" + urlencode(params))[0]

    def codecov_branch(self):
        owner, name = self.scope.repo.split("/")
        branch = quote(self.scope.target, safe="")
        return self._request("api.codecov.io", f"/api/v2/github/{owner}/repos/{name}/branches/{branch}/")[0]

    def scorecard(self):
        return self._request("api.securityscorecards.dev", f"/projects/github.com/{self.scope.repo}")[0]


_ISSUE = """id number title state updatedAt repository { id nameWithOwner } assignees(first:100) { totalCount nodes { id } pageInfo { hasNextPage } }"""
_INVENTORY = """
query GembaInventory($org:String!, $repo:String!, $n:Int!, $after:String) {
  repository(owner:$org,name:$repo) { id nameWithOwner }
  organization(login:$org) { login projectV2(number:$n) { id number updatedAt items(first:100,after:$after) {
    totalCount pageInfo { hasNextPage endCursor }
    nodes { id updatedAt isArchived fieldValueByName(name:"Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
      content { __typename ... on Issue { %s } } }
  } } }
}""" % _ISSUE

_REMOVED = """
query ConfirmEligibility($ids:[ID!]!) {
  nodes(ids:$ids) { __typename ... on Issue { %s
    projectItems(first:100) { pageInfo { hasNextPage }
      nodes { id updatedAt isArchived project { id }
        fieldValueByName(name:"Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } } }
    }
  } }
}""" % _ISSUE


def _eligible(scope, issue, item):
    if issue["repository"]["nameWithOwner"].casefold() != scope.repo.casefold():
        return False
    if (type(item["isArchived"]) is not bool or type(issue["assignees"]["totalCount"]) is not int
        or issue["assignees"]["totalCount"] < 0 or issue["state"] not in ("OPEN", "CLOSED")):
        raise Incomplete("Incomplete eligibility evidence")
    return (not item["isArchived"] and issue["state"] == "OPEN" and issue["assignees"]["totalCount"] == 0
            and (item["fieldValueByName"] or {}).get("name") == "Ready")


def _evidence(scope, issue, item):
    assignees = issue["assignees"]
    identities = sorted(a["id"] for a in assignees["nodes"])
    if (assignees["pageInfo"]["hasNextPage"] is not False or len(identities) != assignees["totalCount"]
            or len(set(identities)) != len(identities)):
        raise Incomplete("Incomplete assignee evidence")
    issue_time = _seconds(issue["updatedAt"])
    if issue_time > time.time() + 60:
        raise Incomplete("Future issue observation")
    # Persist only the hash of relevant attributes, never account identifiers.
    fingerprint = hashlib.sha256(json.dumps([issue["number"],issue["state"],issue["title"],identities]).encode()).hexdigest()
    fact = dict(issue_at=issue_time, issue_hash=fingerprint, member=item is not None)
    if item is not None:
        changed = _seconds(item["updatedAt"])
        if changed > time.time() + 60:
            raise Incomplete("Future item observation")
        status = (item["fieldValueByName"] or {}).get("name")
        fact.update(item_at=changed, item_signature=[item["id"],item["isArchived"],status],
                    eligible=_eligible(scope, issue, item))
    return fact


def _nonregressing(before, current):
    for stamp, value in (("issue_at", "issue_hash"), ("item_at", "item_signature")):
        if stamp in before and stamp in current and (
            current[stamp] < before[stamp] or current[stamp] == before[stamp] and current[value] != before[value]
        ):
            raise Incomplete("Source data regressed or changed at an ambiguous timestamp")
    if not before["member"] and current["member"] and current["item_at"] <= before["removed_at"]:
        raise Incomplete("Membership reappearance is older than its verified removal")


def _inventory_page(scope, owner, answer, stable):
    """The identity of the scanned project and the items of one page, inside the registered scope.
    The identity must equal the stable identity of the earlier pages."""
    repository, org = answer["repository"], answer["organization"]
    project = org["projectV2"]
    if (repository["nameWithOwner"].casefold() != scope.repo.casefold() or org["login"].casefold() != owner.casefold()
            or project["number"] != scope.project_number):
        raise Incomplete("Outside scope")
    items = project["items"]
    identity = (repository["id"], project["id"], project["updatedAt"], items["totalCount"])
    if (not all(identity[:3]) or type(identity[3]) is not int or identity[3] < 0
            or (stable is not None and stable != identity)):
        raise Incomplete("Project changed during scan")
    if not isinstance(items["nodes"], list) or len(items["nodes"]) > 100:
        raise Incomplete("Invalid project page")
    return identity, items


def _record_item(scope, repo_id, item, facts, found):
    """Add the evidence of an issue of this repository to facts, and add it to found when it is eligible."""
    issue = item["content"]
    if issue is None or issue["__typename"] == "RedactedProjectV2ItemContent":
        raise Incomplete("Project content inaccessible")
    if issue["__typename"] != "Issue" or issue["repository"]["nameWithOwner"].casefold() != scope.repo.casefold():
        return
    n, key = issue["number"], issue["id"]
    if issue["repository"]["id"] != repo_id or not key or key in facts or type(n) is not int or n <= 0:
        raise Incomplete("Ambiguous issue identity")
    if not isinstance(issue["title"], str) or not issue["title"] or len(issue["title"]) > 1024:
        raise Incomplete("Missing or unbounded issue title")
    facts[key] = _evidence(scope, issue, item)
    if facts[key]["eligible"]:
        found[key] = dict(id=key, number=n, title=issue["title"], url=f"https://github.com/{scope.repo}/issues/{n}")


def _inventory_pass(scope, api):
    owner, repo = scope.repo.split("/")
    stable = None
    seen, cursors, found, facts = set(), set(), {}, {}
    cursor = None
    for page in range(1, MAX_PAGES + 1):
        answer = api.graphql(_INVENTORY, dict(org=owner, repo=repo, n=scope.project_number, after=cursor))
        identity, items = _inventory_page(scope, owner, answer, stable)
        stable = identity
        for item in items["nodes"]:
            if not item["id"] or item["id"] in seen:
                raise Incomplete("Duplicate or missing item")
            seen.add(item["id"])
            _record_item(scope, identity[0], item, facts, found)
        info = items["pageInfo"]
        if info["hasNextPage"] is False:
            if len(seen) != identity[3]:
                raise Incomplete("Project page count mismatch")
            return identity, found, facts
        cursor = info["endCursor"]
        if info["hasNextPage"] is not True or not cursor or cursor in cursors:
            raise Incomplete("Unstable project cursor")
        cursors.add(cursor)
    raise Incomplete("Project inventory exceeds page bound")


def _removed_issue(scope, issue, repo_id, project_id, previous, facts):
    """The evidence of an issue that left the inventory or left Ready. A removal keeps the time it was verified."""
    key = issue["id"]
    if (issue["__typename"] != "Issue" or issue["repository"]["id"] != repo_id
            or issue["repository"]["nameWithOwner"].casefold() != scope.repo.casefold()):
        raise Incomplete("An issue changed scope")
    membership = issue["projectItems"]
    members = [i for i in membership["nodes"] if i["project"]["id"] == project_id]
    if membership["pageInfo"]["hasNextPage"] is not False or len(members) > 1:
        raise Incomplete("A removed issue has incomplete membership")
    observed = _evidence(scope, issue, members[0] if members else None)
    _nonregressing(previous[key], observed)
    if observed.get("eligible") or (key in facts and facts[key] != observed) or (key not in facts and members):
        raise Incomplete("Removal readback disagrees with project inventory")
    if not members:
        observed["removed_at"] = max(time.time(), previous[key].get("item_at", 0))
    return observed


def ready(scope, api, prior):
    identity, found, facts = _inventory_pass(scope, api)
    if (identity, found, facts) != _inventory_pass(scope, api):
        raise Incomplete("Project inventory drifted during scan")
    repo_id, project_id, updated_at, _ = identity
    project_at = _seconds(updated_at)
    if project_at > time.time() + 60:
        raise Incomplete("Future project observation")
    if prior and ((prior["repo_id"], prior["project_id"]) != (repo_id, project_id) or prior["project_at"] > project_at):
        raise Incomplete("Registered scope changed or upstream observation regressed")
    previous = prior.get("facts", {})
    scoped_issue_count = len(facts)
    for key in facts.keys() & previous.keys():
        _nonregressing(previous[key], facts[key])

    # Recheck an eligible item leaving Ready as well as any member vanishing
    # entirely. Retain negative evidence so older pages cannot resurrect it.
    missing = {k for k, f in previous.items() if f["member"] and k not in facts}
    missing.update(k for k, f in previous.items() if f.get("eligible") and k not in found)
    for key in previous.keys() - facts.keys() - missing:
        facts[key] = previous[key]  # already verified tombstone
    while missing:
        ids = sorted(missing)[:50]
        missing.difference_update(ids)
        nodes = api.graphql(_REMOVED, {"ids": ids})["nodes"]
        if len(nodes) != len(ids) or {n["id"] for n in nodes if n} != set(ids):
            raise Incomplete("A missing issue could not be verified")
        for issue in nodes:
            facts[issue["id"]] = _removed_issue(scope, issue, repo_id, project_id, previous, facts)
    return dict(repo=scope.repo, target=scope.target, repo_id=repo_id, project_id=project_id, project_at=project_at,
                facts=facts, scoped_issue_count=scoped_issue_count, items=sorted(found.values(), key=lambda x:x["number"]),
                authority="Observed Ready, open and unassigned. Claims are not checked and no work is authorized.")


def nightly_status(api,scope,head,repo_id):
    """Observe only the registered commit context. An absent or unreadable run is unknown."""
    try:
        data=api.get(f"repos/{scope.repo}/commits/{head}/status?per_page=100")
        if data["sha"]!=head or data["repository"]["id"]!=repo_id or data["repository"]["full_name"].casefold()!=scope.repo.casefold():
            return None
        rows=data["statuses"]
        if not isinstance(rows,list) or not 0<=len(rows)<=100:
            return None
        matches=[row for row in rows if row.get("context")=="server/nightly"]
        if len(matches)!=1:
            return None
        row=matches[0]
        if (row["state"] not in ("pending","success","error","failure") or type(row["id"]) is not int or row["id"]<1 or
                not 0<_seconds(row["updated_at"])<=time.time()+60):
            return None
        return {"context":"server/nightly","revision":head,"id":row["id"],"state":row["state"],"updated_at":row["updated_at"]}
    except (KeyError,ValueError,TypeError,OSError,AttributeError,IndexError):
        return None


# GitHub's own severity scale for code scanning: security severity when the rule has one, else the rule severity.
CODEQL_SEVERITIES = ("critical", "high", "medium", "low", "error", "warning", "note", "none")


def codeql_alerts(scope, api):
    """Open CodeQL alerts on the target branch, counted by severity. PRD 236: a current zero requires a
    completed eligible scan, so the branch must have a latest CodeQL analysis that reported no error."""
    ref = f"ref=refs/heads/{quote(scope.target, safe='')}&tool_name=CodeQL"
    latest = api.get(f"repos/{scope.repo}/code-scanning/analyses?{ref}&per_page=1")[0]
    if latest["ref"] != f"refs/heads/{scope.target}" or latest["tool"]["name"] != "CodeQL" or latest["error"]:
        raise Incomplete("No completed CodeQL analysis of the target branch")
    alerts_path = f"repos/{scope.repo}/code-scanning/alerts?{ref}&state=open&per_page=100"
    pages = api.get(alerts_path, paginate=True)
    if len(pages) > 1 and api.get(alerts_path, paginate=True) != pages:
        raise Incomplete("CodeQL alerts changed across pages")
    counts = {}
    numbers = set()
    for alert in (alert for page in pages for alert in page):
        level = alert["rule"].get("security_severity_level") or alert["rule"].get("severity")
        if (alert["state"] != "open" or alert["tool"]["name"] != "CodeQL" or level not in CODEQL_SEVERITIES
                or alert["number"] in numbers):
            raise Incomplete("Out-of-scope, repeated or invalid CodeQL alert")
        numbers.add(alert["number"])
        counts[level] = counts.get(level, 0) + 1
    return {"analysis_at": _utc(_seconds(latest["created_at"])), "revision": _sha(latest["commit_sha"]),
            "open_total": len(numbers), "open_by_severity": {k: counts[k] for k in CODEQL_SEVERITIES if k in counts}}


def codecov_coverage(scope, api):
    """Codecov's coverage total for the latest reported commit of the target branch."""
    branch = api.codecov_branch()
    head = branch["head_commit"]
    coverage = head["totals"]["coverage"]
    if branch["name"] != scope.target or type(coverage) not in (int, float) or not 0 <= coverage <= 100:
        raise Incomplete("No Codecov coverage total for the target branch")
    return {"coverage": float(coverage), "revision": _sha(head["commitid"]), "measured_at": _utc(_seconds(head["timestamp"]))}


def scorecard_score(scope, api):
    """The OpenSSF Scorecard score published for the repository. Scorecard scores the default branch."""
    card = api.scorecard()
    score = card["score"]
    if (card["repo"]["name"].casefold() != f"github.com/{scope.repo}".casefold()
            or type(score) not in (int, float) or not 0 <= score <= 10):
        raise Incomplete("No Scorecard score for the repository")
    return {"score": float(score), "revision": _sha(card["repo"]["commit"]), "scored_at": _utc(_seconds(card["date"]))}


def unknown_unless_read(read, scope, api):
    """A sub-read that cannot be read whole is unknown (None): it never fails the feed and is never a zero."""
    try:
        return read(scope, api)
    except (KeyError, ValueError, TypeError, OSError, AttributeError, IndexError, HTTPException):
        return None


def checks(scope, api, prior):
    repo_path = f"repos/{scope.repo}"
    def repo_id():
        row = api.get(repo_path)
        if row["full_name"].casefold() != scope.repo.casefold() or type(row["id"]) is not int:
            raise Incomplete("GitHub repository identity mismatch")
        return row["id"]
    ident = repo_id()
    if prior and ident != prior["repo_id"]:
        raise Incomplete("Repository identity changed")
    encoded = quote(scope.target, safe="")
    rules_path = f"{repo_path}/rules/branches/{encoded}"
    captured = {}
    def read_rules():
        try:
            return api.get(rules_path)
        except HTTPError as error:
            if error.code not in (401, 403, 404):
                raise
            return None  # rules can require more access than public checks
    def get(path, *, paginate=False):
        if path == rules_path:
            captured["rules"] = read_rules()
            return captured["rules"] or []
        val = api.get(path, paginate=paginate)
        if path.endswith(f"/branches/{encoded}") and path != rules_path:
            if val["name"] != scope.target or type(val["protected"]) is not bool:
                raise Incomplete("Unexpected GitHub branch")
        if paginate and len(val) > 1:
            # The Check Runs endpoint is not a historical transaction. Across
            # pages even the same head may acquire, retry or complete a run.
            # Recheck the full result before publishing a multi-page observation.
            if api.get(path, paginate=True) != val:
                raise Incomplete("Check runs changed across pages")
        return val
    result = probe_github(scope.repo, scope.target, get=get)
    if read_rules() != captured["rules"] or repo_id() != ident:
        raise Incomplete("Effective rules or repository changed")
    rules_visible = captured["rules"] is not None
    if not rules_visible:
        result["effective_rules"] = None
    nightly=nightly_status(api,scope,result["head"],ident)
    branch_now=api.get(f"{repo_path}/branches/{encoded}")
    if branch_now.get("name")!=scope.target or branch_now["commit"]["sha"]!=result["head"]:
        raise Incomplete("Branch changed during nighttime status observation")
    return dict(result, repo_id=ident, rules_visible=rules_visible, nightly=nightly,
                codeql=unknown_unless_read(codeql_alerts, scope, api),
                codecov=unknown_unless_read(codecov_coverage, scope, api),
                scorecard=unknown_unless_read(scorecard_score, scope, api),
                authority="Observed check runs, the registered nightly context and effective branch rules. "
                "Additional status contexts and classic protection remain outside this observation.")


_REPOSITORY = """
query GembaRepository($owner:String!, $name:String!, $ref:String!, $since:GitTimestamp!, $merged:String!) {
  repository(owner:$owner,name:$name) { nameWithOwner pushedAt
    issues(states:OPEN) { totalCount }
    pullRequests(states:OPEN) { totalCount }
    ref(qualifiedName:$ref) { target { ... on Commit { history(since:$since) { totalCount } } } }
  }
  search(query:$merged, type:ISSUE, first:1) { issueCount }
}"""


def repository(scope, api, prior):
    """A few plain counts for the registered repository, all from one read."""
    # A whole UTC day, so the window (and the stored history) moves once a day, not on every read.
    since = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()
    owner, name = scope.repo.split("/")
    data = api.graphql(_REPOSITORY, dict(owner=owner, name=name, ref="refs/heads/" + scope.target, since=since + "T00:00:00Z",
                                         merged=f"repo:{scope.repo} is:pr is:merged merged:>={since}"))
    repo = data["repository"]
    if repo["nameWithOwner"].casefold() != scope.repo.casefold():
        raise Incomplete("GitHub repository identity mismatch")
    counts = dict(open_issues=repo["issues"]["totalCount"], open_pull_requests=repo["pullRequests"]["totalCount"],
                  merged_pull_requests_30d=data["search"]["issueCount"],
                  commits_30d=repo["ref"]["target"]["history"]["totalCount"])
    if any(type(n) is not int or n < 0 for n in counts.values()):
        raise Incomplete("Unexpected repository counts")
    _seconds(repo["pushedAt"])
    return dict(counts, repo=scope.repo, target=scope.target, since=since, pushed_at=repo["pushedAt"],
                authority="Counts GitHub reported in one read. Commits are on the registered branch; "
                "merged pull requests and commits count from the start of the day shown.")


def sonar_detail(payload):
    files=_stored_files(payload)
    gate=_stored_gate(payload.get("quality_gate"))
    findings=payload.get("findings")
    findings=[sonar_finding(row) for row in findings] if isinstance(findings,list) and len(findings)<=5000 else None
    return {"files":files,"quality_gate":gate,"findings":None if findings is None or None in findings else findings}


def _stored_files(payload):
    """The stored file list of an analysis with a commit revision, or None when any row is out of shape."""
    from gemba.measures.analytics import _path
    files=payload.get("files")
    revision=payload.get("revision")
    if not (isinstance(files,list) and len(files)<=5000 and isinstance(revision,str)
            and re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}",revision)):
        return None
    seen=set()
    rows=[]
    for row in files:
        try:
            path=str(_path(row["path"]))
        except (KeyError,TypeError,ValueError):
            return None
        values={k:row.get(k) for k in ("cyclomatic","cognitive")}
        if (path in seen or len(path)>500 or any(ord(c)<32 for c in path) or
                any(v is not None and (type(v) is not int or not 0<=v<10**12) for v in values.values())):
            return None
        rows.append({"path":path,**values})
        seen.add(path)
    return rows


def _stored_gate(record):
    """The stored quality gate, read again with the gate rules, or None when it is out of shape."""
    if not (isinstance(record,dict) and isinstance(record.get("conditions"),list) and len(record["conditions"])<=128):
        return None
    try:
        return gate_conditions({"projectStatus":{"status":record["state"],"conditions":[
            {**{k:c[k] for k in ("status","comparator","errorThreshold","actualValue")},"metricKey":c["metric"]}
            for c in record["conditions"]]}})
    except (KeyError,ValueError,TypeError):
        return None


def scope_status(feed):
    """PRD 236: the selected scope reads Complete, Partial, Stale or Access denied, never a fifth state."""
    if feed["status"] == "access denied":
        return "Access denied"
    if feed["status"] == "stale":
        return "Stale"
    data = feed["data"]
    if data is None:
        return "Partial"  # No completed scan yet, so nothing it would report is known.
    if feed["source"] == "sonar":
        return "Complete" if not data.get("unavailable_metrics") and data.get("findings") is not None else "Partial"
    return "Partial" if data.get("rules_visible") is False else "Complete"


def sonar_open_issues(bodies, scope):
    """Open issues (bugs + vulnerabilities + code smells) at each recorded analysis of the scope's component and
    branch, oldest first, as [analysis time in UTC, count]. The count is None when the analysis left one out."""
    by_analysis = {}
    for body in bodies:
        # A record without an analysis time cannot be placed on the chart.
        if body.get("component") != scope.sonar or body.get("branch") != scope.target or not body.get("analysis_at"):
            continue
        metrics = body.get("metrics") or {}
        parts = [metrics.get(k) for k in ("bugs", "vulnerabilities", "code_smells")]
        # A later record of the same analysis (new files or gate) replaces the earlier one.
        by_analysis[_utc(_seconds(body["analysis_at"]))] = None if None in parts else int(sum(parts))
    return [[at, n] for at, n in by_analysis.items()]


def sonar_complexity(bodies, scope):
    """Cyclomatic and cognitive complexity with the line count at each recorded analysis of the scope's component and
    branch, oldest first, as [analysis time in UTC, cyclomatic, cognitive, ncloc]. A missing measure is None."""
    by_analysis = {}
    for body in bodies:
        if body.get("component") != scope.sonar or body.get("branch") != scope.target or not body.get("analysis_at"):
            continue
        metrics = body.get("metrics") or {}
        # A later record of the same analysis replaces the earlier one.
        by_analysis[_utc(_seconds(body["analysis_at"]))] = [metrics.get(k) for k in ("complexity", "cognitive_complexity", "ncloc")]
    return [[at, *values] for at, values in by_analysis.items()]


def sonar_baseline_finding_ids(bodies, scope):
    """The finding IDs in the first complete finding list recorded for the scope's component and branch, oldest
    record first, or None before one is recorded. As in sonar_new_findings, that list shows what was already open."""
    for body in bodies:
        if body.get("component") == scope.sonar and body.get("branch") == scope.target and isinstance(body.get("findings"), list):
            return [f["id"] for f in body["findings"]]
    return None


def sonar_new_findings(bodies, scope):
    """Distinct new findings at each recorded analysis of the scope's component and branch, oldest first, as
    [analysis time in UTC, new findings, ncloc or None]. A finding is new at the analysis where its stable ID first
    appears. An analysis has a row only when it and the analysis before it both have a complete finding list, so each
    count covers exactly one analysis; the first complete list only shows what was already open."""
    seen, previous_complete, rows = set(), False, []
    for at, (findings, ncloc) in _findings_by_analysis(bodies, scope).items():
        if findings is None:
            previous_complete = False
            continue
        ids = {f["id"] for f in findings}
        if previous_complete:
            rows.append([at, len(ids - seen), ncloc])
        seen |= ids
        previous_complete = True
    return rows


def _findings_by_analysis(bodies, scope):
    """The finding list (or None) and the ncloc (or None) of each analysis of the scope, oldest first."""
    by_analysis = {}
    for body in bodies:
        if body.get("component") != scope.sonar or body.get("branch") != scope.target or not body.get("analysis_at"):
            continue
        at = _utc(_seconds(body["analysis_at"]))
        findings = body.get("findings")
        # A later record of the same analysis replaces the earlier one, unless it lost the finding list.
        if isinstance(findings, list) or at not in by_analysis:
            ncloc = (body.get("metrics") or {}).get("ncloc")
            by_analysis[at] = (findings if isinstance(findings, list) else None,
                               ncloc if isinstance(ncloc, (int, float)) and ncloc > 0 else None)
    return by_analysis


# SonarCloud is the scanner of record, by the owner's decision. A finding is an open Sonar issue.
FINDING_STATUSES = ("OPEN", "CONFIRMED", "REOPENED")
FINDING_SEVERITIES = ("BLOCKER", "CRITICAL", "MAJOR", "MINOR", "INFO")


def sonar_finding(row):
    """One open finding with its stable ID (the Sonar issue key), rule, severity, status and first-seen time, or
    None when the record does not have that shape."""
    try:
        finding = dict(id=row["id"], rule=row["rule"], severity=row.get("severity"), status=row["status"],
                       first_seen=_utc(_seconds(row["first_seen"])))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if (not isinstance(finding["id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", finding["id"])
            or not isinstance(finding["rule"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}:[A-Za-z0-9_.-]{1,128}", finding["rule"])
            or finding["severity"] not in FINDING_SEVERITIES + (None,) or finding["status"] not in FINDING_STATUSES):
        return None
    return finding


def sonar_findings(scope, api):
    """Every open finding on the scope's branch, or Incomplete when the list cannot be read whole."""
    found = {}
    expected = None
    for page in range(1, 11):
        data = api.sonar_get("issues/search", {"componentKeys": scope.sonar, "branch": scope.target,
                                               "statuses": ",".join(FINDING_STATUSES), "p": page, "ps": 500})
        total = data["paging"]["total"]
        if type(total) is not int or not 0 <= total <= 5000 or expected not in (None, total):
            raise Incomplete("Sonar findings changed or exceed their qualified size")
        expected = total
        for row in data["issues"]:
            # Sonar reports a sub-component key; the project must still be the registered one.
            finding = sonar_finding(dict(row, id=row.get("key"), first_seen=row.get("creationDate")))
            if row.get("project") != scope.sonar or finding is None or finding["id"] in found:
                raise Incomplete("Out-of-scope, repeated or invalid Sonar finding")
            found[finding["id"]] = finding
        if len(found) == expected:
            return list(found.values())
        if not data["issues"]:
            raise Incomplete("Partial Sonar findings page")
    raise Incomplete("Sonar findings exceed the registered page limit")


def sonar_files(scope, api):
    """The named analysis supplies the inventory, including records with unavailable measures."""
    from gemba.measures.analytics import _path
    found={}
    ids=set()
    expected=None
    size=500
    for page in range(1,11):
        data=api.sonar_get("measures/component_tree",{"component":scope.sonar,"branch":scope.target,
              "metricKeys":"complexity,cognitive_complexity","qualifiers":"FIL","strategy":"leaves","p":page,"ps":size})
        base=data["baseComponent"]; paging=data["paging"]; rows=data["components"]
        if (base["key"]!=scope.sonar or base.get("branch",scope.target)!=scope.target or base["qualifier"]!="TRK" or
                paging["pageIndex"]!=page or paging["pageSize"]!=size or type(paging["total"]) is not int or
                not 0<=paging["total"]<=5000 or expected is not None and paging["total"]!=expected):
            raise Incomplete("Sonar file inventory changed or exceeds its qualified size")
        expected=paging["total"]
        if not isinstance(rows,list) or len(rows)!=min(size,expected-len(found)):
            raise Incomplete("Partial Sonar page")
        for row in rows:
            path=str(_path(row["path"]))
            if (len(path)>500 or any(ord(c)<32 for c in path) or row["key"]!=scope.sonar+":"+path or
                    row["qualifier"]!="FIL" or row["branch"]!=scope.target or path in found or not row["id"] or row["id"] in ids):
                raise Incomplete("Out-of-scope or repeated Sonar file")
            ids.add(row["id"])
            values=_file_measures(row)
            found[path]={"path":path,"cyclomatic":values.get("complexity"),"cognitive":values.get("cognitive_complexity")}
        if len(found)==expected:
            return list(found.values())
    raise Incomplete("Sonar inventory exceeds the registered page limit")


def _file_measures(row):
    """The complexity points of one file. A measure without a value is unknown (None)."""
    values={}
    for m in row.get("measures",[]):
        name=m["metric"]
        if name not in ("complexity","cognitive_complexity") or name in values:
            raise Incomplete("Unexpected file measure")
        v=m.get("value")
        if v is not None and (not isinstance(v,str) or not re.fullmatch(r"[0-9]{1,12}",v)):
            raise Incomplete("Invalid file complexity points")
        values[name]=int(v) if v is not None else None
    return values


def gate_conditions(response):
    gate=response["projectStatus"]
    if gate["status"] not in ("OK","WARN","ERROR","NONE") or not isinstance(gate["conditions"],list) or len(gate["conditions"])>128:
        raise Incomplete("Invalid quality gate")
    rows=[]
    seen=set()
    for row in gate["conditions"]:
        key=row["metricKey"]
        if (not isinstance(key,str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,95}",key) or key in seen or
                row["status"] not in ("OK","WARN","ERROR","NO_VALUE") or row["comparator"] not in ("GT","LT","EQ","NE")):
            raise Incomplete("Invalid or duplicate quality condition")
        seen.add(key)
        vals={name:row.get(name) for name in ("errorThreshold","actualValue")}
        if any(val is not None and (not isinstance(val,str) or not re.fullmatch(r"-?[0-9]{1,12}(?:[.][0-9]{1,12})?",val))
               for val in vals.values()):
            raise Incomplete("Unexpected quality gate values")
        rows.append(dict(metric=key,status=row["status"],comparator=row["comparator"],**vals))
    return {"state":gate["status"],"conditions":rows}

def sonar(scope, api, prior):
    def analysis():
        result = api.sonar_get("project_analyses/search", {"project": scope.sonar, "branch": scope.target, "ps": 1})
        latest = result["analyses"][0]
        when = _seconds(latest["date"])
        if when > time.time() + 60 or not latest["key"]:
            raise Incomplete("Invalid Sonar analysis")
        return latest["key"], latest["date"], _sha(latest["revision"]) if latest.get("revision") else None
    key, date, revision = analysis()
    raw = api.sonar_get("measures/component", {"component": scope.sonar, "branch": scope.target, "metricKeys": ",".join(METRICS)})
    comp = raw["component"]
    branch = _sonar_branch(scope, api, comp, date)
    if comp["key"] != scope.sonar or branch != scope.target or analysis() != (key, date, revision):
        raise Incomplete("Mixed Sonar analysis")
    if prior and _seconds(date) < _seconds(prior["analysis_at"]):
        raise Incomplete("Sonar analysis regressed")
    metrics = _sonar_metrics(comp)
    files = _analysis_files(scope, api, prior, key, date, revision)
    try:
        quality_gate=gate_conditions(api.sonar_gate(key))
    except (KeyError,TypeError,ValueError,OSError,IndexError):
        quality_gate=None
    try:
        findings=sonar_findings(scope,api)
    except (KeyError,TypeError,ValueError,OSError,IndexError):
        findings=None
    if analysis()!=(key,date,revision):
        raise Incomplete("Sonar revision changed during file observation")
    return dict(component=scope.sonar, branch=scope.target, analysis_at=date, analysis_id=key,files=files,quality_gate=quality_gate,
                findings=findings,
                revision=revision, metrics=metrics, unavailable_metrics=sorted(set(METRICS)-metrics.keys()),
                authority="Measures of the named Sonar analysis only; observation time is not analysis time.")


def _sonar_branch(scope, api, comp, date):
    branch = comp.get("branch")
    if branch is not None:
        return branch
    # Some SonarCloud responses omit the branch in the component projection.
    # Do not infer it from the default: independently check the named branch
    # and its latest analysis timestamp in the component's branch catalog.
    branches = api.sonar_get("project_branches/list", {"project": scope.sonar})["branches"]
    matches = [b for b in branches if b["name"] == scope.target]
    if len(matches) == 1 and _seconds(matches[0]["analysisDate"]) == _seconds(date):
        return scope.target
    return None


def _sonar_metrics(comp):
    metrics = {}
    for m in comp["measures"]:
        k = m["metric"]
        if k not in METRICS or k in metrics:
            raise Incomplete("Unexpected or duplicate Sonar metric")
        if "value" in m:
            value = float(m["value"])
            if not math.isfinite(value) or value < 0:
                raise Incomplete("Invalid Sonar measurement")
            metrics[k] = value
    if not metrics:
        raise Incomplete("No Sonar measurements available")
    return metrics


def _analysis_files(scope, api, prior, key, date, revision):
    """The file list of an analysis with a revision. The prior list of the same analysis is reused; a failed read is None."""
    if revision is None:
        return None
    if (prior and prior.get("analysis_id")==key and prior.get("analysis_at")==date and prior.get("revision")==revision
            and prior.get("files") is not None):
        return prior["files"]
    try:
        return sonar_files(scope,api)
    except (KeyError,TypeError,ValueError,OSError,IndexError):
        return None


def collect(root, scope, api, *, clock=time.time, sources=SOURCES):
    if isinstance(api, Reader) and api.scope != scope:
        raise Incomplete("Collector and registered source scope differ")
    cache = Snapshots(root, clock=clock)
    reports = {}
    for source in sources:
        gen, prior = cache.begin(scope, source)
        try:
            data = {"github_checks": checks, "github_ready": ready, "github_repo": repository, "sonar": sonar}[source](scope, api, prior)
            if isinstance(api, Reader) and not api.authorize(scope, source):
                raise Incomplete("Provider connection revoked")
            reports[source] = cache.finish(scope, source, gen, data)
        except MissingCredential as missing:
            cache.finish(scope, source, gen, error=str(missing))
            reports[source] = False
        except (ValueError, RuntimeError, KeyError, TypeError, IndexError, AttributeError, OSError, HTTPException, sqlite3.Error):
            # Never persist, log or forward upstream responses, headers or credential-bearing exceptions.
            cache.finish(scope, source, gen, error="source read incomplete")
            reports[source] = False
    return reports


def enrolled_token(scope):
    """The read-only GitHub token of the feeds: the variable GEMBA_FEEDS_GITHUB_TOKEN, or the systemd credential
    "github-read" of this unit. None when the operator installed none."""
    return os.environ.get("GEMBA_FEEDS_GITHUB_TOKEN") or read_credential("github-read", 1024)


def read_credential(name, max_size):
    """The text of one systemd credential of this unit, or None when the operator installed none."""
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if not directory:
        return None
    try:
        fd = os.open(Path(directory)/name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_size > max_size:
            raise Incomplete("Invalid credential file")
        text = handle.read(max_size + 1).decode("ascii").rstrip("\n")
    if not text or len(text) > max_size:
        raise Incomplete("Invalid credential file")
    return text


def refresh(cache_dir, registry, project, source):
    """Read one source of one project when the registry enrolls it. Returns its state, or None when it is not enrolled."""
    scope = read_enrollment(registry, project, source)
    if scope is None:
        return None  # a disabled enrollment authorizes no provider interaction
    def authorized(asked, requested):
        return asked == scope and requested == source and read_enrollment(registry, project, requested) == scope
    result = collect(cache_dir, scope, Reader(scope, enrolled_token, authorize=authorized), sources=(source,))
    view = read_snapshot(cache_dir, project, source, scope=read_enrollment(registry, project, source))
    if result[source] and view["status"] == "fresh":
        return "fresh"
    return "dedicated credential absent" if view["last_error"] == NEEDS_GITHUB_TOKEN else "incomplete"


def refresh_all(cache_dir, registry):
    """Read each enrolled source of each project in the registry. Returns {"<project>/<source>": state}."""
    try:
        projects = sorted({entry["project"] for entry in read_registry(registry)["enrollments"]})
    except (TypeError, KeyError):
        projects = []
    reports = {}
    for project in projects:
        for source in SOURCES:
            state = refresh(cache_dir, registry, project, source)
            if state is not None:
                reports[f"{project}/{source}"] = state
    return reports


def main():
    p = argparse.ArgumentParser(description="Refresh the feeds of each enrolled project; no mutations or dispatch.")
    p.add_argument("--cache-dir", required=True)
    p.add_argument("--registry", required=True)
    args = p.parse_args()
    reports = refresh_all(args.cache_dir, args.registry)
    print(json.dumps(reports, sort_keys=True))
    # An intentionally absent optional reader is visible in the UI. A genuine
    # provider failure or missing/malformed enrollment still fails the unit.
    return 0 if reports and "incomplete" not in reports.values() else 1


if __name__ == "__main__":
    raise SystemExit(main())
