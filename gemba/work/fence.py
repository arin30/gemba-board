"""Independent compare-and-swap witness for a single enrolled board epoch.

Production transport is authenticated SSH to an independently administered witness.
The restricted SSH principal may invoke only 'serve'. Provisioning is an offline
custodian operation. Nothing here automatically elects a replacement, rewinds the
witness, recreates a missing database or adopts a browser-provided endpoint.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
from contextlib import ExitStack
from contextlib import closing
from uuid import uuid4


class FenceError(ValueError):
    pass


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _validate(head):
    if (
        not isinstance(head, dict)
        or set(head) != {"seq", "digest", "generation"}
        or type(head["seq"]) is not int
        or head["seq"] < 0
        or type(head["generation"]) is not int
        or head["generation"] < 1
        or not isinstance(head["digest"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", head["digest"])
    ):
        raise FenceError("Invalid witness head")
    return head


def seed(db):
    authority = db.execute(
        "SELECT installation,generation FROM authority WHERE singleton=1"
    ).fetchone()
    digest = hashlib.sha256(canonical(dict(authority)))
    for row in db.execute(
        "SELECT project,key,fingerprint,response,event_id FROM commands ORDER BY event_id"
    ):
        digest.update(canonical(list(row)))
    return {
        "seq": 0,
        "digest": digest.hexdigest(),
        "generation": authority["generation"],
    }


def provision(path, board, epoch, head):
    _validate(head)
    if (
        head["seq"]
        or not isinstance(board, str)
        or type(epoch) is not int
        or epoch < 1
    ):
        raise FenceError("Custodian must enroll a bootstrap head")
    path = Path(path)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    witness = str(uuid4())
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA fullfsync=ON")
        db.execute(
            "CREATE TABLE fence(singleton INTEGER PRIMARY KEY CHECK(singleton=1),witness TEXT NOT NULL,"
            "board TEXT NOT NULL,epoch INTEGER NOT NULL,head BLOB NOT NULL)"
        )
        db.execute(
            "INSERT INTO fence VALUES(1,?,?,?,?)",
            (witness, board, epoch, canonical(head)),
        )
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return {"witness": witness, "board": board, "epoch": epoch}


def serve(path, request):
    if not isinstance(request, dict):
        raise FenceError("Invalid witness request")
    op = request.get("op")
    keys = {"op", "witness", "board", "epoch"} | (
        {"prior", "next"} if op == "advance" else set()
    )
    if op not in {"read", "advance"} or set(request) != keys:
        raise FenceError("Unsupported witness command")
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise FenceError("Enrolled witness store unavailable")
    with (
        closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=5)
        ) as db,
        db,
    ):
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA fullfsync=ON")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT witness,board,epoch,head FROM fence WHERE singleton=1"
        ).fetchone()
        if not row or tuple(row[:3]) != (
            request["witness"],
            request["board"],
            request["epoch"],
        ):
            raise FenceError("Witness identity, board or epoch differs")
        head = _validate(json.loads(row[3]))
        if op == "advance":
            old = _validate(request["prior"])
            new = _validate(request["next"])
            if (
                new["seq"] != old["seq"] + 1
                or new["digest"] == old["digest"]
                or new["generation"] not in {old["generation"], old["generation"] + 1}
            ):
                raise FenceError("Witness refuses a generation or sequence rewind")
            if head != new:
                if head != old:
                    raise FenceError(
                        "Independent witness is ahead or belongs to another history"
                    )
                db.execute(
                    "UPDATE fence SET head=? WHERE singleton=1", (canonical(new),)
                )
                head = new
        return {"witness": row[0], "board": row[1], "epoch": row[2], "head": head}


class Witness:
    def __init__(self, configuration):
        self.config = dict(configuration)
        self.identity = {k: self.config[k] for k in ("witness", "board", "epoch")}
        self.remote = self.config.get("transport") == "ssh"
        if self.remote:
            required = {
                "witness",
                "board",
                "epoch",
                "transport",
                "host",
                "known_hosts",
                "identity_file",
            }
        elif self.config.get("transport") == "fixture-file":
            required = {"witness", "board", "epoch", "transport", "path"}
        else:
            raise FenceError("No authorized independent witness transport")
        if (
            set(self.config) != required
            or type(self.identity["epoch"]) is not int
            or self.identity["epoch"] < 1
        ):
            raise FenceError("Incomplete externally configured witness identity")
        if self.remote:
            if not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,250}", self.config["host"]
            ):
                raise FenceError("Invalid enrolled SSH endpoint")
            for key in ("known_hosts", "identity_file"):
                path = Path(self.config[key])
                if not path.is_absolute() or path.is_symlink() or not path.is_file():
                    raise FenceError("Pinned SSH identities are required")
            if Path(self.config["identity_file"]).stat().st_mode & 0o077:
                raise FenceError("Witness SSH identity is not private")

    def locator(self):
        if not self.remote:
            return {
                "transport": "fixture-file",
                "path": str(Path(self.config["path"]).resolve()),
                **self.identity,
            }
        return {
            "transport": "ssh",
            "host": self.config["host"],
            "port": 22,
            "forced_command": "gemba-witness",
            "host_keys_sha256": hashlib.sha256(
                Path(self.config["known_hosts"]).read_bytes()
            ).hexdigest(),
            "ssh_identity_sha256": hashlib.sha256(
                Path(self.config["identity_file"]).read_bytes()
            ).hexdigest(),
            **self.identity,
        }

    def pin(self, locator):
        if self.locator() != locator:
            raise FenceError(
                "SSH witness endpoint or pinned cryptographic identity has changed"
            )
        self.approved_locator = locator

    def request(self, operation, **args):
        req = self.identity | {"op": operation} | args
        if self.remote:
            refresh = getattr(self, "refresh_authority", None)
            if refresh is None:
                raise FenceError(
                    "Remote witness requires a current independent owner activation"
                )
            refresh()
            if getattr(self, "approved_locator", None) != self.locator():
                raise FenceError(
                    "The witness transport has no current independent binding"
                )
            try:
                # Give SSH immutable snapshots of the exact verified bytes. Linux procfs
                # exposes anonymous files without leaving another key on persistent storage.
                with ExitStack() as files:
                    paths = {}
                    if not Path("/proc/self/fd").is_dir():
                        raise FenceError(
                            "Production SSH witness transport requires the Linux board runtime"
                        )
                    for key, field in (
                        ("known_hosts", "host_keys_sha256"),
                        ("identity_file", "ssh_identity_sha256"),
                    ):
                        data = Path(self.config[key]).read_bytes()
                        if (
                            len(data) > 1024 * 1024
                            or hashlib.sha256(data).hexdigest()
                            != self.approved_locator[field]
                        ):
                            raise FenceError(
                                "Witness SSH credentials changed before the request"
                            )
                        file = files.enter_context(tempfile.TemporaryFile())
                        os.fchmod(file.fileno(), 0o600)
                        file.write(data)
                        file.flush()
                        file.seek(0)
                        paths[key] = f"/proc/{os.getpid()}/fd/{file.fileno()}"
                    cmd = [
                        "ssh",
                        "-T",
                        "-F",
                        "/dev/null",
                        "-o",
                        "BatchMode=yes",
                        "-o",
                        "StrictHostKeyChecking=yes",
                        "-o",
                        "IdentitiesOnly=yes",
                        "-o",
                        "IdentityAgent=none",
                        "-o",
                        "ForwardAgent=no",
                        "-o",
                        "VerifyHostKeyDNS=no",
                        "-o",
                        "GlobalKnownHostsFile=/dev/null",
                        "-o",
                        "UserKnownHostsFile=" + paths["known_hosts"],
                        "-o",
                        "ConnectTimeout=3",
                        "-i",
                        paths["identity_file"],
                        self.config["host"],
                        "gemba-witness",
                    ]
                    result = subprocess.run(
                        cmd, input=canonical(req), capture_output=True, timeout=8
                    )
                if result.returncode or len(result.stdout) > 8192:
                    raise FenceError(
                        "Independent SSH witness unavailable; admissions held"
                    )
                answer = json.loads(result.stdout)
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                raise FenceError(
                    "Independent SSH witness could not confirm its head"
                ) from exc
        else:
            answer = serve(self.config["path"], req)
        if any(answer.get(k) != v for k, v in self.identity.items()):
            raise FenceError("Witness reply belongs to another enrollment")
        return _validate(answer.get("head"))


def private_file(path, value):
    data = canonical(value)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def local_head(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='witness_anchor'"
    ).fetchone():
        return None
    row = db.execute(
        "SELECT witness,head FROM witness_anchor WHERE singleton=1"
    ).fetchone()
    return (row["witness"], _validate(json.loads(row["head"]))) if row else None


def read_binding(path):
    if (
        path.is_symlink()
        or not path.is_file()
        or path.stat().st_mode & 0o077
        or path.stat().st_uid not in {0, os.getuid()}
    ):
        raise FenceError(
            "External witness enrollment pointer is unavailable or insecure"
        )
    return Witness(json.loads(path.read_bytes()))


def trust_live(ledger, client):
    # Trusted process configuration is outside the writable ledger and witness pointer.
    from gemba.vault.authority_enrollment import external_enrollment, verify_activation

    enrollment = external_enrollment()
    if (
        client.identity["board"] != enrollment.board
        or client.identity["epoch"] != enrollment.epoch
    ):
        raise FenceError(
            "Witness board or epoch differs from the external owner enrollment"
        )
    client.refresh_authority = lambda: verify_activation(
        ledger, external_enrollment(), client
    )
    verify_activation(ledger, enrollment, client)


def check(db, ledger, *, required=False, remote=False):
    pointer = ledger.path.with_name(ledger.path.name + ".witness.json")
    local = local_head(db)
    if local is None and not pointer.exists() and not required:
        return None
    if local is None:
        raise FenceError("Snapshot predates the enrolled independent witness")
    client = read_binding(pointer)
    if (
        local[0] != client.identity["witness"]
        or ledger.installation != client.identity["board"]
        or remote
        and not client.remote
    ):
        raise FenceError(
            "Witness or transport differs from the externally enrolled authority"
        )
    mode = db.execute("SELECT mode FROM authority WHERE singleton=1").fetchone()[0]
    if mode != "rehearsal":
        if not client.remote:
            raise FenceError("Live enrollment requires an independent SSH witness")
        trust_live(ledger, client)
    head = client.request("read")
    generation = db.execute("SELECT generation FROM authority").fetchone()[0]
    if local[1] != head or generation != head["generation"]:
        raise FenceError(
            "Ledger has been rewound, forked or not confirmed by the independent witness"
        )
    return client, head


def advance(db, binding, command_digest):
    if binding is None:
        return
    client, prev = binding
    auth = db.execute("SELECT generation FROM authority").fetchone()
    head = {
        "seq": prev["seq"] + 1,
        "digest": hashlib.sha256(
            canonical([prev, command_digest, dict(auth)])
        ).hexdigest(),
        "generation": auth["generation"],
    }
    ack = client.request("advance", prior=prev, next=head)
    if ack != head:
        raise FenceError("Independent witness did not accept this exact commit")
    db.execute("UPDATE witness_anchor SET head=? WHERE singleton=1", (canonical(head),))


def attach(ledger, configuration):
    client = Witness(configuration)
    pointer = ledger.path.with_name(ledger.path.name + ".witness.json")
    with closing(ledger._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        mode = db.execute("SELECT mode FROM authority").fetchone()[0]
        if mode != "rehearsal" and not client.remote:
            raise FenceError("Live boards require separately enrolled SSH custody")
        if local_head(db) is not None:
            raise FenceError(
                "Existing witness cannot be replaced by restoring or attaching a new store"
            )
        if client.identity["board"] != ledger.installation:
            raise FenceError("Wrong board")
        head = seed(db)
        if mode != "rehearsal":
            trust_live(ledger, client)
        if client.request("read") != head:
            raise FenceError(
                "Witness has not been provisioned for this exact baseline"
            )
        if pointer.exists():
            if read_binding(pointer).config != client.config:
                raise FenceError("Existing pointer differs from proposed enrollment")
        else:
            private_file(pointer, configuration)
        db.execute(
            "CREATE TABLE IF NOT EXISTS witness_anchor(singleton INTEGER PRIMARY KEY CHECK(singleton=1),witness TEXT NOT NULL,head BLOB NOT NULL)"
        )
        db.execute(
            "INSERT INTO witness_anchor VALUES(1,?,?)",
            (client.identity["witness"], canonical(head)),
        )
        return head


def main(argv=None):
    import argparse
    import sys
    from gemba.work.ledger import Ledger

    p = argparse.ArgumentParser(description=__doc__)
    actions = p.add_subparsers(dest="op", required=True)
    q = actions.add_parser("seed")
    q.add_argument("ledger", type=Path)
    q.add_argument("--rehearsal", action="store_true")
    q = actions.add_parser("attach")
    q.add_argument("ledger", type=Path)
    q.add_argument("config", type=Path)
    q.add_argument("--rehearsal", action="store_true")
    q = actions.add_parser("provision")
    q.add_argument("database", type=Path)
    q.add_argument("seed", type=Path)
    q.add_argument("epoch", type=int)
    q = actions.add_parser("serve")
    q.add_argument("database", type=Path)
    args = p.parse_args(argv)
    try:
        if args.op == "serve":
            raw = sys.stdin.buffer.read(8193)
            if len(raw) > 8192:
                raise FenceError("Oversize witness message")
            result = serve(args.database, json.loads(raw))
        elif args.op == "provision":
            packet = json.loads(args.seed.read_bytes())
            result = provision(
                args.database, packet["board"], args.epoch, packet["head"]
            )
        else:
            if not args.ledger.is_file():
                raise FenceError("Use an existing work ledger")
            ledger = Ledger(args.ledger, rehearsal=args.rehearsal)
            if args.op == "attach":
                result = attach(ledger, json.loads(args.config.read_bytes()))
            else:
                with closing(ledger._connect()) as db:
                    db.execute("BEGIN IMMEDIATE")
                    result = {"board": ledger.installation, "head": seed(db)}
        print(canonical(result).decode())
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        print("Witness held:", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
