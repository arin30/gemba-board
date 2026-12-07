from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

import pytest

from gemba.work.ledger import (
    PLAN_FIELDS,
    Ledger,
    LedgerConflict,
    LedgerInvalid,
    LedgerNotFound,
    _VERSION,
    receipt,
)


FUTURE = lambda: (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
PLAN = dict.fromkeys(PLAN_FIELDS, "Fixture plan")


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "board.sqlite"
        self.board = Ledger(self.path)

    def test_foreign_database_untouched(self):
        path = Path(self.temp.name) / "legacy.sqlite"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE todo_items(id INTEGER PRIMARY KEY)")
        original = sha256(path.read_bytes()).hexdigest()
        with self.assertRaises(LedgerInvalid):
            Ledger(path)
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), original)
        self.assertEqual(
            {p.name for p in path.parent.iterdir()}, {"board.sqlite", "legacy.sqlite"}
        )

    def test_durable_todo_receipts_and_owner(self):
        def capture():
            return self.board.capture("Demo", "riley", "t", "Review wait", kind="todo")

        with ThreadPoolExecutor(4) as pool:
            todos = list(pool.map(lambda _: capture(), range(8)))
        self.assertTrue(all(t == todos[0] for t in todos))
        item = todos[0]
        self.assertEqual(item["state"], "todo")
        self.assertEqual(self.board.list_actions("Demo", "riley")[0]["owner"], "riley")
        with self.assertRaises(LedgerConflict):
            self.board.capture("Demo", "riley", "t", "Different", kind="todo")
        with self.assertRaises(LedgerConflict):
            self.board.capture("Demo", "other", "t", "Review wait", kind="todo")
        with self.assertRaises(LedgerConflict):
            self.board.resolve_action(
                "Demo", "outsider", "x", item["action_id"], 1, "evidence"
            )
        with self.assertRaises(LedgerConflict):
            self.board.resolve_action(
                "Demo", "riley", "x", item["action_id"], 99, "evidence"
            )
        done = self.board.resolve_action(
            "Demo", "riley", "x", item["action_id"], 1, "read QA receipt"
        )
        again = Ledger(self.path)
        self.assertEqual(
            done,
            again.resolve_action(
                "Demo", "riley", "x", item["action_id"], 1, "read QA receipt"
            ),
        )
        self.assertEqual(again.get_work("Demo", item["id"])["state"], "done")
        self.assertEqual(
            [e["command"] for e in again.events("Demo", item["id"])],
            ["capture", "resolve_action"],
        )

    def test_project_scope_and_archive_followup(self):
        def propose(key):
            return self.board.capture(
                "A",
                "riley",
                key,
                "Follow up",
                source="history",
                origin="sha256:archived:todo:495",
            )

        a = propose("first")
        b = propose("second")
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(self.board.list_actions("A"), [])
        self.assertEqual(self.board.list_work("B"), [])
        for read in (self.board.events, self.board.get_work):
            with self.assertRaises(LedgerNotFound):
                read("B", a["id"])
        with self.assertRaises(LedgerNotFound):
            self.board.transition("B", "riley", "t", a["id"], 1, "todo", owner="riley")
        bjob = self.board.capture("B", "riley", "first", "Distinct project")
        self.assertNotEqual(a["id"], bjob["id"])

    def test_triage_assignment_and_race(self):
        w = self.board.capture("A", "riley", "capture", "Review handoff")
        barrier = threading.Barrier(2)

        def route(owner):
            barrier.wait()
            try:
                return self.board.transition(
                    "A", "riley", owner, w["id"], w["version"], "todo", owner=owner
                )
            except LedgerConflict:
                return None

        with ThreadPoolExecutor(2) as pool:
            winners = [r for r in pool.map(route, ["Rae", "Riley"]) if r]
        self.assertEqual(len(winners), 1)
        self.assertEqual(self.board.list_actions("A")[0]["owner"], winners[0]["owner"])

    def test_blocker_resolves_without_accepting_work(self):
        work = self.board.capture("A", "riley", "c", "Confirm release")
        result = self.board.block(
            "A",
            "riley",
            "b",
            work["id"],
            1,
            "Rae",
            "Confirm current SHA",
            "Link gate",
            FUTURE(),
        )
        action = result["action_id"]
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT action_id,state FROM outbox").fetchall(),
                [(action, "pending")],
            )
        with self.assertRaises(LedgerConflict):
            self.board.transition("A", "riley", "triage", work["id"], 2, "needs_triage")
        self.board.resolve_action("A", "Rae", "resolve", action, 1, "SHA verified")
        self.assertEqual(self.board.get_work("A", work["id"])["state"], "blocked")
        result = self.board.transition(
            "A", "riley", "triage", work["id"], 2, "needs_triage"
        )
        self.assertEqual(result["version"], 3)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT state FROM outbox").fetchone()[0], "superseded"
            )
        with self.assertRaises(LedgerConflict):
            self.board.transition("A", "riley", "finish", work["id"], 3, "done")

    def test_roadmap_dates_are_set_and_cleared_without_changing_the_work_row(self):
        work = self.board.capture("A", "riley", "c", "Plan the release")
        # A new request has the day of its creation, with version 0: nobody set the days.
        created = work["created_at"][:10]
        self.assertEqual(self.board.work_dates("A"), {work["id"]: dict(start=created, target=created, version=0)})

        dated = self.board.schedule("A", "riley", "s1", work["id"], 0, "2026-11-09", "2026-11-20")
        self.assertEqual(dated, dict(id=work["id"], start="2026-11-09", target="2026-11-20", version=1))
        self.assertEqual(self.board.work_dates("A"), {work["id"]: dict(start="2026-11-09", target="2026-11-20", version=1)})

        cleared = self.board.schedule("A", "riley", "s2", work["id"], 1, None, None)
        self.assertEqual(cleared, dict(id=work["id"], start=None, target=None, version=2))
        # A Ready stage is approved at a work version, so moving a bar must leave the work row alone.
        self.assertEqual(self.board.get_work("A", work["id"]), work)
        self.assertEqual(
            [(e["command"], e["payload"].get("start")) for e in self.board.events("A", work["id"])],
            [("capture", None), ("schedule", "2026-11-09"), ("schedule", None)],
        )

    def test_roadmap_dates_refuse_a_stale_version(self):
        work = self.board.capture("A", "riley", "c", "Plan the release")
        self.board.schedule("A", "riley", "s1", work["id"], 0, "2026-11-09", "2026-11-20")

        with self.assertRaisesRegex(LedgerConflict, "Record changed"):
            self.board.schedule("A", "rae", "s2", work["id"], 0, "2026-12-01", "2026-12-05")

        self.assertEqual(self.board.work_dates("A")[work["id"]]["start"], "2026-11-09")

    def test_roadmap_dates_must_be_whole_days_with_the_target_not_before_the_start(self):
        work = self.board.capture("A", "riley", "c", "Plan the release")
        todo = self.board.capture("A", "riley", "t", "Water the plants", kind="todo")

        for start, target in [
            ("2026-11-20", "2026-11-09"),  # target before start
            ("2026-02-30", "2026-03-01"),  # no such day
            ("20261109", "20261120"),  # not YYYY-MM-DD
            ("2026-11-09", None),  # only one of the two
            ("", ""),
        ]:
            with self.subTest(start=start, target=target), self.assertRaises(LedgerInvalid):
                self.board.schedule("A", "riley", f"bad {start} {target}", work["id"], 0, start, target)
        with self.assertRaisesRegex(LedgerConflict, "Only requests"):
            self.board.schedule("A", "riley", "todo", todo["id"], 0, "2026-11-09", "2026-11-09")

        # The request keeps the days of its creation, and the to-do has no days.
        self.assertEqual(self.board.work_dates("A"), {work["id"]: dict(start=work["created_at"][:10], target=work["created_at"][:10], version=0)})

    def test_general_action_cannot_close_domain_check(self):
        item = self.board.capture("A", "riley", "intake", "Check outage")
        with sqlite3.connect(self.path) as db:
            action_id = db.execute(
                "INSERT INTO actions(project,work_id,kind,owner,body,resume_when,state,version,created_at,updated_at) "
                "VALUES (?,?,'ci_check','Rae','Verify two claims','','open',1,?,?)",
                ("A", item["id"], FUTURE(), FUTURE()),
            ).lastrowid
        with self.assertRaises(LedgerConflict):
            self.board.resolve_action(
                "A", "Rae", "complete", action_id, 1, "No domain check"
            )
        action = self.board.list_actions("A", "Rae")[0]
        self.assertEqual((action["state"], action["version"]), ("open", 1))

    def test_governed_request_cannot_be_closed_as_personal_todo(self):
        w = self.board.capture("A", "riley", "c", "Publish artifact")
        self.board.transition(
            "A",
            "riley",
            "r",
            w["id"],
            1,
            "ready",
            owner="alice",
            acceptance="Verified digest",
            plan=PLAN,
        )
        self.board.transition("A", "riley", "t", w["id"], 2, "needs_triage")
        with self.assertRaises(LedgerConflict):
            self.board.transition("A", "riley", "t2", w["id"], 3, "todo", owner="alice")
        self.assertEqual(self.board.list_actions("A"), [])

    def test_atomic_rollback_and_reuse_after_failure(self):
        with sqlite3.connect(self.path) as db:
            db.execute(
                "CREATE TRIGGER fail_event BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT,'fixture'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.board.capture(
                "A", "riley", "key", "No half-written action", kind="todo"
            )
        self.assertEqual(self.board.list_work("A"), [])
        self.assertEqual(self.board.list_actions("A"), [])
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TRIGGER fail_event")
        self.assertEqual(
            self.board.capture(
                "A", "riley", "key", "No half-written action", kind="todo"
            )["id"],
            1,
        )

    def test_a_board_file_cannot_be_opened_as_a_rehearsal_ledger(self):
        # A-13: a rehearsal uses a separate fixture-mode file.
        with self.assertRaises(LedgerInvalid):
            Ledger(self.path, rehearsal=True)

    def test_version_one_ledger_upgrades(self):
        # Turn the new ledger back into the version 1 file an earlier release wrote.
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TABLE messages")
            db.execute("DROP TABLE artifact_links")
            db.execute("DROP TABLE work_dates")
            db.execute("PRAGMA user_version=1")

        Ledger(self.path)

        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (3,))
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM work_dates").fetchone(), (0,))

    def test_newer_or_foreign_ledger_is_refused_untouched(self):
        newer = Path(self.temp.name) / "newer.sqlite"
        Ledger(newer)
        with sqlite3.connect(newer) as db:
            db.execute(f"PRAGMA user_version={_VERSION + 1}")
        foreign = Path(self.temp.name) / "foreign.sqlite"
        with sqlite3.connect(foreign) as db:
            db.execute("PRAGMA application_id=1")
            db.execute("PRAGMA user_version=2")
            db.execute("CREATE TABLE work(id INTEGER PRIMARY KEY)")

        for path in (newer, foreign):
            original = sha256(path.read_bytes()).hexdigest()
            with self.assertRaises(LedgerInvalid):
                Ledger(path)
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), original)

    def test_ready_needs_a_full_plan_and_a_proposed_change_returns_as_a_diff(self):
        w = self.board.capture("A", "riley", "c", "Publish artifact")
        incomplete = dict(PLAN)
        del incomplete["exclusions"]
        for plan, acceptance in (
            (None, "Verified digest"),
            (incomplete, "Verified digest"),
            (PLAN, " "),
        ):
            with self.assertRaises(LedgerInvalid):
                self.board.transition(
                    "A",
                    "riley",
                    "r",
                    w["id"],
                    1,
                    "ready",
                    owner="alice",
                    acceptance=acceptance,
                    plan=plan,
                )

        self.board.transition(
            "A",
            "riley",
            "r",
            w["id"],
            1,
            "ready",
            owner="alice",
            acceptance="Verified digest",
            plan=PLAN,
        )
        self.assertEqual(self.board.plan("A", w["id"]), PLAN)
        self.assertEqual(self.board.get_work("A", w["id"])["approved_by"], "riley")

        proposal = dict(PLAN, slice="Only the first artifact")
        self.board.transition(
            "A",
            "alice",
            "p",
            w["id"],
            2,
            "needs_triage",
            reason="Smaller slice",
            plan=proposal,
        )
        self.assertEqual(self.board.get_work("A", w["id"])["state"], "needs_triage")
        self.assertEqual(
            self.board.proposed_change("A", w["id"]),
            {"slice": ["Fixture plan", "Only the first artifact"]},
        )
        self.assertEqual(self.board.plan("A", w["id"]), PLAN)

    def test_triage_defers_to_a_date_asks_for_discovery_declines_and_links_duplicates(self):
        later = (datetime.now(timezone.utc).date() + timedelta(days=30)).isoformat()
        for key, state, until in (
            ("c2", "discovery", None),
            ("c3", "deferred", later),
            ("c4", "declined", None),
        ):
            w = self.board.capture("A", "riley", key, "Idea " + key)
            routed = self.board.transition(
                "A", "riley", "route-" + key, w["id"], 1, state, reason="Fixture", until=until
            )
            self.assertEqual(routed["state"], state)
            back = self.board.transition(
                "A", "riley", "back-" + key, w["id"], 2, "needs_triage"
            )
            self.assertEqual(back["state"], "needs_triage")

        original = self.board.capture("A", "riley", "o", "Faster import")
        copy = self.board.capture("A", "riley", "d", "Faster import, again")
        with self.assertRaises(LedgerInvalid):
            self.board.transition("A", "riley", "dup", copy["id"], 1, "duplicate")
        with self.assertRaises(LedgerConflict):
            self.board.transition(
                "A", "riley", "dup", copy["id"], 1, "duplicate", duplicate_of=copy["id"]
            )
        self.board.transition(
            "A", "riley", "dup", copy["id"], 1, "duplicate", duplicate_of=original["id"]
        )
        self.assertEqual(self.board.get_work("A", copy["id"])["state"], "duplicate")
        self.assertEqual(
            self.board.events("A", copy["id"])[-1]["payload"]["duplicate_of"],
            original["id"],
        )

    def test_no_request_moves_to_on_hold_and_later_needs_a_date_at_most_90_days_away(self):
        # An item set aside with no next step is forgotten, so On hold (parked) is closed.
        today = datetime.now(timezone.utc).date()
        w = self.board.capture("A", "riley", "c", "Idea")
        with self.assertRaises(LedgerConflict):
            self.board.transition("A", "riley", "park", w["id"], 1, "parked")
        with self.assertRaisesRegex(LedgerInvalid, "Later needs the date it comes back"):
            self.board.transition("A", "riley", "later", w["id"], 1, "deferred")
        with self.assertRaisesRegex(LedgerInvalid, "only Later has one"):
            self.board.transition("A", "riley", "decline", w["id"], 1, "declined", until=str(today + timedelta(days=5)))
        for day in (today, today + timedelta(days=91)):
            with self.assertRaisesRegex(LedgerInvalid, "at most 90 days"):
                self.board.transition("A", "riley", f"later-{day}", w["id"], 1, "deferred", until=str(day))

        self.board.transition("A", "riley", "later-ok", w["id"], 1, "deferred", until=str(today + timedelta(days=90)))

        self.assertEqual(self.board.deferred_until("A"), {w["id"]: str(today + timedelta(days=90))})

    def test_a_duplicate_never_points_at_another_duplicate(self):
        first = self.board.capture("A", "riley", "a", "Import is slow")
        second = self.board.capture("A", "riley", "b", "Import is slow again")
        third = self.board.capture("A", "riley", "c", "Import still slow")
        self.board.transition(
            "A", "riley", "a-dup", first["id"], 1, "duplicate",
            duplicate_of=second["id"],
        )

        # first already points at second, so second must stay the original.
        with self.assertRaisesRegex(LedgerConflict, "it stays the original"):
            self.board.transition(
                "A", "riley", "b-dup", second["id"], 1, "duplicate",
                duplicate_of=third["id"],
            )
        # Nor may a new duplicate point at first, which is itself a duplicate.
        with self.assertRaisesRegex(LedgerConflict, "Link the duplicate to the original"):
            self.board.transition(
                "A", "riley", "c-dup", third["id"], 1, "duplicate",
                duplicate_of=first["id"],
            )

        # Once first returns to triage, second is free to become a duplicate.
        self.board.transition("A", "riley", "a-back", first["id"], 2, "needs_triage")
        self.board.transition(
            "A", "riley", "b-dup-later", second["id"], 1, "duplicate",
            duplicate_of=third["id"],
        )
        self.assertEqual(self.board.get_work("A", second["id"])["state"], "duplicate")

    def test_capture_receipt_and_issue_intake(self):
        w = self.board.capture("Demo", "riley", "c", "Fix tokenizer crash")
        self.assertEqual(
            receipt(w),
            {
                "id": w["id"],
                "destination": "Work → New requests",
                "owner": "riley",
                "next_step": "A steward decides on the request",
                "source": "board",
                "source_link": f"/work/{w['id']}",
            },
        )

        self.board.describe_issue(
            "Demo",
            "riley",
            "i",
            w["id"],
            shepherd="rae",
            size="M",
            criteria="Crash test passes",
            requirements="One 24 GB GPU",
        )
        self.assertEqual(
            self.board.issue_intake("Demo", w["id"]),
            {
                "id": w["id"],
                "shepherd": "rae",
                "size": "M",
                "criteria": "Crash test passes",
                "requirements": "One 24 GB GPU",
            },
        )
        todo = self.board.capture("Demo", "riley", "t", "Reply", kind="todo")
        with self.assertRaises(LedgerConflict):
            self.board.describe_issue(
                "Demo",
                "riley",
                "i2",
                todo["id"],
                shepherd="rae",
                size="S",
                criteria="None",
                requirements="None",
            )

    def test_messages_keep_their_speaker_and_artifacts_link_by_checksum(self):
        w = self.board.capture("A", "riley", "c", "Review export")
        self.board.post_message(
            "A",
            "agent",
            "m",
            w["id"],
            "Customer asked for CSV",
            speaker="rae",
            visibility="private",
        )
        self.board.attach_artifact(
            "A", "agent", "a", w["id"], "vault://reports/1", "ab" * 32, scope="QA"
        )
        with self.assertRaises(LedgerInvalid):
            self.board.attach_artifact(
                "A", "agent", "a2", w["id"], "vault://reports/2", "unhashed", scope="QA"
            )

        [message] = self.board.messages("A", w["id"])
        self.assertEqual(
            (message["speaker"], message["actor"], message["visibility"]),
            ("rae", "agent", "private"),
        )
        [link] = self.board.artifacts("A", w["id"])
        self.assertEqual(
            (link["uri"], link["sha256"], link["scope"]),
            ("vault://reports/1", "ab" * 32, "QA"),
        )


if __name__ == "__main__":
    unittest.main()


def test_a_request_in_new_requests_takes_a_new_text_and_a_ready_one_refuses_it(tmp_path):
    ledger = Ledger(tmp_path / "work.sqlite")
    item = ledger.capture("P", "riley", "c1", "Write the gate report", detail="Waits for board items: GF-7, GF-9.")

    changed = ledger.rewrite("P", "riley", "w1", item["id"], 1, "Waits for board items: GF-7.")

    assert (changed["detail"], changed["version"]) == ("Waits for board items: GF-7.", 2)
    assert ledger.get_work("P", item["id"])["detail"] == "Waits for board items: GF-7."
    with pytest.raises(LedgerConflict, match="Record changed"):
        ledger.rewrite("P", "riley", "w2", item["id"], 1, "Other text")
    ledger.transition("P", "riley", "r1", item["id"], 2, "ready", owner="riley", acceptance="The report exists",
                      plan=PLAN)
    with pytest.raises(LedgerConflict, match="Only a request in New requests"):
        ledger.rewrite("P", "riley", "w3", item["id"], 3, "Other text")
