"""The owner's enrollment of a live board, in a root-managed file outside the database that a restore replaces.

The witness check of a live ledger (fence.trust_live) reads it: the board, its epoch, its keys and the owner's
signed activation of this installation.
"""

import base64
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import os
import platform
from pathlib import Path
import re
import subprocess
import tempfile
import time

from gemba.work import fence
from gemba.work.fence import canonical
from gemba.work.ledger import LedgerInvalid, identity
from gemba.work.protection import Held

# An enrollment file names one accountable public key for each of these release checks.
GATES = tuple("G" + str(i) for i in range(1, 6))


def number(value, minimum=0):
    if type(value) is not int or not minimum <= value <= 2**63 - 1:  # SQLite stores at most a signed 64-bit integer
        raise LedgerInvalid("Expected an integer in range")
    return value



def _verified(payload, signature, key_path):
    try:
        signature_bytes = base64.b64decode(signature, validate=True)
    except (ValueError, TypeError) as exc:
        raise Held("Invalid approval signature") from exc
    if len(signature_bytes) not in (256, 384, 512):
        raise Held("Unsupported approval signature")
    key = Path(key_path).read_bytes()
    if len(key) > 8192:
        raise Held("Invalid approval verification key")
    _verified_bytes(canonical(payload), signature_bytes, key)


@lru_cache(maxsize=1024)
def _verified_bytes(payload, signature, key):
    # This caches only a signature on immutable bytes, never role, freshness or the gate verdict.
    with tempfile.TemporaryDirectory() as folder:
        pub = Path(folder) / "pub.pem"
        sig = Path(folder) / "signature"
        pub.write_bytes(key)
        sig.write_bytes(signature)
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", str(pub), "-signature", str(sig)],
            input=payload,
            capture_output=True,
            timeout=10,
        )
    if result.returncode:
        raise Held("Approval signature did not match the pinned key")


@dataclass(frozen=True)
class Enrollment:
    board: str
    epoch: int
    private_key: Path
    owner_public: Path
    gate_public: dict
    build: str = ""
    activation: Path | None = None

    def __post_init__(self):
        identity(self.board)
        number(self.epoch, 1)
        if set(self.gate_public) != set(GATES):
            raise LedgerInvalid("Enroll an accountable public key for every gate")
        for path in [self.private_key, self.owner_public, *self.gate_public.values()]:
            if not Path(path).is_file():
                raise Held("Enrolled key unavailable")
        if Path(self.private_key).stat().st_mode & 0o077:
            raise Held("Board signing key must be private")


def machine_fingerprint():
    if Path("/etc/machine-id").is_file():
        identity = Path("/etc/machine-id").read_text().strip()
    elif platform.system() == "Darwin":
        output = subprocess.run(
            ["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        match = re.search(r'"IOPlatformUUID" = "([A-Fa-f0-9-]+)"', output.stdout)
        identity = match[1] if match else ""
    else:
        identity = ""
    if not identity:
        raise Held("Installation cannot identify its enrolled host")
    return hashlib.sha256(identity.encode()).hexdigest()


def activation_binding(ledger, enrollment, witness=None):
    file = ledger.path.resolve(strict=True)
    stamp = file.stat()
    result = subprocess.run(
        [
            "openssl",
            "pkey",
            "-in",
            str(enrollment.private_key),
            "-pubout",
            "-outform",
            "DER",
        ],
        capture_output=True,
        timeout=10,
    )
    if result.returncode:
        raise Held("Cannot verify enrolled board signing key")
    if witness is None:
        witness = fence.read_binding(
            ledger.path.with_name(ledger.path.name + ".witness.json")
        )
    return {
        "kind": "authority-activation",
        "witness": witness.identity["witness"],
        "witness_locator": witness.locator(),
        "board": enrollment.board,
        "epoch": enrollment.epoch,
        "host": machine_fingerprint(),
        "ledger": str(file),
        "device": stamp.st_dev,
        "inode": stamp.st_ino,
        "key_digest": hashlib.sha256(result.stdout).hexdigest(),
        "build": enrollment.build,
    }


def external_enrollment():
    path = Path(
        os.environ.get("GEMBA_AUTHORITY_ENROLLMENT", "/etc/gemba-v2/authority.json")
    )
    if (
        not path.is_absolute()
        or path.is_symlink()
        or path.stat().st_uid != 0
        or path.stat().st_mode & 0o022
    ):
        raise Held("Independent root-owned authority enrollment unavailable")
    enrollment = load_enrollment(path)
    for trust_anchor in [enrollment.owner_public, *enrollment.gate_public.values()]:
        if (
            trust_anchor.is_symlink()
            or trust_anchor.stat().st_uid != 0
            or trust_anchor.stat().st_mode & 0o022
        ):
            raise Held("Authority approval public keys require external administration")
    return enrollment


def verify_activation(ledger, enrollment, witness, now=None):
    if enrollment.activation is None or not witness.remote:
        raise Held("Production requires external owner activation and a remote witness")
    path = Path(enrollment.activation)
    if not path.is_absolute() or path.is_symlink() or path.stat().st_mode & 0o022:
        raise Held("Current external activation unavailable")
    expected = activation_binding(ledger, enrollment, witness)
    try:
        envelope = json.loads(path.read_bytes())
        approval = envelope["payload"]
        if set(envelope) != {"payload", "signature"} or set(approval) != set(
            expected
        ) | {"issued", "expires"}:
            raise Held("Malformed authority activation")
        _verified(approval, envelope["signature"], enrollment.owner_public)
        at = int(time.time()) if now is None else now
        if any(approval[k] != v for k, v in expected.items()) or not (
            number(approval["issued"]) <= at < number(approval["expires"])
        ):
            raise Held(
                "Host, database, epoch, witness, signing key or build differs from the active holder"
            )
        witness.pin(approval["witness_locator"])
        return approval
    except (KeyError, TypeError, OSError, ValueError) as exc:
        raise Held("Board activation must be renewed by its external owner") from exc


def _private_json(path):
    path = Path(path)
    stamp = path.stat()
    permitted = (stamp.st_uid == 0 and not stamp.st_mode & 0o027) or (
        stamp.st_uid == os.getuid() and not stamp.st_mode & 0o077
    )
    if path.is_symlink() or not permitted:
        raise Held(
            "Operator enrollment file must be private and under enrolled ownership"
        )
    return json.loads(path.read_bytes())


def load_enrollment(path):
    record = _private_json(path)
    expected = {"board", "epoch", "build", "private_key", "owner_public", "gate_public"}
    if not isinstance(record, dict) or not expected <= set(record) <= expected | {"activation"}:
        raise Held("Require explicit board, epoch, build and pinned signing identities")
    keys = [
        record["private_key"],
        record["owner_public"],
        *record["gate_public"].values(),
    ]
    if any(not Path(k).is_absolute() or Path(k).is_symlink() for k in keys):
        raise Held("Use enrolled absolute key paths")

    # Owner and gate decisions need their own signatures; the board's key must not make one.
    def public_identity(*args):
        run = subprocess.run(
            ["openssl", "pkey", *args, "-outform", "DER"], capture_output=True, timeout=5
        )
        if run.returncode or not run.stdout:
            raise Held("Invalid enrolled signing identity")
        return run.stdout

    board_identity = public_identity("-in", record["private_key"], "-pubout")
    if board_identity in {public_identity("-pubin", "-in", k) for k in keys[1:]}:
        raise Held("The board key cannot also sign owner or gate decisions")
    return Enrollment(
        record["board"],
        record["epoch"],
        Path(record["private_key"]),
        Path(record["owner_public"]),
        {g: Path(k) for g, k in record["gate_public"].items()},
        record["build"],
        Path(record["activation"]) if record.get("activation") else None,
    )
