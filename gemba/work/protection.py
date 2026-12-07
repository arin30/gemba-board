"""Durable source journal and offline custody protocol. No command starts workers.

A board may pass its V2 ledger path as database; a source spool uses its own private
database and root. The custodian stores bundles under its own administration, with
the separately configured GPG identity. A signature attests a particular vault and
archive. Its physical independence, operators and key custody must be qualified at
installation. Vault contents are append-only, even after a local spool is pruned.
"""

import base64
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import subprocess
import tarfile
import tempfile
from uuid import uuid4
from types import SimpleNamespace

if __package__:
    from gemba.work import fence
else:
    import fence


class ProtectionError(ValueError):
    pass


class Held(ProtectionError):
    pass


class UnusableVaultCopy(Held):
    """This enrolled medium does not have the pinned immutable event."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _json(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()


def _hash(data):
    return sha256(data).hexdigest()


def _id(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 512
        or any(ord(c) < 32 for c in value)
    ):
        raise ProtectionError("Invalid record identity")
    return value


def _name(value):
    _id(value)
    if (
        value.startswith("/")
        or "\\" in value
        or any(part in (".", "..", "") for part in value.split("/"))
    ):
        raise ProtectionError("Unsafe logical object name")
    return value


def _sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _mkdir(path):
    path = Path(path)
    if not path.exists():
        path.mkdir(mode=0o700)
        _sync_dir(path.parent)
    if path.is_symlink() or not path.is_dir():
        raise ProtectionError("Use an owned data directory")
    return path


def _write_new(path, data):
    with path.open("xb") as out:
        os.chmod(path, 0o600)
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    _sync_dir(path.parent)


def _copy(source, dest=None):
    digest = sha256()
    size = 0
    while chunk := source.read(1024 * 1024):
        size += len(chunk)
        digest.update(chunk)
        if dest is not None:
            dest.write(chunk)
    return digest.hexdigest(), size


def _file_digest(path):
    with path.open("rb") as stream:
        return _copy(stream)[0]


def _fingerprint(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", value
    ):
        raise ProtectionError("Provide a full OpenPGP fingerprint")
    return value.upper()


@dataclass(frozen=True)
class Policy:
    vault: str
    signer: str
    recipients: tuple

    def __post_init__(self):
        _id(self.vault)
        object.__setattr__(self, "signer", _fingerprint(self.signer))
        recipients = tuple(sorted({_fingerprint(f) for f in self.recipients}))
        if len(recipients) < 2:
            raise ProtectionError(
                "Configure distinct recovery recipients for independent custodians"
            )
        object.__setattr__(self, "recipients", recipients)


class GPG:
    def __init__(self, home):
        self.home = Path(home).resolve(strict=True)
        if not self.home.is_dir():
            raise ProtectionError("An explicit GPG home directory is required")

    def _run(self, args, data=None, stream=None):
        cmd = [
            "gpg",
            "--no-options",
            "--homedir",
            str(self.home),
            "--batch",
            "--no-tty",
            "--pinentry-mode",
            "error",
            "--no-auto-key-retrieve",
            "--auto-key-locate",
            "clear",
            "--status-fd",
            "2",
            *args,
        ]
        result = subprocess.run(
            cmd,
            input=data,
            stdin=stream,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        status = [
            line[9:].split()
            for line in result.stderr.decode("utf-8", "replace").splitlines()
            if line.startswith("[GNUPG:] ")
        ]
        if result.returncode or any(
            s
            and s[0]
            in {
                "BADSIG",
                "ERRSIG",
                "REVKEYSIG",
                "EXPKEYSIG",
                "EXPSIG",
                "BADMDC",
                "DECRYPTION_FAILED",
            }
            for s in status
        ):
            raise Held(
                "OpenPGP operation failed; verify key status and custodian access"
            )
        return result.stdout, status

    def encrypt(self, source, dest, recipients):
        args = ["--trust-model", "always", "--output", str(dest)]
        for recipient in recipients:
            args += ["--recipient", _fingerprint(recipient)]
        source.seek(0)
        self._run([*args, "--encrypt", "--", "-"], stream=source)

    def sign(self, body, signer):
        return self._run(
            ["--local-user", _fingerprint(signer), "--output", "-", "--sign"],
            _json(body),
        )[0]

    def verify(self, signed, signer):
        raw, status = self._run(["--output", "-", "--decrypt"], signed)
        valid = [s for s in status if s and s[0] == "VALIDSIG"]
        if (
            len(valid) != 1
            or len(valid[0]) < 11
            or valid[0][-1].upper() != _fingerprint(signer)
        ):
            raise Held("Receipt is not signed by the pinned custodian")
        if len(raw) > 65536:
            raise ProtectionError("Oversize custody receipt")
        return json.loads(raw)

    def decrypt(self, source, dest, *, recipients=()):
        if hasattr(source, "read"):
            source.seek(0)
            _, status = self._run(
                ["--output", str(dest), "--decrypt", "--", "-"], stream=source
            )
        else:
            _, status = self._run(
                ["--output", str(dest), "--decrypt", "--", str(source)]
            )
        if recipients:
            used = {
                row[2].upper()
                for row in status
                if len(row) >= 3 and row[0] == "DECRYPTION_KEY"
            }
            if len(used) != 1 or not used <= set(recipients):
                raise Held("Decryption did not use the required recovery primary key")
            return used.pop()


def _validate_manifest(manifest):
    if not isinstance(manifest, dict) or set(manifest) != {
        "version",
        "project",
        "event",
        "work",
        "kind",
        "metadata",
        "objects",
    }:
        raise ProtectionError("Invalid checkpoint manifest")
    if (
        manifest["version"] != 1
        or not isinstance(manifest["metadata"], dict)
        or not isinstance(manifest["objects"], list)
    ):
        raise ProtectionError("Unsupported checkpoint manifest")
    for key in ("project", "event", "work", "kind"):
        _id(manifest[key])
    names = set()
    for obj in manifest["objects"]:
        if not isinstance(obj, dict) or set(obj) != {"name", "sha256", "bytes"}:
            raise ProtectionError("Invalid object descriptor")
        name = _name(obj["name"])
        if name in names or any(
            p in names for p in PurePosixPath(name).parents if str(p) != "."
        ):
            raise ProtectionError("Duplicate logical object")
        names.add(name)
        if not isinstance(obj["sha256"], str) or not re.fullmatch(
            "[0-9a-f]{64}", obj["sha256"]
        ):
            raise ProtectionError("Invalid object digest")
        if type(obj["bytes"]) is not int or obj["bytes"] < 0:
            raise ProtectionError("Invalid object size")
    # A path cannot be both a file and an ancestor of another file.
    if any(
        str(parent) in names for name in names for parent in PurePosixPath(name).parents
    ):
        raise ProtectionError("Overlapping logical paths")
    if len(_json(manifest)) > 4 * 1024 * 1024:
        raise ProtectionError("Oversize checkpoint manifest")


def _inspect_bundle(path, output=None):
    if hasattr(path, "read"):
        path.seek(0)
        archive_file = tarfile.open(fileobj=path, mode="r:")
    else:
        archive_file = tarfile.open(path, "r:")
    with archive_file as archive:
        first = archive.next()
        if (
            first is None
            or not first.isfile()
            or first.name != "manifest.json"
            or first.size > 4 * 1024 * 1024
        ):
            raise ProtectionError("Bundle lacks its root manifest")
        with archive.extractfile(first) as stream:
            manifest = json.loads(stream.read())
        _validate_manifest(manifest)
        if output is not None:
            _write_new(output / "manifest.json", _json(manifest))
            files_root = _mkdir(output / "files")
        expected = {}
        for obj in manifest["objects"]:
            expected.setdefault(obj["sha256"], []).append(obj)
        seen = set()
        for member in iter(archive.next, None):
            digest = member.name.removeprefix("objects/")
            if (
                not member.isfile()
                or member.name != "objects/" + digest
                or digest not in expected
                or digest in seen
            ):
                raise ProtectionError("Unexpected or duplicate bundle entry")
            references = expected[digest]
            if any(obj["bytes"] != member.size for obj in references):
                raise ProtectionError("Object size differs from the manifest")
            with archive.extractfile(member) as stream:
                if output is None:
                    actual, _ = _copy(stream)
                else:
                    first_name = files_root / references[0]["name"]
                    first_name.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with first_name.open("xb") as out:
                        os.chmod(first_name, 0o600)
                        actual, _ = _copy(stream, out)
                        out.flush()
                        os.fsync(out.fileno())
                    for obj in references[1:]:
                        other = files_root / obj["name"]
                        other.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                        os.link(first_name, other)
            if actual != digest:
                raise ProtectionError("Archived bytes differ from the manifest")
            seen.add(digest)
        if seen != set(expected):
            raise ProtectionError("Bundle is missing required bytes")
    return manifest


def _receipt_fields(policy, manifest):
    return {
        "version": 1,
        "vault": policy.vault,
        "signer": policy.signer,
        "recipients": list(policy.recipients),
        "project": manifest["project"],
        "work": manifest["work"],
        "event": manifest["event"],
        "manifest_sha256": _hash(_json(manifest)),
    }


def _check_receipt(body, policy, manifest):
    expected = _receipt_fields(policy, manifest)
    if not isinstance(body, dict) or any(body.get(k) != v for k, v in expected.items()):
        raise Held(
            "Receipt does not bind this vault, event, manifest and recovery keys"
        )
    if not isinstance(body.get("cipher_sha256"), str) or not re.fullmatch(
        "[0-9a-f]{64}", body["cipher_sha256"]
    ):
        raise Held("Receipt lacks a ciphertext hash")
    return body


class Vault:
    """Run under the independent custodian's account with the appointed signer's key."""

    def __init__(self, root, policy, keys, *, restore_only=False):
        self.root = (
            Path(root) if restore_only else _mkdir(Path(root)).resolve(strict=True)
        )
        if not self.root.is_absolute() or ".." in self.root.parts:
            raise ProtectionError("Absolute vault directory without traversal required")
        self.policy = policy
        self.keys = keys

    def _folder(self, project, event):
        return self.root / _hash(_json([_id(project), _id(event)]))

    @contextmanager
    def _media(self, project, event):
        # Resolve every untrusted entry relative to pinned directory descriptors.
        with ExitStack() as stack:
            flags = os.O_RDONLY | os.O_NOFOLLOW
            try:
                root = os.open("/", flags | os.O_DIRECTORY)
                stack.callback(os.close, root)
                for component in (
                    *self.root.parts[1:],
                    self._folder(project, event).name,
                ):
                    root = os.open(component, flags | os.O_DIRECTORY, dir_fd=root)
                    stack.callback(os.close, root)
                directory = root

                def member(name):
                    fd = os.open(name, flags | os.O_NONBLOCK, dir_fd=directory)
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        os.close(fd)
                        raise UnusableVaultCopy(
                            "Vault member must be a single-link regular file"
                        )
                    return stack.enter_context(os.fdopen(fd, "rb"))

                signed = member("receipt.gpg").read(262145)
                if not 0 < len(signed) <= 262144:
                    raise UnusableVaultCopy("Missing or oversized vault receipt")
                cipher = member("archive.gpg")
            except OSError as exc:
                raise UnusableVaultCopy(
                    "Enrolled vault media missing or inaccessible"
                ) from exc
            yield signed, cipher

    def store(self, bundle, *, allowed_projects=None, catalog=None):
        # Freeze the input before validating and encrypting. A caller may replace its transport file.
        with tempfile.TemporaryFile(buffering=0) as frozen:
            # Anonymous only: a killed writer must never leave plaintext in vault storage.
            if hasattr(bundle, "read"):
                shutil.copyfileobj(bundle, frozen, length=1024 * 1024)
            else:
                with Path(bundle).open("rb") as incoming:
                    shutil.copyfileobj(incoming, frozen, length=1024 * 1024)
            frozen.seek(0)
            manifest = _inspect_bundle(frozen)
            if (
                allowed_projects is not None
                and manifest["project"] not in allowed_projects
            ):
                raise Held("Recovery sender cannot deposit outside its project grant")
            if catalog is not None and manifest["metadata"].get("board") != catalog.board:
                raise Held("Operator deposit belongs to another installation")
            final = self._folder(manifest["project"], manifest["event"])
            if not final.exists():
                stage = Path(tempfile.mkdtemp(dir=self.root))
                try:
                    cipher = stage / "archive.gpg"
                    self.keys.encrypt(frozen, cipher, self.policy.recipients)
                    with cipher.open("rb") as f:
                        os.fchmod(f.fileno(), 0o600)
                        os.fsync(f.fileno())
                    body = _receipt_fields(self.policy, manifest) | {
                        "cipher_sha256": _file_digest(cipher),
                        "at": _now(),
                    }
                    signed = self.keys.sign(body, self.policy.signer)
                    _check_receipt(
                        self.keys.verify(signed, self.policy.signer),
                        self.policy,
                        manifest,
                    )
                    _write_new(stage / "receipt.gpg", signed)
                    try:
                        stage.rename(final)
                    except OSError:
                        if not final.is_dir():
                            raise
                    _sync_dir(self.root)
                finally:
                    if stage.exists():
                        shutil.rmtree(stage)
            with self._media(manifest["project"], manifest["event"]) as (
                signed,
                cipher,
            ):
                saved = _check_receipt(
                    self.keys.verify(signed, self.policy.signer), self.policy, manifest
                )
                if _copy(cipher)[0] != saved["cipher_sha256"]:
                    raise Held("Vault ciphertext cannot be verified")
                if catalog is not None:
                    _sync_dir(self.root)
                    catalog.record(manifest, signed)
                return signed

    def restore(
        self,
        project,
        event,
        destination,
        *,
        manifest_sha=None,
        receipt_sha=None,
        recipients=(),
    ):
        destination = Path(destination)
        if destination.exists() or destination.is_symlink():
            raise ProtectionError("Restore requires a new directory")
        with tempfile.TemporaryFile(dir=destination.parent) as frozen:
            with self._media(project, event) as (signed, cipher):
                if receipt_sha is not None and _hash(signed) != receipt_sha:
                    raise UnusableVaultCopy(
                        "Vault receipt differs from the pinned original"
                    )
                try:
                    body = self.keys.verify(signed, self.policy.signer)
                except (ValueError, TypeError) as exc:
                    raise UnusableVaultCopy("Unverified vault receipt") from exc
                if (
                    not isinstance(body, dict)
                    or body.get("project") != project
                    or body.get("event") != event
                    or body.get("vault") != self.policy.vault
                    or body.get("signer") != self.policy.signer
                    or body.get("recipients") != list(self.policy.recipients)
                    or manifest_sha is not None
                    and body.get("manifest_sha256") != manifest_sha
                ):
                    raise UnusableVaultCopy("Vault, policy or pinned event differs")
                digest = sha256()
                while True:
                    try:
                        chunk = cipher.read(1024 * 1024)
                    except OSError as exc:
                        raise UnusableVaultCopy(
                            "Cannot read enrolled ciphertext"
                        ) from exc
                    if not chunk:
                        break
                    frozen.write(chunk)
                    digest.update(chunk)
                if digest.hexdigest() != body.get("cipher_sha256"):
                    raise UnusableVaultCopy(
                        "Restore ciphertext differs from its signed receipt"
                    )
            frozen.seek(0)
            with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
                temp = Path(temp)
                tar = temp / "restore.tar"
                if recipients:
                    allowed = {_fingerprint(f) for f in recipients} & set(
                        self.policy.recipients
                    )
                    if not allowed:
                        raise Held(
                            "Declared recovery identity is outside the original encryption policy"
                        )
                    used = self.keys.decrypt(frozen, tar, recipients=allowed)
                else:
                    self.keys.decrypt(frozen, tar)
                output = _mkdir(temp / "verified")
                manifest = _inspect_bundle(tar, output)
                _check_receipt(body, self.policy, manifest)
                if (project, event) != (manifest["project"], manifest["event"]):
                    raise Held("Restore receipt belongs to another event")
                _write_new(output / "receipt.gpg", signed)
                if recipients:
                    _write_new(
                        output / "decryption.json",
                        _json(
                            {
                                "primary_fingerprint": used,
                                "receipt_sha256": _hash(signed),
                            }
                        ),
                    )
                for directory, _, _ in os.walk(output, topdown=False):
                    _sync_dir(Path(directory))
                if destination.exists() or destination.is_symlink():
                    raise ProtectionError("Restore destination became occupied")
                output.rename(destination)
                _sync_dir(destination.parent)
                return body


_SCHEMA = """
CREATE TABLE IF NOT EXISTS recovery_events (
  project TEXT NOT NULL,event TEXT NOT NULL,work TEXT NOT NULL,manifest BLOB NOT NULL,
  digest TEXT NOT NULL,created_at TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'COMMITTED',
  signed_receipt BLOB,quarantined INTEGER NOT NULL DEFAULT 0,pruned INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(project,event)
);
CREATE TABLE IF NOT EXISTS recovery_objects (
  project TEXT NOT NULL,event TEXT NOT NULL,digest TEXT NOT NULL,
  PRIMARY KEY(project,event,digest),FOREIGN KEY(project,event) REFERENCES recovery_events(project,event)
);
CREATE INDEX IF NOT EXISTS recovery_object_references ON recovery_objects(digest);
CREATE TABLE IF NOT EXISTS recovery_conflicts (
  project TEXT NOT NULL,event TEXT NOT NULL,incoming_digest TEXT NOT NULL,at TEXT NOT NULL,
  reason TEXT,resolver TEXT,PRIMARY KEY(project,event,incoming_digest)
);
CREATE TABLE IF NOT EXISTS recovery_pins (
  project TEXT NOT NULL,work TEXT NOT NULL,holder TEXT NOT NULL,reason TEXT NOT NULL,
  released_by TEXT,released_at TEXT,PRIMARY KEY(project,work,holder)
);
"""


class Journal:
    def __init__(self, root, *, database=None):
        self.root = _mkdir(Path(root))
        self.objects = _mkdir(self.root / "objects")
        self.database = (
            Path(database) if database is not None else self.root / "journal.sqlite"
        )
        self.app_id = 0x474D4232 if database is not None else 0x47535032
        if self.database.is_symlink():
            raise ProtectionError("Use the enrolled database")
        if self.database.exists() and self.database.stat().st_size:
            with self.database.open("rb") as stream:
                header = stream.read(100)
            if (
                header[:16] != b"SQLite format 3\x00"
                or int.from_bytes(header[68:72], "big") != self.app_id
            ):
                raise ProtectionError("Refusing another application's database")
        elif database is not None:
            raise ProtectionError("Initialize and enroll the V2 work ledger first")
        fd = os.open(self.database, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with self._db(init=True) as db:
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    db.execute(statement)
            # Journals made before quarantines named a reason and a resolver gain both columns.
            conflict_columns = {r["name"] for r in db.execute("PRAGMA table_info(recovery_conflicts)")}
            if "reason" not in conflict_columns:
                db.execute("ALTER TABLE recovery_conflicts ADD COLUMN reason TEXT")
                db.execute("ALTER TABLE recovery_conflicts ADD COLUMN resolver TEXT")

    @contextmanager
    def _db(self, init=False):
        uri = self.database.resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA fullfsync=ON")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            actual = db.execute("PRAGMA application_id").fetchone()[0]
            if (
                init
                and actual == 0
                and self.app_id == 0x47535032
                and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            ):
                db.execute(f"PRAGMA application_id={self.app_id}")
            elif actual != self.app_id:
                raise Held("Wrong or unavailable protection journal database")
            yield db
            if db.total_changes and self.app_id == 0x474D4232:
                installation = db.execute(
                    "SELECT installation FROM authority"
                ).fetchone()[0]
                local = SimpleNamespace(path=self.database, installation=installation)
                try:
                    anchor = fence.check(db, local)
                    fence.advance(
                        db,
                        anchor,
                        _json(["journal", str(uuid4()), db.total_changes]).decode(),
                    )
                except (ValueError, OSError, sqlite3.Error) as exc:
                    raise Held(
                        "Board witness cannot protect this journal transition"
                    ) from exc

    @staticmethod
    def _event(db, project, event):
        row = db.execute(
            "SELECT * FROM recovery_events WHERE project=? AND event=?",
            (_id(project), _id(event)),
        ).fetchone()
        if row is None:
            raise Held("Event unavailable in this scope")
        return row

    @staticmethod
    def _brief(row):
        return {
            "project": row["project"],
            "event": row["event"],
            "work": row["work"],
            "state": row["state"],
            "manifest_sha256": row["digest"],
            "quarantined": bool(row["quarantined"]),
            "pruned": bool(row["pruned"]),
        }

    def status(self, project, event):
        with self._db() as db:
            return self._brief(self._event(db, project, event))

    def proof(self, project, event, *, policy=None, keys=None):
        """Only transfer to a separately authorized receiver; optional policy checks cached custody after rotation."""
        with self._db() as db:
            record = self._event(db, project, event)
            if record["state"] != "PROTECTED" or record["quarantined"]:
                raise Held("Event has no usable protection receipt")
            if (policy is None) != (keys is None):
                raise ProtectionError("Supply custody policy and verification keys together")
            try:
                manifest = json.loads(record["manifest"])
                signed = record["signed_receipt"]
                if not isinstance(signed, bytes) or not 0 < len(signed) <= 262144:
                    raise Held("Missing or invalid custody signature")
                if policy is not None:
                    if (not isinstance(manifest,dict) or manifest.get("project")!=project or manifest.get("event")!=event
                            or record["digest"]!=_hash(_json(manifest))):
                        raise Held("Cached manifest binding changed")
                    _check_receipt(keys.verify(signed,policy.signer),policy,manifest)
            except (ValueError,TypeError,KeyError,OSError) as exc:
                raise Held("Cached protection evidence needs reconciliation under the active policy") from exc
            return {"manifest":manifest,"receipt":base64.b64encode(signed).decode("ascii")}


    def commit(self, project, event, work, kind, metadata, files=None):
        """files maps logical artifact names to source paths or bytes. The local ack is COMMITTED."""
        manifest = {
            "version": 1,
            "project": _id(project),
            "event": _id(event),
            "work": _id(work),
            "kind": _id(kind),
            "metadata": metadata,
            "objects": [],
        }
        files = {} if files is None else files
        if not isinstance(files, dict) or not isinstance(metadata, dict):
            raise ProtectionError("Provide named objects and structured metadata")
        with tempfile.TemporaryDirectory(dir=self.root) as stage:
            staged = {}
            for name, source in sorted(files.items()):
                _name(name)
                path = Path(stage) / str(len(manifest["objects"]))
                with path.open("xb") as out:
                    if isinstance(source, bytes):
                        out.write(source)
                        digest, size = _hash(source), len(source)
                    else:
                        with Path(source).open("rb") as f:
                            before = os.fstat(f.fileno())
                            digest, size = _copy(f, out)
                            after = os.fstat(f.fileno())
                            if (
                                before.st_mtime_ns,
                                before.st_ctime_ns,
                                before.st_size,
                            ) != (after.st_mtime_ns, after.st_ctime_ns, size):
                                raise Held(
                                    "A source file changed during checkpoint capture"
                                )
                    out.flush()
                    os.fsync(out.fileno())
                manifest["objects"].append(
                    {"name": name, "sha256": digest, "bytes": size}
                )
                staged[digest] = path
            _validate_manifest(manifest)
            raw = _json(manifest)
            digest = _hash(raw)
            conflict = False
            with self._db() as db:
                prior = db.execute(
                    "SELECT * FROM recovery_events WHERE project=? AND event=?",
                    (project, event),
                ).fetchone()
                if prior:
                    if prior["digest"] != digest:
                        # Name the digests only, so the reason never copies the record's contents.
                        reason = "Event ID reused with a different manifest; the stored manifest is " + prior["digest"]
                        try:
                            resolver = self._resolver_owner(db, project, prior["work"])
                        except Held:
                            resolver = None  # A missing resolver must not undo the quarantine.
                        db.execute(
                            "INSERT OR IGNORE INTO recovery_conflicts(project,event,incoming_digest,at,reason,resolver) VALUES (?,?,?,?,?,?)",
                            (project, event, digest, _now(), reason, resolver),
                        )
                        db.execute(
                            "UPDATE recovery_events SET quarantined=1 WHERE project=? AND event=?",
                            (project, event),
                        )
                        conflict = True
                    else:
                        if prior["quarantined"]:
                            raise Held("Event identity is quarantined")
                        return self._brief(prior)
                else:
                    for obj, temporary in staged.items():
                        final = self.objects / obj
                        try:
                            os.link(temporary, final)
                        except FileExistsError:
                            if _file_digest(final) != obj:
                                raise Held(
                                    "Existing content-addressed object is corrupt"
                                )
                    _sync_dir(self.objects)
                    db.execute(
                        "INSERT INTO recovery_events(project,event,work,manifest,digest,created_at) VALUES (?,?,?,?,?,?)",
                        (project, event, work, raw, digest, _now()),
                    )
                    db.executemany(
                        "INSERT INTO recovery_objects VALUES (?,?,?)",
                        [(project, event, d) for d in staged],
                    )
                    # Every newly observed work item begins held until a named steward releases its pin.
                    db.execute(
                        "INSERT OR IGNORE INTO recovery_pins(project,work,holder,reason) VALUES (?,?,?,?)",
                        (project, work, "open-work", "Open, held or unreconciled work"),
                    )
                    result = self._brief(self._event(db, project, event))
            if conflict:
                raise Held(
                    "Event ID reused with a different manifest; that record is quarantined"
                )
        return result

    def export(self, project, event, destination):
        destination = Path(destination)
        with tempfile.TemporaryDirectory(dir=self.root) as frozen:
            # Pin immutable bytes with local hardlinks, then release the SQLite writer
            # before streaming a potentially large archive. Other commands can commit during export.
            with self._db() as db:
                row = self._event(db, project, event)
                if row["quarantined"] or row["pruned"]:
                    raise Held("Event is quarantined or its source spool is pruned")
                raw = bytes(row["manifest"])
                manifest = json.loads(raw)
                objects = {o["sha256"]: o for o in manifest["objects"]}
                for digest in objects:
                    os.link(self.objects / digest, Path(frozen) / digest)
                brief = self._brief(row)
            try:
                out = destination.open("xb")
            except FileExistsError as exc:
                raise ProtectionError("Export destination must be new") from exc
            try:
                with out, tarfile.open(fileobj=out, mode="w:") as archive:
                    os.chmod(destination, 0o600)
                    info = tarfile.TarInfo("manifest.json")
                    info.size = len(raw)
                    archive.addfile(info, io.BytesIO(raw))
                    for obj in objects.values():
                        info = tarfile.TarInfo("objects/" + obj["sha256"])
                        info.size = obj["bytes"]
                        with (Path(frozen) / obj["sha256"]).open("rb") as f:
                            archive.addfile(info, f)
                with destination.open("rb") as f:
                    os.fsync(f.fileno())
                _inspect_bundle(destination)
                _sync_dir(destination.parent)
            except BaseException:
                destination.unlink(missing_ok=True)
                raise
            return brief

    def accept(
        self, signed, policy, keys, *, expected_project=None, expected_event=None
    ):
        if not isinstance(signed, bytes) or len(signed) > 262144:
            raise ProtectionError("Invalid signed receipt")
        body = keys.verify(signed, policy.signer)
        if not isinstance(body, dict):
            raise ProtectionError("Invalid signed receipt body")
        if (
            expected_project is not None and body.get("project") != expected_project
        ) or (expected_event is not None and body.get("event") != expected_event):
            raise Held("Protection receipt is for a different requested event")
        with self._db() as db:
            row = self._event(db, body.get("project"), body.get("event"))
            if row["quarantined"]:
                raise Held("Event is quarantined")
            _check_receipt(body, policy, json.loads(row["manifest"]))
            if row["state"] == "PROTECTED":
                try:
                    original_signed = row["signed_receipt"]
                    if not isinstance(original_signed,bytes) or not 0<len(original_signed)<=262144:
                        raise Held("Missing original custody signature")
                    original = keys.verify(original_signed, policy.signer)
                    _check_receipt(original,policy,json.loads(row["manifest"]))
                except (ValueError,TypeError,KeyError,OSError) as exc:
                    raise Held("Reconcile the original receipt under its commissioned custody policy") from exc
                if original != body:
                    raise Held("A different protection receipt requires reconciliation")
            else:
                db.execute(
                    "UPDATE recovery_events SET state='PROTECTED',signed_receipt=? WHERE project=? AND event=?",
                    (signed, row["project"], row["event"]),
                )
            return self._brief(self._event(db, row["project"], row["event"]))

    def protect(self, project, event, send, policy, keys):
        state = self.status(project, event)
        if state["state"] == "PROTECTED" and not state["quarantined"]:
            self.proof(project, event, policy=policy, keys=keys)
            return state
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            bundle = Path(temp) / "transfer.tar"
            self.export(project, event, bundle)
            signed = send(bundle)
            accepted = self.accept(
                signed, policy, keys, expected_project=project, expected_event=event
            )
            if accepted["project"] != project or accepted["event"] != event:
                raise Held("Vault acknowledgement is for another event")
            return accepted

    def pin(self, project, work, holder, reason):
        with self._db() as db:
            db.execute(
                "INSERT INTO recovery_pins(project,work,holder,reason) VALUES (?,?,?,?) "
                "ON CONFLICT(project,work,holder) DO UPDATE SET reason=excluded.reason,released_at=NULL,released_by=NULL",
                tuple(_id(v) for v in (project, work, holder, reason)),
            )

    def release_pin(self, project, work, holder, steward):
        with self._db() as db:
            result = db.execute(
                "UPDATE recovery_pins SET released_at=?,released_by=? WHERE project=? AND work=? AND holder=? "
                "AND released_at IS NULL",
                (_now(), _id(steward), _id(project), _id(work), _id(holder)),
            )
            if not result.rowcount:
                raise Held("No matching active hold")

    def active_pins(self, project, work):
        with self._db() as db:
            return [
                r["holder"]
                for r in db.execute(
                    "SELECT holder FROM recovery_pins WHERE project=? AND work=? AND released_at IS NULL ORDER BY holder",
                    (_id(project), _id(work)),
                )
            ]

    def retention(self, project, event):
        """The reference check for one record, for steward review. No command removes a record."""
        with self._db() as db:
            return self._reference_check(db, self._event(db, project, event))

    @staticmethod
    def _reference_check(db, row):
        """What still needs a protected record (PRD 158): its 30-day floor, its protection and a hold on its work."""
        project, work = row["project"], row["work"]
        pins = [
            r["holder"]
            for r in db.execute(
                "SELECT holder FROM recovery_pins WHERE project=? AND work=? "
                "AND released_at IS NULL ORDER BY holder",
                (project, work),
            )
        ]
        old_enough = datetime.fromisoformat(row["created_at"]) <= datetime.now(
            timezone.utc
        ) - timedelta(days=30)
        return {
            "pins": pins,
            "floor_elapsed": old_enough,
            "eligible_for_steward_review": bool(
                old_enough
                and row["state"] == "PROTECTED"
                and not row["quarantined"]
                and not pins
            ),
        }

    def prune_source(self, project, event):
        """Prune only independently acknowledged source bytes; off-site archive and receipt remain pinned."""
        with self._db() as db:
            row = self._event(db, project, event)
            if row["state"] != "PROTECTED" or row["quarantined"]:
                raise Held("Verified independent protection is required before pruning")
            db.execute(
                "UPDATE recovery_events SET pruned=1 WHERE project=? AND event=?",
                (project, event),
            )
            # Remove references only after the marker is durable. An interruption can leave extra local bytes.
        with self._db() as db:
            digests = [
                r[0]
                for r in db.execute(
                    "SELECT digest FROM recovery_objects WHERE project=? AND event=?",
                    (project, event),
                )
            ]
            self._remove_unreferenced(db, digests)
            return self._brief(self._event(db, project, event))

    def _remove_unreferenced(self, db, digests):
        """Delete each object file that no record still keeping its source bytes refers to."""
        for digest in digests:
            needed = db.execute(
                "SELECT 1 FROM recovery_objects r JOIN recovery_events e USING(project,event) "
                "WHERE r.digest=? AND e.pruned=0",
                (digest,),
            ).fetchone()
            if not needed:
                (self.objects / digest).unlink(missing_ok=True)
        _sync_dir(self.objects)

    def _resolver_owner(self, db, project, work):
        """The person who resolves a quarantined record: the approver or the owner of its board work item."""
        if self.app_id != 0x474D4232 or not str(work).isdecimal():
            raise Held("Only a record of a board work item has a resolver")
        row = db.execute(
            "SELECT approved_by,owner FROM work WHERE project=? AND id=?",
            (project, int(work)),
        ).fetchone()
        if not row:
            raise Held("Effect has no matching project work")
        return _id(row["approved_by"] or row["owner"])


def main(argv=None):
    """Offline operator commands. Move exported bundles only over approved authenticated transport."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("commit", "export", "accept", "prune-source", "retention"):
        cmd = commands.add_parser(name)
        cmd.add_argument(
            "--root", required=True, type=Path, help="Private source-spool root"
        )
        cmd.add_argument(
            "--database", type=Path, help="Optional initialized V2 board work ledger"
        )
        if name != "accept":
            cmd.add_argument("--project", required=True)
            cmd.add_argument("--event", required=True)
        if name == "commit":
            cmd.add_argument("--work", required=True)
            cmd.add_argument("--kind", required=True)
            cmd.add_argument(
                "--metadata", required=True, type=Path, help="JSON object file"
            )
            cmd.add_argument(
                "--file", action="append", default=[], metavar="LABEL=PATH"
            )
        elif name == "export":
            cmd.add_argument(
                "--output",
                required=True,
                type=Path,
                help="New plaintext transfer bundle",
            )
        elif name == "accept":
            cmd.add_argument("--receipt", required=True, type=Path)
    for name in ("store", "restore"):
        cmd = commands.add_parser(name)
        cmd.add_argument(
            "--root", required=True, type=Path, help="Private custody vault root"
        )
        if name == "store":
            cmd.add_argument("--input", required=True, type=Path)
            cmd.add_argument(
                "--receipt", required=True, type=Path, help="New signed-receipt file"
            )
        else:
            cmd.add_argument("--event", required=True)
            cmd.add_argument("--project", required=True)
            cmd.add_argument("--as-recipient", action="append", default=[])
            cmd.add_argument(
                "--output", required=True, type=Path, help="New private directory"
            )
    for name in ("store", "restore", "accept"):
        cmd = commands.choices[name]
        cmd.add_argument("--vault", required=True, help="Enrolled vault identity")
        cmd.add_argument(
            "--signer", required=True, help="Pinned receipt signing primary fingerprint"
        )
        cmd.add_argument(
            "--recipient",
            action="append",
            required=True,
            help="Approved full recovery fingerprint (repeat)",
        )
        cmd.add_argument(
            "--gpg-home",
            required=True,
            type=Path,
            help="Explicit custodian or verification keyring",
        )
    args = parser.parse_args(argv)
    try:
        if args.command in ("store", "restore", "accept"):
            policy = Policy(args.vault, args.signer, tuple(args.recipient))
            keys = GPG(args.gpg_home)
        if args.command in ("store", "restore"):
            vault = Vault(
                args.root, policy, keys, restore_only=args.command == "restore"
            )
            if args.command == "store":
                signed = vault.store(args.input)
                _write_new(args.receipt, signed)
                result = keys.verify(signed, policy.signer)
            else:
                result = vault.restore(
                    args.project, args.event, args.output, recipients=args.as_recipient
                )
        else:
            journal = Journal(args.root, database=args.database)
            if args.command == "commit":
                files = {}
                for argument in args.file:
                    name, sep, path = argument.partition("=")
                    if not sep or name in files:
                        raise ProtectionError("Provide unique LABEL=PATH objects")
                    files[name] = Path(path)
                result = journal.commit(
                    args.project,
                    args.event,
                    args.work,
                    args.kind,
                    json.loads(args.metadata.read_text()),
                    files,
                )
            elif args.command == "export":
                result = journal.export(args.project, args.event, args.output)
            elif args.command == "accept":
                result = journal.accept(args.receipt.read_bytes(), policy, keys)
            elif args.command == "prune-source":
                result = journal.prune_source(args.project, args.event)
            else:
                result = journal.retention(args.project, args.event)
        print(_json(result).decode())
    except (
        ProtectionError,
        OSError,
        sqlite3.Error,
        tarfile.TarError,
        ValueError,
    ) as exc:
        print(f"Protection held: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
