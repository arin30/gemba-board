"""No provider calls or credentials in tests; use exerciseable read-only source fixtures."""
from concurrent.futures import ThreadPoolExecutor
import copy
import io
import json
from dataclasses import replace
import sqlite3
import threading
import time
from urllib.request import Request

import pytest

from gemba.measures import feeds as f
from gemba.pages import quality_page

S = f.Scope("Demo", "example/project", "dev", 1, "example_project", "read-v1")
SHA = "a" * 40
D = "2026-01-01T00:00:00+00:00"


def read(root, project, source, **kwargs):
    return f.read_snapshot(root, project, source, scope=S, **kwargs)


def issue(n, *, state="OPEN", owner_count=0, repo="example/project", updated=D):
    return dict(__typename="Issue", id=f"i{n}", number=n, title=f"Issue {n}", state=state, updatedAt=updated,
                repository={"id":"repo" if repo==S.repo else "foreign", "nameWithOwner":repo},
                assignees={"totalCount":owner_count, "nodes":[{"id":f"account{i}"} for i in range(owner_count)],
                          "pageInfo":{"hasNextPage":False}})


def item(n, *, archived=False, status="Ready", item_updated=D, **kwargs):
    return dict(id=f"p{n}", updatedAt=item_updated, isArchived=archived, fieldValueByName={"name":status}, content=issue(n,**kwargs))


class API:
    def __init__(self):
        self.pages = [[item(7), item(8,owner_count=1)], [item(9, archived=True), item(10, repo="outside/project")]]
        self.removed = {}
        self.before = lambda query, v: None
        self.sha = SHA
        self.branch = "dev"
        self.sonar_branch = "dev"
        self.sonar_date = D
        self.check_pages = [dict(total_count=1, check_runs=[dict(id=5, name="test", head_sha=SHA,
                   status="completed", conclusion="success", completed_at=D)])]
        self.rules = [dict(type="required_status_checks", ruleset_id=55, parameters={})]
        # A recorded synthetic answer to the repository query, shaped as GitHub returns it.
        self.repository = {"repository":{"nameWithOwner":S.repo, "pushedAt":"2026-11-06T20:15:00Z",
                           "issues":{"totalCount":12}, "pullRequests":{"totalCount":3},
                           "ref":{"target":{"history":{"totalCount":41}}}},
                           "search":{"issueCount":9}}

    def graphql(self, query, v):
        self.before(query, v)
        if query == f._REPOSITORY:
            return copy.deepcopy(self.repository)
        if query == f._REMOVED:
            return {"nodes":[copy.deepcopy(self.removed.get(i)) for i in v["ids"]]}
        assert query == f._INVENTORY
        i=int(v["after"] or 0)
        return copy.deepcopy({"repository":dict(id="repo",nameWithOwner=S.repo),
                "organization":{"login":"example","projectV2":{"id":"orgProject","number":1,"updatedAt":D,
                "items":{"nodes":self.pages[i],"totalCount":sum(map(len,self.pages)),
                "pageInfo":dict(hasNextPage=i+1<len(self.pages),endCursor=str(i+1))}}}})

    def get(self,path,*,paginate=False):
        if path=="repos/example/project": return dict(id=100,full_name=S.repo)
        if "/rules/" in path: return copy.deepcopy(self.rules)
        if "/check-runs?" in path: return copy.deepcopy(self.check_pages)
        return dict(name=self.branch,commit=dict(sha=self.sha),protected=True)


    def sonar_gate(self,analysis_id):
        assert analysis_id=="scan"
        return {"projectStatus":{"status":"ERROR","conditions":[{"metricKey":"new_security_rating","status":"ERROR","comparator":"GT","errorThreshold":"1","actualValue":"5"}]}}

    def sonar_get(self,path,params):
        if path=="project_analyses/search": return {"analyses":[dict(key="scan",date=self.sonar_date,revision=SHA)]}
        if path=="project_branches/list": return {"branches":[dict(name=self.branch,analysisDate=self.sonar_date)]}
        return {"component":dict(key=S.sonar, branch=self.sonar_branch,
                                  measures=[dict(metric="cognitive_complexity",value="9")])}


def test_separate_views_no_dispatch_and_missing_sources(tmp_path):
    assert read(tmp_path, "Q", "github_ready")["status"]=="unavailable"
    assert not list(tmp_path.iterdir())
    assert all(f.collect(tmp_path, S, API(), clock=lambda:1000).values())
    live=lambda source:read(tmp_path,S.project,source,now=1001)
    assert [i["number"] for i in live("github_ready")["data"]["items"]]==[7]
    assert live("github_checks")["data"]["head"] == SHA
    assert live("github_checks")["data"]["runs"][0]["id"]==5
    assert live("sonar")["data"]["metrics"]=={"cognitive_complexity":9}
    assert "coverage" in live("sonar")["data"]["unavailable_metrics"]
    assert live("github_ready")["data"]["scoped_issue_count"]==3
    assert "facts" not in live("github_ready")["data"] and "complete_pages" not in live("github_ready")["data"]
    assert read(tmp_path, "OTHER", "github_ready", now=1001)["data"] is None
    assert read(tmp_path,S.project,"github_ready",max_age=5,now=1006)["status"]=="stale"
    assert read(tmp_path,S.project,"github_ready",now=999)["status"]=="stale"
    assert [x.name for x in tmp_path.iterdir()]==["feeds.sqlite"]


def test_late_refresh_and_failure_never_replace_last_good_or_leak_errors(tmp_path):
    api=API()
    f.collect(tmp_path,S,api,clock=lambda:1000,sources=("github_ready",))
    cache=f.Snapshots(tmp_path,clock=lambda:1002)
    old,_=cache.begin(S,"github_ready")
    gen,_=cache.begin(S,"github_ready")
    assert not cache.finish(S,"github_ready",old,{"items":[]})
    assert not cache.finish(S,"github_ready",gen,error="source read incomplete")
    assert not cache.finish(S,"github_ready",gen,{"items":[]})
    api.before=lambda *_: (_ for _ in ()).throw(ValueError("SECRET-SENTINEL"))
    assert not f.collect(tmp_path,S,api,clock=lambda:1003,sources=("github_ready",))["github_ready"]
    value=read(tmp_path,S.project,"github_ready",now=1004)
    assert (value["status"],value["good_generation"],value["generation"])==("stale",1,4)
    assert value["data"]["items"][0]["number"]==7 and value["last_error"]=="source read incomplete"
    assert b"SECRET-SENTINEL" not in (tmp_path/"feeds.sqlite").read_bytes()
    new_gen, old_body=cache.begin(replace(S,repo="another/repo"),"github_ready")
    assert (new_gen,old_body)==(1,{})


def test_history_keeps_each_published_change_of_source_state(tmp_path):
    api=API()
    f.collect(tmp_path,S,api,clock=lambda:1000)
    f.collect(tmp_path,S,api,clock=lambda:1100)  # unchanged sources
    api.pages[0].append(item(11))
    f.collect(tmp_path,S,api,clock=lambda:1200,sources=("github_ready",))
    api.before=lambda *_: (_ for _ in ()).throw(ValueError("source down"))
    f.collect(tmp_path,S,api,clock=lambda:1300,sources=("github_ready",))

    with sqlite3.connect(tmp_path/"feeds.sqlite") as db:
        rows=db.execute("SELECT source,generation,observed,body FROM snapshot_history_v2 ORDER BY source,generation").fetchall()

    assert [row[:3] for row in rows]==[("github_checks",1,1000),("github_ready",1,1000),("github_ready",3,1200),("github_repo",1,1000),("sonar",1,1000)]
    assert [i["number"] for i in json.loads(rows[1][3])["items"]]==[7]
    assert [i["number"] for i in json.loads(rows[2][3])["items"]]==[7,11]

def test_sonar_open_issues_trend_reads_each_recorded_analysis_of_the_scope(tmp_path):
    # E-18: open issues are bugs + vulnerabilities + code smells at each recorded analysis.
    api=API()
    counts=iter([(1,2,10),(0,2,9),(0,1,None)])
    def sonar_get(path,params,base=api.sonar_get):
        if path!="measures/component": return base(path,params)
        bugs,vulns,smells=next(counts)
        measures=[dict(metric="bugs",value=str(bugs)),dict(metric="vulnerabilities",value=str(vulns))]
        measures+=[dict(metric="code_smells",value=str(smells))] if smells is not None else []
        return {"component":dict(key=S.sonar,branch="dev",measures=measures)}
    api.sonar_get=sonar_get
    for day,clock in (("2026-01-01",1000),("2026-01-02",1100),("2026-01-03",1200)):
        api.sonar_date=f"{day}T00:00:00+00:00"
        f.collect(tmp_path,S,api,clock=lambda c=clock:c,sources=("sonar",))
    trend=read(tmp_path,S.project,"sonar",now=1200)["data"]["open_issues"]
    # The last analysis did not report code smells, so its total is unknown rather than low.
    assert trend==[["2026-01-01T00:00:00+00:00",13],["2026-01-02T00:00:00+00:00",11],["2026-01-03T00:00:00+00:00",None]]


def test_sonar_complexity_reads_each_recorded_analysis_of_the_scope():
    # The complexity control charts read cyclomatic, cognitive and ncloc at each analysis; a later record of one wins.
    def body(at, branch="dev", **metrics):
        return dict(component=S.sonar, branch=branch, analysis_at=at, metrics=metrics)
    bodies = [body("2026-11-07T09:00:00+00:00", complexity=2300, cognitive_complexity=2000, ncloc=10000),
              body("2026-11-07T09:00:00+00:00", complexity=2310, cognitive_complexity=2000, ncloc=10000),
              body("2026-11-08T09:00:00+00:00", branch="main", complexity=9999),
              body("2026-11-08T10:00:00+00:00", complexity=2400)]

    assert f.sonar_complexity(bodies, S) == [["2026-11-07T09:00:00+00:00", 2310, 2000, 10000],
                                            ["2026-11-08T10:00:00+00:00", 2400, None, None]]


def test_sonar_feed_keeps_the_whole_list_of_open_findings_by_stable_id_or_none(tmp_path):
    # C-39: SonarCloud is the scanner of record; each open issue keeps its key, rule, severity, status and creation time.
    api=API()
    issues=[dict(key="AY-1",rule="python:S1192",severity="MAJOR",status="OPEN",project=S.sonar,creationDate="2025-12-20T10:00:00+0000"),
            dict(key="AY-2",rule="python:S3776",severity="CRITICAL",status="REOPENED",project=S.sonar,creationDate="2025-10-01T08:00:00+0000")]
    asked=[]
    def sonar_get(path,params,base=api.sonar_get):
        if path!="issues/search": return base(path,params)
        asked.append(params)
        return {"paging":{"pageIndex":params["p"],"pageSize":params["ps"],"total":len(issues)},"issues":issues}
    api.sonar_get=sonar_get

    f.collect(tmp_path,S,api,clock=lambda:1000,sources=("sonar",))

    assert asked==[{"componentKeys":S.sonar,"branch":"dev","statuses":"OPEN,CONFIRMED,REOPENED","p":1,"ps":500}]
    assert read(tmp_path,S.project,"sonar",now=1001)["data"]["findings"]==[
        dict(id="AY-1",rule="python:S1192",severity="MAJOR",status="OPEN",first_seen="2025-12-20T10:00:00+00:00"),
        dict(id="AY-2",rule="python:S3776",severity="CRITICAL",status="REOPENED",first_seen="2025-10-01T08:00:00+00:00")]
    # A repeated key or a finding of another project leaves the list unknown, never short.
    issues.append(dict(issues[0]))
    f.collect(tmp_path,S,api,clock=lambda:1100,sources=("sonar",))
    assert read(tmp_path,S.project,"sonar",now=1101)["data"]["findings"] is None
    issues[2]=dict(issues[0],key="AY-3",project="another")
    f.collect(tmp_path,S,api,clock=lambda:1200,sources=("sonar",))
    assert read(tmp_path,S.project,"sonar",now=1201)["data"]["findings"] is None


def test_new_findings_count_each_stable_id_once_at_the_analysis_where_it_first_appears():
    # C-40: the u chart's counts. The first complete list is only what was already open, and an analysis after one
    # without a complete list gets no row, since its new IDs could have appeared at either analysis.
    def scan(day, ids, ncloc=10000.0, component=S.sonar):
        findings = None if ids is None else [dict(id=i, rule="python:S1192", severity="MAJOR", status="OPEN",
                                                  first_seen="2026-01-01T00:00:00+00:00") for i in ids]
        return dict(component=component, branch="dev", analysis_at=f"2026-01-{day:02}T00:00:00+00:00",
                    metrics=dict(ncloc=ncloc), findings=findings)
    bodies = [scan(1, ["A", "B"]),
              scan(2, ["A", "B", "C"]),
              scan(2, ["A", "B", "C", "D"]),         # a later record of analysis 2 replaces the earlier one
              scan(3, ["B", "C", "D", "E", "A"]),     # A was seen before, so only E is new
              scan(4, ["F"], component="another"),   # another component is not this scope's
              scan(4, None),                         # the list could not be read
              scan(5, ["E", "G"]),
              scan(6, ["E", "G", "H"], ncloc=None)]

    rows = f.sonar_new_findings(bodies, S)

    assert rows == [["2026-01-02T00:00:00+00:00", 2, 10000.0],
                    ["2026-01-03T00:00:00+00:00", 1, 10000.0],
                    ["2026-01-06T00:00:00+00:00", 1, None]]


def test_two_repositories_with_issue_42_keep_separate_records_and_generations(tmp_path):
    web=replace(S,repo="example/web")
    atlas_api=API()
    atlas_api.pages=[[item(42)]]
    web_api=API()
    web_api.pages=[[item(42)]]
    web_api.pages[0][0]["id"]="web-p42"
    web_api.pages[0][0]["content"].update(id="web-i42",title="Web issue 42",
                                          repository={"id":"web-repo","nameWithOwner":web.repo})
    inventory=web_api.graphql
    # The fake answers for example/project; answer for the web repository instead.
    web_api.graphql=lambda query,v: dict(inventory(query,v),repository={"id":"web-repo","nameWithOwner":web.repo})

    assert f.collect(tmp_path,S,atlas_api,clock=lambda:1000,sources=("github_ready",))["github_ready"]
    assert f.collect(tmp_path,web,web_api,clock=lambda:1000,sources=("github_ready",))["github_ready"]
    assert f.collect(tmp_path,web,web_api,clock=lambda:1100,sources=("github_ready",))["github_ready"]

    atlas_view=f.read_snapshot(tmp_path,S.project,"github_ready",scope=S,now=1101)
    web_view=f.read_snapshot(tmp_path,S.project,"github_ready",scope=web,now=1101)
    assert [(i["number"],i["title"],i["url"]) for i in atlas_view["data"]["items"]]==[
        (42,"Issue 42","https://github.com/example/project/issues/42")]
    assert [(i["number"],i["title"],i["url"]) for i in web_view["data"]["items"]]==[
        (42,"Web issue 42","https://github.com/example/web/issues/42")]
    assert (atlas_view["generation"],web_view["generation"])==(1,2)

def test_racing_imports_of_issue_42_from_two_repositories_keep_both_records(tmp_path):
    web=replace(S,repo="example/web")
    atlas_api=API()
    atlas_api.pages=[[item(42)]]
    web_api=API()
    web_api.pages=[[item(42)]]
    web_api.pages[0][0]["id"]="web-p42"
    web_api.pages[0][0]["content"].update(id="web-i42",title="Web issue 42",
                                          repository={"id":"web-repo","nameWithOwner":web.repo})
    inventory=web_api.graphql
    web_api.graphql=lambda query,v: dict(inventory(query,v),repository={"id":"web-repo","nameWithOwner":web.repo})
    # Neither import reads the provider until both have opened their generation in the shared cache.
    both_inside=threading.Barrier(2,timeout=10)
    atlas_api.before=web_api.before=lambda query,v: both_inside.wait()

    with ThreadPoolExecutor(2) as pool:
        atlas_run=pool.submit(f.collect,tmp_path,S,atlas_api,clock=lambda:1000,sources=("github_ready",))
        web_run=pool.submit(f.collect,tmp_path,web,web_api,clock=lambda:1000,sources=("github_ready",))

    assert (atlas_run.result(),web_run.result())==({"github_ready":True},{"github_ready":True})
    atlas_view=f.read_snapshot(tmp_path,S.project,"github_ready",scope=S,now=1001)
    web_view=f.read_snapshot(tmp_path,S.project,"github_ready",scope=web,now=1001)
    assert [(i["number"],i["title"],i["url"]) for i in atlas_view["data"]["items"]]==[
        (42,"Issue 42","https://github.com/example/project/issues/42")]
    assert [(i["number"],i["title"],i["url"]) for i in web_view["data"]["items"]]==[
        (42,"Web issue 42","https://github.com/example/web/issues/42")]

def test_removal_requires_scoped_readback_after_two_complete_passes(tmp_path):
    api=API()
    assert f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]
    changed="2026-01-02T00:00:00Z"
    api.pages[0][0]=item(7, owner_count=1,updated=changed)
    assert not f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]
    api.removed["i7"]=issue(7,updated=changed)|dict(projectItems=dict(pageInfo=dict(hasNextPage=False),
        nodes=[dict(id="p7",updatedAt=D,project={"id":"orgProject"},isArchived=False,fieldValueByName={"name":"Ready"})]))
    assert not f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]  # still eligible on reread
    api.removed["i7"]["assignees"]=issue(7,owner_count=1)["assignees"]
    assert f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]
    assert read(tmp_path,S.project,"github_ready")["data"]["items"]==[]


def test_drift_in_assignment_rejected_even_when_project_timestamp_unchanged(tmp_path):
    api=API()
    calls=[]
    def drift(q,v):
        if q==f._INVENTORY and v["after"] is None:
            calls.append(True)
            if len(calls)==2: api.pages[0][0]=item(7,state="CLOSED")
    api.before=drift
    assert not f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]
    assert read(tmp_path,S.project,"github_ready")["status"]=="unavailable"


def test_a_change_during_a_scan_keeps_the_last_good_view_until_the_next_scan_reads_it(tmp_path):
    # B-50, B-57: there is no webhook intake. A change that lands during a full scan is read by the next scan.
    api=API()
    assert f.collect(tmp_path,S,api,clock=lambda:1000,sources=("github_ready",))["github_ready"]
    passes=[]
    def change_during_scan(query, v):
        if query==f._INVENTORY and v["after"] is None:
            passes.append(True)
            if len(passes)==2: api.pages[0].append(item(11))
    api.before=change_during_scan

    assert not f.collect(tmp_path,S,api,clock=lambda:1100,sources=("github_ready",))["github_ready"]
    during=read(tmp_path,S.project,"github_ready",now=1101)
    assert during["status"]=="stale" and [i["number"] for i in during["data"]["items"]]==[7]

    api.before=lambda query, v: None
    assert f.collect(tmp_path,S,api,clock=lambda:1200,sources=("github_ready",))["github_ready"]
    after=read(tmp_path,S.project,"github_ready",now=1201)
    assert after["status"]=="fresh" and [i["number"] for i in after["data"]["items"]]==[7,11]


def test_partial_page_scope_errors_and_duplicate_checks_are_independent(tmp_path):
    api=API()
    api.pages[1][0]=api.pages[0][0]
    api.check_pages=[dict(total_count=2,check_runs=api.check_pages[0]["check_runs"])]*2
    assert f.collect(tmp_path,S,api)==dict(github_checks=False,github_ready=False,github_repo=True,sonar=True)
    api=API()
    api.branch="foreign"
    api.sonar_branch="main"
    assert f.collect(tmp_path,S,api)==dict(github_checks=False,github_ready=True,github_repo=True,sonar=False)


def test_sonar_missing_branch_verified_not_assumed(tmp_path):
    api=API()
    api.sonar_branch=None
    assert f.collect(tmp_path,S,api,sources=("sonar",))["sonar"]
    api.branch="main"
    assert not f.collect(tmp_path,S,api,sources=("sonar",))["sonar"]
    assert read(tmp_path,S.project,"sonar")["status"]=="stale"


def test_gh_scope_and_no_secret_on_sonar_or_redirect():
    seen=[]
    class Response(io.BytesIO):
        status=200
        headers={}
        def __init__(self,url):
            self.url=url
            super().__init__(b'{}')
        def geturl(self): return self.url
    class Opener:
        def open(self,req,timeout):
            seen.append(req)
            return Response(req.full_url)
    api=f.Reader(S, lambda _: "test-token", authorize=lambda *_: True, opener=Opener())
    for path in ("repos/other/project", "https://evil.invalid/x", "repos/example/project/branches/../../else"):
        with pytest.raises(f.Incomplete): api.get(path)
    with pytest.raises(f.Incomplete): api.graphql("mutation { something }",{})
    with pytest.raises(f.Incomplete): api.sonar_get("users/search",{})
    with pytest.raises(f.Incomplete):
        api.sonar_get("issues/search",{"componentKeys":S.sonar,"branch":S.target,"statuses":"CLOSED","p":1,"ps":500})
    assert not seen
    api.get("repos/example/project")
    api.sonar_get("measures/component",{"component":S.sonar,"branch":S.target})
    assert seen[0].get_header("Authorization")=="Bearer test-token" and seen[0].get_method()=="GET"
    assert seen[1].get_header("Authorization") is None
    assert f._NoRedirect().redirect_request(Request("https://api.github.com"),None,302,"",{},"https://evil.invalid") is None


def test_stuck_collection_cannot_publish_expired_generation(tmp_path):
    times=iter((100,100+f.MAX_SCAN_AGE+1))
    cache=f.Snapshots(tmp_path, clock=lambda:next(times))
    gen,_=cache.begin(S,"github_ready")
    assert not cache.finish(S,"github_ready",gen,{"items":[]})
    assert read(tmp_path,S.project,"github_ready")["data"] is None


def test_status_changes_between_check_pages_do_not_replace_last_good(tmp_path):
    api=API()
    assert f.collect(tmp_path,S,api,sources=("github_checks",))["github_checks"]
    stable=api.get
    run=api.check_pages[0]["check_runs"][0]
    api.check_pages=[{"total_count":2,"check_runs":[run]}, {"total_count":2,"check_runs":[run|{"id":6}]}]
    steps=[]
    def changing(path, *, paginate=False):
        data=stable(path,paginate=paginate)
        if paginate:
            steps.append(True)
            if len(steps)==2: data[1]["check_runs"][0]["conclusion"]="failure"
        return data
    api.get=changing
    assert not f.collect(tmp_path,S,api,sources=("github_checks",))["github_checks"]
    assert read(tmp_path,S.project,"github_checks")["data"]["runs"][0]["id"]==5


def test_current_scope_is_required_for_every_projection_even_when_stale(tmp_path):
    api=API()
    assert all(f.collect(tmp_path,S,api).values())
    cache=f.Snapshots(tmp_path)
    for source in f.SOURCES:
        gen,_=cache.begin(S,source)
        assert not cache.finish(S,source,gen,error="source read incomplete")
        old=f.read_snapshot(tmp_path,S.project,source,scope=S)
        assert old["status"]=="stale" and old["observed_at"] and old["data"]
        denied=f.read_snapshot(tmp_path,S.project,source,scope=None)
        assert all(denied[k] is None for k in ("generation","good_generation","last_error","observed_at","data"))
        for changed in [dict(repo="test/other"), dict(project_number=2), dict(target="main"),
                        dict(sonar="new"), dict(connection="new-enrollment"), dict(project="foreign")]:
            assert f.read_snapshot(tmp_path,S.project,source,scope=replace(S,**changed))==denied
    gen,_=cache.begin(S,"sonar")
    cache.finish(S,"sonar",gen,dict(component="secret foreign component",branch=S.target))
    assert f.read_snapshot(tmp_path,S.project,"sonar",scope=S)["data"] is None


def test_unknown_cache_schema_and_unversioned_registry_never_authorize(tmp_path):
    with sqlite3.connect(tmp_path/"feeds.sqlite") as db:
        db.execute("CREATE TABLE snapshots(project,source,scope,body)")
        db.execute("INSERT INTO snapshots VALUES (?,?,?,?)", (S.project,"github_ready",S.identity,"secret"))
    assert f.read_snapshot(tmp_path,S.project,"github_ready",scope=S)["status"]=="unavailable"
    entry=dict(S.__dict__, sources=["github_ready"])
    assert f.registry_scope({"version":1,"enrollments":[entry]},S.project,"github_ready")==S
    assert f.registry_scope({"version":1,"enrollments":[entry]},S.project,"sonar") is None
    assert f.registry_scope({"version":2,"enrollments":[entry]},S.project,"github_ready") is None
    assert f.registry_scope({"version":1,"enrollments":[entry,entry]},S.project,"github_ready") is None


def test_older_provider_rows_cannot_resurrect_assigned_or_archived_issue(tmp_path):
    api=API()
    # First trusted observation already shows the assignee. A later collection
    # returning two internally consistent but older passes must retain this.
    latest="2026-11-05T00:00:00Z"
    api.pages[0][0]=item(7,owner_count=1,updated=latest)
    assert f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]
    for updated in ("2026-10-01T00:00:00Z",latest):
        api.pages[0][0]=item(7,updated=updated)
        assert not f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]
        result=read(tmp_path,S.project,"github_ready")
        assert result["status"]=="stale" and not result["data"]["items"]
    api.pages[0][0]=item(7,updated="2026-11-05T01:00:00Z")
    assert f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]
    assert read(tmp_path,S.project,"github_ready")["data"]["items"][0]["number"]==7


def test_removed_member_cannot_reappear_from_pre_removal_pages(tmp_path):
    api=API()
    assert f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]
    original=api.pages[0].pop(0)
    api.removed["i7"]=issue(7)|dict(projectItems=dict(pageInfo=dict(hasNextPage=False), nodes=[]))
    assert f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]
    api.pages[0].append(original)
    assert not f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]
    assert not read(tmp_path,S.project,"github_ready")["data"]["items"]


def test_anonymous_checks_and_sonar_never_gain_legacy_or_graph_authority(tmp_path,monkeypatch):
    seen=[]
    class Response(io.BytesIO):
        def __init__(self,url):
            super().__init__(b'{}')
            self.url,self.status,self.headers=url,200,{}
        def geturl(self): return self.url
    class Opener:
        def open(self,req,timeout):
            seen.append(req)
            assert req.get_header("Authorization") is None
            return Response(req.full_url)
    monkeypatch.delenv("CREDENTIALS_DIRECTORY",raising=False)
    api=f.Reader(S,f.enrolled_token,authorize=lambda *_:True,opener=Opener())
    assert api.get("repos/example/project")=={}
    assert not f.collect(tmp_path,S,api,sources=("github_ready",))["github_ready"]
    assert len(seen)==1 and seen[0].get_method()=="GET"
    view=read(tmp_path,S.project,"github_ready")
    assert view["data"] is None and "credential" in view["last_error"]
    api.sonar_get("measures/component",{"component":S.sonar,"branch":S.target})
    before=len(seen)
    api.authorize=lambda *_: False
    with pytest.raises(f.Incomplete):api.get("repos/example/project")
    with pytest.raises(f.Incomplete):api.sonar_get("measures/component",{"component":S.sonar,"branch":S.target})
    assert len(seen)==before


def test_revoked_read_never_publishes_even_if_final_response_is_successful(tmp_path):
    backend=API()
    reader=f.Reader(S,lambda _:None,authorize=lambda *_:False)
    reader.sonar_get=backend.sonar_get
    assert not f.collect(tmp_path,S,reader,sources=("sonar",))["sonar"]
    assert not read(tmp_path,S.project,"sonar")["data"]


def test_public_checks_report_rules_unknown_when_rules_are_unavailable(tmp_path):
    from urllib.error import HTTPError
    api=API()
    original=api.get
    def source_read(path,*,paginate=False):
        if "/rules/" in path:
            raise HTTPError("https://api.github.com",403,"forbidden",{},None)
        return original(path,paginate=paginate)
    api.get=source_read
    assert f.collect(tmp_path,S,api,sources=("github_checks",))["github_checks"]
    data=read(tmp_path,S.project,"github_checks")["data"]
    assert data["head"]==SHA and data["runs"] and data["rules_visible"] is False and data["effective_rules"] is None


def test_normal_timer_entrypoint_reports_held_inventory_and_partial_provider_outage(tmp_path,monkeypatch,capsys):
    import sys
    api=API()
    class Offline(f.Reader):
        def get(self,path,*,paginate=False): return api.get(path,paginate=paginate)
        def sonar_get(self,path,params): return api.sonar_get(path,params)
        def sonar_gate(self,analysis_id): return api.sonar_gate(analysis_id)
    monkeypatch.setattr(f,"Reader",Offline)
    monkeypatch.setattr(f,"read_enrollment",lambda path,project,source:S)
    monkeypatch.delenv("CREDENTIALS_DIRECTORY",raising=False)
    monkeypatch.delenv("GEMBA_FEEDS_GITHUB_TOKEN",raising=False)
    registry=tmp_path/"registry.json"
    registry.write_text(json.dumps({"version":1,"enrollments":[{"project":S.project}]}))
    registry.chmod(0o600)
    monkeypatch.setattr(sys,"argv",["feeds","--cache-dir",str(tmp_path),"--registry",str(registry)])
    assert f.main()==0
    state=json.loads(capsys.readouterr().out)
    assert state=={"Demo/github_ready":"dedicated credential absent","Demo/github_repo":"dedicated credential absent",
                   "Demo/github_checks":"fresh","Demo/sonar":"fresh"}
    api.sonar_branch="wrong"
    assert f.main()==1
    assert json.loads(capsys.readouterr().out)["Demo/sonar"]=="incomplete"


def test_repository_counts_are_read_once_and_published_only_for_the_registered_repository(tmp_path):
    api = API()
    assert f.collect(tmp_path, S, api, clock=lambda: 1000, sources=("github_repo",))["github_repo"]
    data = read(tmp_path, S.project, "github_repo", now=1001)["data"]
    assert (data["open_issues"], data["open_pull_requests"], data["merged_pull_requests_30d"], data["commits_30d"]) == (12, 3, 9, 41)
    assert data["pushed_at"] == "2026-11-06T20:15:00Z" and data["repo"] == S.repo and data["target"] == "dev"

    api.repository["repository"]["nameWithOwner"] = "outside/project"
    assert not f.collect(tmp_path, S, api, clock=lambda: 1100, sources=("github_repo",))["github_repo"]
    api.repository["repository"]["nameWithOwner"] = S.repo
    api.repository["search"]["issueCount"] = None
    assert not f.collect(tmp_path, S, api, clock=lambda: 1200, sources=("github_repo",))["github_repo"]
    assert read(tmp_path, S.project, "github_repo", now=1201)["data"]["merged_pull_requests_30d"] == 9  # last good kept


def test_repository_query_is_registered_authorized_as_its_own_source_and_needs_the_credential():
    seen, asked = [], []
    class Response(io.BytesIO):
        def __init__(self, url):
            super().__init__(b'{"data":{}}')
            self.url, self.status, self.headers = url, 200, {}
        def geturl(self): return self.url
    class Opener:
        def open(self, req, timeout):
            seen.append(req)
            return Response(req.full_url)
    authorize = lambda scope, source: asked.append(source) or True

    with pytest.raises(f.MissingCredential):
        f.Reader(S, lambda _: None, authorize=authorize, opener=Opener()).graphql(f._REPOSITORY, {})
    assert not seen

    f.Reader(S, lambda _: "test-token", authorize=authorize, opener=Opener()).graphql(f._REPOSITORY, {})
    assert asked == ["github_repo", "github_repo"]
    assert seen[0].get_header("Authorization") == "Bearer test-token" and seen[0].get_method() == "POST"


def test_unreadable_source_cache_is_unavailable(tmp_path, monkeypatch):
    def denied(_):
        raise PermissionError("source reader group unavailable")
    monkeypatch.setattr(f.Path, "is_file", denied)
    result=read(tmp_path, S.project, "github_checks")
    assert result["status"]=="unavailable" and result["data"] is None


def test_file_inventory_exact_scope_revision_and_missing_values(tmp_path):
    from gemba.measures.operator_measures import live_ranking
    class Inventory(API):
        def __init__(self):
            super().__init__()
            self.page_adjust=None
        def sonar_get(self,path,params):
            if path=="measures/component_tree":
                rows=[]
                for name,points in (("src/alpha.py",7),("docs/guide.md",2)):
                    row=dict(id=name,key=S.sonar+":"+name,path=name,branch=S.target,qualifier="FIL",
                             measures=[dict(metric="cognitive_complexity",value=str(points))])
                    rows.append(row)
                data=dict(baseComponent=dict(key=S.sonar,qualifier="TRK",branch=S.target),
                          paging=dict(pageIndex=1,pageSize=500,total=2),components=rows)
                if self.page_adjust:self.page_adjust(data)
                return data
            return super().sonar_get(path,params)
    api=Inventory()
    assert f.collect(tmp_path,S,api,sources=("sonar",))["sonar"]
    report=f.read_snapshot(tmp_path,S.project,"sonar",scope=S)["data"]
    assert report["analysis_id"]=="scan" and report["files"] and report["quality_gate"]["state"]=="ERROR"
    rank=live_ranking(S.project,{"metric":"cognitive"},report)
    assert live_ranking(S.project,{"metric":"cognitive"},report|{"revision":None}) is None
    assert report["quality_gate"]["state"]=="ERROR" and report["quality_gate"]["conditions"][0]["metric"]=="new_security_rating"
    assert rank["coverage"]=="Complete" and rank["scope_total"]==9
    assert [r["name"] for r in rank["rows"]]==["src/","docs/"]
    assert rank["rows"][-1]["cumulative_share"]==1
    assert live_ranking(S.project,{"metric":"cyclomatic"},report)["scope_total"] is None
    for corrupt in (lambda d:d["components"][0].update(branch="foreign"),
                    lambda d:d["components"][1].update(id=d["components"][0]["id"]),
                    lambda d:d["components"][0].update(path="../leak"),
                    lambda d:d["paging"].update(total=3)):
        api.page_adjust=corrupt
        assert f.sonar(S,api,None)["files"] is None
    api.page_adjust=lambda d:d["components"][0].update(measures=[])
    partial=live_ranking(S.project,{"metric":"cognitive"},f.sonar(S,api,None))
    assert partial["coverage"]=="Partial" and partial["scope_total"] is None

def test_live_nightly_status_is_read_only_and_scoped_to_the_observed_commit(tmp_path):
    class Nightly(API):
        def __init__(self):
            super().__init__()
            self.repo_id=100
        def get(self,path,*,paginate=False):
            if path.endswith("/status?per_page=100"):
                assert path==f"repos/{S.repo}/commits/{SHA}/status?per_page=100" and not paginate
                return {"sha":self.sha,"repository":{"id":self.repo_id,"full_name":S.repo},
                        "statuses":[{"context":"other","state":"success"},{"id":12,"context":"server/nightly","state":"failure","updated_at":D,"description":"private details"}]}
            return super().get(path,paginate=paginate)
    api=Nightly()
    assert f.collect(tmp_path,S,api,sources=("github_checks",))["github_checks"]
    report=f.read_snapshot(tmp_path,S.project,"github_checks",scope=S)["data"]
    assert report["nightly"]=={"id":12,"context":"server/nightly","state":"failure","updated_at":D,"revision":SHA}
    api.repo_id=200
    assert f.collect(tmp_path,S,api,sources=("github_checks",))["github_checks"]
    assert not f.read_snapshot(tmp_path,S.project,"github_checks",scope=S)["data"].get("nightly")


class CodeScanning(API):
    """The checks fake, plus a completed CodeQL analysis with three open alerts over two pages, a Codecov
    branch report and a published Scorecard result."""
    def __init__(self):
        super().__init__()
        self.analyses = [dict(ref="refs/heads/dev", commit_sha=SHA, created_at=D, error="", tool={"name": "CodeQL"})]
        self.alert_pages = [[dict(number=1, state="open", tool={"name": "CodeQL"}, rule={"severity": "error", "security_severity_level": "high"}),
                             dict(number=2, state="open", tool={"name": "CodeQL"}, rule={"severity": "warning", "security_severity_level": None})],
                            [dict(number=3, state="open", tool={"name": "CodeQL"}, rule={"severity": "warning"})]]

    def get(self, path, *, paginate=False):
        if path == f"repos/{S.repo}/code-scanning/analyses?ref=refs/heads/dev&tool_name=CodeQL&per_page=1":
            return copy.deepcopy(self.analyses)
        if path == f"repos/{S.repo}/code-scanning/alerts?ref=refs/heads/dev&tool_name=CodeQL&state=open&per_page=100":
            assert paginate
            return copy.deepcopy(self.alert_pages)
        return super().get(path, paginate=paginate)

    def codecov_branch(self):
        return {"name": "dev", "head_commit": {"commitid": SHA, "timestamp": D, "totals": {"coverage": 87.5}}}

    def scorecard(self):
        return {"date": D, "repo": {"name": "github.com/example/project", "commit": "b" * 40}, "score": 7.3}


def qa_sources(feed):
    """The rows of the table "Security, test cover and supply chain" that the page Quality has for this checks feed."""
    return quality_page.records({"github_checks": feed, "sonar": {"data": None}}, None)[1]["rows"]


def test_codeql_codecov_and_scorecard_are_observed_with_the_checks_feed_and_shown_on_the_quality_page(tmp_path):
    api = CodeScanning()

    assert f.collect(tmp_path, S, api, sources=("github_checks",))["github_checks"]
    feed = read(tmp_path, S.project, "github_checks")

    assert feed["data"]["codeql"] == {"analysis_at": D, "revision": SHA, "open_total": 3,
                                      "open_by_severity": {"high": 1, "warning": 2}}
    assert feed["data"]["codecov"] == {"coverage": 87.5, "revision": SHA, "measured_at": D}
    assert feed["data"]["scorecard"] == {"score": 7.3, "revision": "b" * 40, "scored_at": D}
    assert qa_sources(feed) == [["Security alerts (CodeQL)", "3 open alerts", "2026 Jan 1, 12:00 AM UTC"],
                                ["Code that the tests run (Codecov)", "87.50%", "2026 Jan 1, 12:00 AM UTC"],
                                ["Supply chain score (OpenSSF Scorecard)", "7.3 of 10", "2026 Jan 1, 12:00 AM UTC"]]


def test_codeql_codecov_and_scorecard_that_cannot_be_read_stay_unknown_and_never_read_as_zero(tmp_path):
    api = CodeScanning()
    api.analyses = []  # no completed scan, so the empty alert list is not a zero
    api.alert_pages = [[]]
    api.codecov_branch = lambda: {"name": "dev", "head_commit": {"commitid": SHA, "timestamp": D, "totals": None}}
    def no_published_score():
        raise f.HTTPError("https://api.securityscorecards.dev", 404, "not found", {}, None)
    api.scorecard = no_published_score

    assert f.collect(tmp_path, S, api, sources=("github_checks",))["github_checks"]
    feed = read(tmp_path, S.project, "github_checks")

    assert feed["status"] == "fresh" and feed["data"]["runs"]
    assert feed["data"]["codeql"] is None and feed["data"]["codecov"] is None and feed["data"]["scorecard"] is None
    assert qa_sources(feed) == [["Security alerts (CodeQL)", "Unknown", ""], ["Code that the tests run (Codecov)", "Unknown", ""],
                                ["Supply chain score (OpenSSF Scorecard)", "Unknown", ""]]

    completed = CodeScanning().analyses
    api.analyses = [dict(completed[0], error="CodeQL could not process the run")]
    assert f.unknown_unless_read(f.codeql_alerts, S, api) is None
    api.analyses = completed  # a completed scan with no open alerts is a real zero
    assert f.unknown_unless_read(f.codeql_alerts, S, api)["open_total"] == 0
    api.alert_pages = [[dict(number=1, state="open", tool={"name": "Semgrep"}, rule={"severity": "error"})]]
    assert f.unknown_unless_read(f.codeql_alerts, S, api) is None


def test_a_stale_checks_feed_shows_its_last_codeql_codecov_and_scorecard_as_stale(tmp_path):
    api = CodeScanning()
    assert f.collect(tmp_path, S, api, sources=("github_checks",))["github_checks"]

    feed = read(tmp_path, S.project, "github_checks", now=time.time() + 3600)

    assert feed["status"] == "stale" and feed["data"]["codeql"]["open_total"] == 3
    assert quality_page.warnings({"github_checks": dict(feed, scope_status=f.scope_status(feed))}) == [
        "The data of the automatic checks is old: the newest reading failed."]
    assert qa_sources(feed)[0] == ["Security alerts (CodeQL)", "3 open alerts", "2026 Jan 1, 12:00 AM UTC"]


def test_codeql_codecov_and_scorecard_use_fixed_paths_and_send_the_github_token_only_to_github():
    bodies = {
        "https://api.github.com/repos/example/project/code-scanning/analyses?ref=refs/heads/dev&tool_name=CodeQL&per_page=1":
            [dict(ref="refs/heads/dev", commit_sha=SHA, created_at=D, error="", tool={"name": "CodeQL"})],
        "https://api.github.com/repos/example/project/code-scanning/alerts?ref=refs/heads/dev&tool_name=CodeQL&state=open&per_page=100&page=1":
            [dict(number=9, state="open", tool={"name": "CodeQL"}, rule={"severity": "note"})],
        "https://api.codecov.io/api/v2/github/example/repos/project/branches/dev/":
            {"name": "dev", "head_commit": {"commitid": SHA, "timestamp": D, "totals": {"coverage": 0}}},
        "https://api.securityscorecards.dev/projects/github.com/example/project":
            {"date": D, "repo": {"name": "github.com/example/project", "commit": SHA}, "score": 10},
    }
    seen = []
    class Response(io.BytesIO):
        status = 200
        def __init__(self, url, link=""):
            super().__init__(json.dumps(bodies[url]).encode())
            self.url, self.headers = url, {"Link": link}
        def geturl(self): return self.url
    class Opener:
        def open(self, req, timeout):
            seen.append(req)
            # Older analyses on later pages are not read.
            return Response(req.full_url, '<https://api.github.com/next>; rel="next"' if "/analyses?" in req.full_url else "")
    api = f.Reader(S, lambda _: "test-token", authorize=lambda scope, source: source == "github_checks", opener=Opener())

    assert f.codeql_alerts(S, api) == {"analysis_at": D, "revision": SHA, "open_total": 1, "open_by_severity": {"note": 1}}
    assert f.codecov_coverage(S, api)["coverage"] == 0.0
    assert f.scorecard_score(S, api)["score"] == 10.0

    assert [req.full_url for req in seen] == list(bodies)
    assert [req.get_header("Authorization") for req in seen] == ["Bearer test-token", "Bearer test-token", None, None]
    with pytest.raises(f.Incomplete):
        api.get(f"repos/{S.repo}/code-scanning/alerts?ref=refs/heads/main&tool_name=CodeQL&state=open&per_page=100", paginate=True)
    with pytest.raises(f.Incomplete):
        api._request("codecov.io", "/api/v2/github/example/repos/project/branches/dev/")


