from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import time

import pytest
from gemba_main import vault_receiver
from gemba_main.operator_receipts import OperatorReceipts
from gemba_main.protection import Held, Policy, _json
from gemba_main.ledger import Ledger
from gemba_main.vault_catalog import Catalog, FILE, initialize, seal
from test_protection import FixtureKeys


def test_catalog_required_before_ack_and_survives_both_sources(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    remote = root / "independent"
    remote.mkdir(mode=0o700)
    origin = root / "board"
    origin.mkdir(mode=0o700)
    ledger = Ledger(origin / "work.sqlite")
    board = ledger.installation
    keys = FixtureKeys()
    policy = Policy("vault", "A" * 40, ("B" * 40, "C" * 40))
    config = dict(root=str(remote), board=board, vault=policy.vault, signer=policy.signer,
                  recipients=policy.recipients, gpg_home="isolated", projects=["Demo"])
    monkeypatch.setattr(vault_receiver, "_trusted", lambda *_: _json(config))
    monkeypatch.setattr(vault_receiver, "GPG", lambda *_: keys)
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "gemba-store-operator-event")

    def send(bundle):
        with bundle.open("rb") as stream:
            return vault_receiver.receive(Path("/unread-fixture-config"), stream)

    operator = OperatorReceipts(origin, ledger, policy, keys, send, {"Demo"}, time.time() + 300)
    fields = {"title": "A private original", "detail": "Exact bytes", "kind": "todo"}
    with pytest.raises(Held):
        operator.prepare("Demo", "owner", "create", "/work", fields)
    assert not (remote / FILE).exists()
    assert not tuple(remote.iterdir())
    initialize(remote, board)
    with pytest.raises(Held):
        initialize(remote, board)
    with monkeypatch.context() as fault:
        fault.setattr(Catalog, "record", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(Held):
            operator.prepare("Demo", "owner", "create", "/work", fields)
    first = next(remote.glob("*/receipt.gpg")).read_bytes()
    operator.prepare("Demo", "owner", "create", "/work", fields)
    ledger.capture("Demo", "owner", "create", fields["title"], detail=fields["detail"], kind="todo")
    operator.finish("Demo", "owner", "create")
    with closing(sqlite3.connect(remote / FILE)) as db:
        receipts = [r[0] for r in db.execute("SELECT receipt_sha256 FROM receipts")]
    assert len(receipts) == 2 and sha256(first).hexdigest() in receipts
    copy = root / "vault-cut.sqlite"
    seal(remote, board, copy)
    with closing(sqlite3.connect(copy)) as db:
        assert [r[0] for r in db.execute("SELECT receipt_sha256 FROM receipts")] == receipts
    assert b"A private original" not in copy.read_bytes()
    with closing(sqlite3.connect(remote / FILE)) as db, db:
        db.execute("DELETE FROM receipts WHERE event LIKE '%-intent'")
    with pytest.raises(Held):
        seal(remote, board, root / "dropping-an-event.sqlite")
    (remote / FILE).unlink()
    with pytest.raises(Held):
        initialize(remote, board)
    assert not (remote / FILE).exists()


def test_catalog_refuses_conflict_foreign_board_and_insecure_files(tmp_path):
    root = tmp_path.resolve(); initialize(root, "board")
    catalog = Catalog(root, "board")
    valid = {"metadata": {"board": "board"}, "project": "Demo", "event": "one"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: catalog.record(valid, b"existing"), range(8)))
    for value, signed in ((valid, b"different"), (valid | {"metadata": {"board": "wrong"}}, b"existing")):
        with pytest.raises(Held):
            catalog.record(value, signed)
    with closing(sqlite3.connect(root / FILE)) as db:
        assert db.execute("select count(*) from receipts").fetchone() == (1,)
    (root / FILE).chmod(0o644)
    with pytest.raises(Held):
        catalog.record(valid, b"existing")

