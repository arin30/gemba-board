from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import tempfile
import threading
import unittest
from gemba.work import fence
from gemba.work.ledger import Ledger, LedgerConflict


class IndependentWitness(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ledger = Ledger(self.root / "board", rehearsal=True)
        self.path = self.root / "independent"
        with closing(self.ledger._connect()) as db:
            self.zero = fence.seed(db)
        self.identity = fence.provision(
            self.path, self.ledger.installation, 1, self.zero
        )
        self.cfg = self.identity | {"transport": "fixture-file", "path": str(self.path)}

    def test_only_one_fork_wins_compare_and_swap(self):
        start = threading.Barrier(2)

        def advance(digest):
            head = self.zero | {"seq": 1, "digest": digest * 64}
            start.wait()
            try:
                return fence.serve(
                    self.path,
                    self.identity | {"op": "advance", "prior": self.zero, "next": head},
                )
            except fence.FenceError:
                return None

        with ThreadPoolExecutor(2) as pool:
            allowed = [r for r in pool.map(advance, ["1", "2"]) if r]
        self.assertEqual(len(allowed), 1)
        winner = allowed[0]["head"]
        reply = fence.serve(
            self.path,
            self.identity | {"op": "advance", "prior": self.zero, "next": winner},
        )
        self.assertEqual(reply["head"], winner)
        with self.assertRaises(fence.FenceError):
            fence.serve(
                self.path,
                self.identity | {"op": "advance", "prior": winner, "next": self.zero},
            )

    def test_crash_after_remote_advance_holds_and_no_local_effect(self):
        fence.attach(self.ledger, self.cfg)
        with closing(self.ledger._connect()) as db, db:
            db.execute(
                "CREATE TRIGGER crash_after_witness BEFORE UPDATE ON witness_anchor "
                "BEGIN SELECT RAISE(ABORT,'fixture'); END"
            )
        with self.assertRaises(LedgerConflict):
            self.ledger.capture("A", "owner", "fixture", "Cannot partly commit")
        self.assertEqual(self.ledger.list_work("A"), [])
        self.assertEqual(
            fence.serve(self.path, self.identity | {"op": "read"})["head"]["seq"], 1
        )
        with self.assertRaises(LedgerConflict):
            self.ledger.capture("A", "owner", "again", "Stale head")
        self.assertEqual(self.ledger.list_work("A"), [])

    def test_unreachable_witness_and_cached_positive_fail_closed(self):
        fence.attach(self.ledger, self.cfg)
        self.ledger.capture("A", "owner", "first", "Durable")
        self.path.rename(self.root / "temporarily-offline")
        with self.assertRaises(LedgerConflict):
            self.ledger.capture("A", "owner", "first", "Durable")
        self.assertFalse(self.path.exists())
        self.assertEqual(len(self.ledger.list_work("A")), 1)

    def test_live_board_cannot_attach_fixture_witness(self):
        live = Ledger(self.root / "live")
        with self.assertRaises(fence.FenceError):
            fence.attach(live, self.cfg)
