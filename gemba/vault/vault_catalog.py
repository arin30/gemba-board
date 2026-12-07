"""Durable index of operator receipts on the independently administered vault."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import stat
import tempfile

from gemba.work.protection import Held, _hash, _id, _json, _sync_dir, _file_digest

APPLICATION_ID = 0x47435632
SEALED_ID = 0x47435332
FILE = "operator-catalog.sqlite"


def private_root(root):
    root = Path(root).absolute()
    info = root.stat()
    if (root.resolve(strict=True) != root or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise Held("Use a canonical, private directory owned by the vault account")
    return root


def initialize(root, board):
    """Enrollment only. A receiver must never recreate a lost or rolled-back index."""
    path = private_root(root) / FILE
    board = _id(board)
    if any(path.parent.iterdir()):
        raise Held("Enroll new custody on an empty vault; reconcile existing media separately")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        db.execute(f"PRAGMA application_id={APPLICATION_ID}")
        db.execute("CREATE TABLE enrollment (singleton INTEGER PRIMARY KEY CHECK(singleton=1), board TEXT NOT NULL)")
        db.execute("INSERT INTO enrollment VALUES(1,?)", (board,))
        db.execute("""CREATE TABLE receipts (
            project TEXT NOT NULL, event TEXT NOT NULL, manifest_sha256 TEXT NOT NULL,
            receipt_sha256 TEXT NOT NULL, PRIMARY KEY(project,event))""")
    _sync_dir(path.parent)


def check_board(db, board, application_id=APPLICATION_ID):
    if (db.execute("PRAGMA application_id").fetchone() != (application_id,)
            or db.execute("SELECT board FROM enrollment").fetchall() != [(_id(board),)]):
        raise Held("Receipt catalog belongs to a different installation")


def check_file(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise Held("Recovery receipt catalog has unsafe ownership or file mode")


class Catalog:
    def __init__(self, root, board):
        self.path = private_root(root) / FILE
        self.board = _id(board)
        check_file(self.path)
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            check_board(db, self.board)

    def record(self, manifest, signed):
        if manifest["metadata"].get("board") != self.board:
            raise Held("Operator deposit belongs to another installation")
        check_file(self.path)
        row = (manifest["project"], manifest["event"], _hash(_json(manifest)), _hash(signed))
        # mode=rw forbids a restarted receiver from accepting against an empty replacement.
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            check_board(db, self.board)
            prior = db.execute("SELECT manifest_sha256,receipt_sha256 FROM receipts WHERE project=? AND event=?", row[:2]).fetchone()
            if prior is None:
                db.execute("INSERT INTO receipts VALUES(?,?,?,?)", row)
            elif prior != row[2:]:
                raise Held("Catalog and vault disagree on a protected event")


def seal(root, board, output):
    """Cut quiescent operator media; detect missing, foreign or independently rolled-back index entries."""
    root = private_root(root)
    output = Path(output).absolute()
    parent = private_root(output.parent)
    if output.is_relative_to(root) or output.exists() or output.is_symlink():
        raise Held("Use a new private output outside the vault")
    catalog = Catalog(root, board)
    with closing(sqlite3.connect(catalog.path.as_uri() + "?mode=rw", uri=True)) as locked:
        locked.execute("PRAGMA trusted_schema=OFF")
        locked.execute("BEGIN IMMEDIATE")
        check_board(locked, board)
        expected = {
            _hash(_json([p, e])): digest for p, e, digest in
            locked.execute("SELECT project,event,receipt_sha256 FROM receipts")
        }
        def names():
            return {entry.name for entry in root.iterdir() if entry.name != FILE}
        if not expected or names() != expected.keys():
            raise Held("Operator catalog and vault media differ; reconcile the recovery cut")
        for name, digest in expected.items():
            event = root / name
            info = event.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or {p.name for p in event.iterdir()} != {"archive.gpg", "receipt.gpg"}):
                raise Held("Unexpected vault media directory")
            for member in (event / "receipt.gpg", event / "archive.gpg"):
                check_file(member)
            receipt = event / "receipt.gpg"
            if not 0 < receipt.stat().st_size <= 262144 or _file_digest(receipt) != digest:
                raise Held("Catalog differs from the receipt on independent media")
        with tempfile.TemporaryDirectory(dir=parent) as stage:
            pending = Path(stage) / "sealed.sqlite"
            pending.touch(mode=0o600)
            with closing(sqlite3.connect(catalog.path.as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(pending)) as dest:
                src.backup(dest)
                dest.execute(f"PRAGMA application_id={SEALED_ID}")
                dest.commit()
                if dest.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise Held("Catalog cut is inconsistent")
            if names() != expected.keys():
                raise Held("Vault changed during recovery cut")
            with pending.open("rb") as f:
                os.fsync(f.fileno())
            os.link(pending, output)
            _sync_dir(parent)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="cmd", required=True)
    init = cmds.add_parser("init", help="enroll a new, empty operator-only vault")
    cut = cmds.add_parser("cut", help="seal the quiescent independently stored operator catalog")
    for cmd in (init, cut):
        cmd.add_argument("--root", required=True, type=Path)
        cmd.add_argument("--board", required=True)
    cut.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.cmd == "init":
        initialize(args.root, args.board)
    else:
        seal(args.root, args.board, args.output)
