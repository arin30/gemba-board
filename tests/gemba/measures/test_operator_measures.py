from contextlib import closing
from datetime import datetime, timedelta, timezone


from gemba.pages import quality_page
from gemba.work.ledger import PLAN_FIELDS, Ledger
from gemba.measures.operator_measures import live_ranking, rank_rows, waiting_work


def test_drilldown_ranks_sibling_subfolders_then_files():
    files = [{"path": "engine/core/a.py", "cyclomatic": 10}, {"path": "engine/core/b.py", "cyclomatic": 4},
             {"path": "engine/io/c.py", "cyclomatic": 6}, {"path": "engine/main.py", "cyclomatic": 3},
             {"path": "app/d.py", "cyclomatic": 50}]
    expected = [f["path"] for f in files]

    engine = rank_rows("A", {"folder": "engine"}, "live", "cyclomatic", files, expected, "2026-11-05")
    core = rank_rows("A", {"folder": "engine/core"}, "live", "cyclomatic", files, expected, "2026-11-05")
    unknown = rank_rows("A", {"folder": "engine/missing"}, "live", "cyclomatic", files, expected, "2026-11-05")

    assert [(r["name"], r["value"]) for r in engine["rows"]] == [
        ("engine/core/", 14), ("engine/io/", 6), ("engine/main.py", 3)]
    assert engine["scope_total"] == 23 and "folder=engine%2Fcore&" in engine["rows"][0]["drill"]
    assert [(r["name"], r["value"]) for r in core["rows"]] == [("engine/core/a.py", 10), ("engine/core/b.py", 4)]
    assert core["scope_total"] == 14
    assert unknown["folder"] == "" and unknown["scope_total"] == 73

def test_waiting_work_is_scoped_and_read_only(tmp_path):
    ledger = Ledger(tmp_path / "work.sqlite")
    for project in ("A", "B"):
        w = ledger.capture(project, "member", "capture", f"Work only for {project}")
        ledger.transition(project, "member", "plan", w["id"], 1, "ready", owner="member", acceptance="Reviewed output",
                          plan=dict.fromkeys(PLAN_FIELDS, "Fixture plan"))
    assert [w["title"] for w in waiting_work(ledger, "A", datetime.now(timezone.utc))] == ["Work only for A"]
    with closing(ledger._connect()) as db:
        before = db.execute("SELECT count(*) FROM events").fetchone()[0]
        waiting_work(ledger, "A", datetime.now(timezone.utc))
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == before


def test_flow_queue_keeps_age_across_holds_and_reentry_and_lists_held_work(tmp_path):
    ledger = Ledger(tmp_path / "work.sqlite")
    plan = dict.fromkeys(PLAN_FIELDS, "Fixture plan")
    def version(work):
        return ledger.get_work("A", work)["version"]
    def ready(key, work):
        ledger.transition("A", "steward", key, work, version(work), "ready", owner="member",
                          acceptance="Reviewed output", plan=plan)
    def hold(key, work):
        return ledger.block("A", "steward", key, work, version(work), "steward", "Ask the vendor", "Vendor replies",
                     "2099-01-01T00:00:00Z")
    held = ledger.capture("A", "member", "held", "Held after Ready")["id"]
    ready("held-ready", held)
    hold("held-hold", held)
    returned = ledger.capture("A", "member", "returned", "Back in Ready after a hold")["id"]
    ready("returned-ready", returned)
    blocker = hold("returned-hold", returned)["action_id"]
    ledger.resolve_action("A", "steward", "returned-resolved", blocker, 1, "Vendor replied")
    ledger.transition("A", "steward", "returned-triage", returned, version(returned), "needs_triage")
    ready("returned-again", returned)
    triage_only = ledger.capture("A", "member", "triage", "Held in triage, never Ready")["id"]
    hold("triage-hold", triage_only)
    def ready_times(work):
        return [e["created_at"] for e in ledger.events("A", work)
                if e["command"] == "transition" and e["payload"]["state"] == "ready"]

    queue = waiting_work(ledger, "A", datetime.now(timezone.utc))

    # Work that was held in triage and was never Ready is not in the list.
    assert [(w["id"], w["state"], w["holds"], w["reentries"]) for w in queue] == [
        (held, "blocked", 1, 0), (returned, "ready", 1, 1)]
    assert [w["ready"] for w in queue] == [ready_times(held)[0], ready_times(returned)[0]]


def test_flow_queue_keeps_deferred_and_declined_requests_listed_with_their_age(tmp_path, monkeypatch):
    # Work that leaves Ready without a claim stays listed and keeps its age.
    ledger = Ledger(tmp_path / "work.sqlite")
    plan = dict.fromkeys(PLAN_FIELDS, "Fixture plan")
    # Every request became Ready an hour ago, and then two of them left Ready unclaimed.
    monkeypatch.setattr("gemba.work.ledger._timestamp", lambda: (
        datetime.now(timezone.utc) - timedelta(minutes=60)).isoformat(timespec="microseconds"))
    waiting = ledger.capture("A", "member", "waiting", "Waiting in Ready")
    ledger.transition("A", "steward", "waiting-ready", waiting["id"], waiting["version"], "ready",
                      owner="member", acceptance="Reviewed output", plan=plan)
    later = ledger.capture("A", "member", "later", "Deferred after Ready")
    later = ledger.transition("A", "steward", "later-ready", later["id"], later["version"], "ready",
                              owner="member", acceptance="Reviewed output", plan=plan)
    later = ledger.transition("A", "steward", "later-triage", later["id"], later["version"], "needs_triage")
    ledger.transition("A", "steward", "later-later", later["id"], later["version"], "deferred",
                      until=(datetime.now(timezone.utc).date() + timedelta(days=30)).isoformat())
    declined = ledger.capture("A", "member", "declined", "Declined after Ready")
    declined = ledger.transition("A", "steward", "declined-ready", declined["id"], declined["version"], "ready",
                                 owner="member", acceptance="Reviewed output", plan=plan)
    declined = ledger.transition("A", "steward", "declined-triage", declined["id"], declined["version"], "needs_triage")
    ledger.transition("A", "steward", "declined-declined", declined["id"], declined["version"], "declined")
    monkeypatch.undo()

    queue = waiting_work(ledger, "A", datetime.now(timezone.utc))

    assert [(w["id"], w["state"]) for w in queue] == [
        (waiting["id"], "ready"), (later["id"], "deferred"), (declined["id"], "declined")]
    assert all(w["age"] >= 60 for w in queue)


def test_an_unmeasured_live_scan_shows_unknown_totals_not_zero():
    # Sonar listed one file but reported no cognitive score for it and no project total.
    report = {"revision": "abc123", "analysis_id": "scan-1", "analysis_at": "2026-11-05",
              "metrics": {}, "files": [{"path": "src/a.py", "cyclomatic": None, "cognitive": None}]}

    ranking = live_ranking("A", {"metric": "cognitive"}, report)
    files = quality_page.files(ranking)

    assert ranking["project_points"] is None and ranking["scope_total"] is None
    # The file without a score gets no bar. The line of the list counts it apart from the measured files.
    assert files["rows"] == [] and files["line"] == "0 files measured · 1 file has no value"
