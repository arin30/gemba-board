import base64
import hmac
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

from ledger import Ledger
from protection import GPG, Held, Journal, Policy, ProtectionError, Vault


class FixtureKeys:
    """Only synthetic race tests use this in-process fake. Real CLI crypto is covered below."""

    def encrypt(self, source, dest, recipients):
        source.seek(0)
        with dest.open("xb") as out:
            shutil.copyfileobj(source, out)

    def decrypt(self, source, dest):
        with dest.open("xb") as out:
            shutil.copyfileobj(source, out)

    def sign(self, body, signer):
        text = json.dumps(body, sort_keys=True).encode()
        return hmac.digest(signer.encode(), text, "sha256") + text

    def verify(self, signed, signer):
        if not hmac.compare_digest(
            signed[:32], hmac.digest(signer.encode(), signed[32:], "sha256")
        ):
            raise Held("Invalid fixture signature")
        return json.loads(signed[32:])


class ProtectionCases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.keys = FixtureKeys()
        self.policy = Policy("synthetic-vault", "A" * 40, ("B" * 40, "C" * 40))
        self.journal = Journal(self.root / "board")
        self.vault = Vault(self.root / "vault", self.policy, self.keys)

    def protect(self, project, event):
        return self.journal.protect(
            project, event, self.vault.store, self.policy, self.keys
        )

    def test_cached_protection_requires_current_policy_and_authentic_receipt(self):
        self.journal.commit("A","saved","w","checkpoint",{},{"data":b"keep"})
        first=self.protect("A","saved")
        def never_send(_):self.fail("A retry must preserve the existing vault record")
        for new in (Policy("B",self.policy.signer,self.policy.recipients),
                    Policy(self.policy.vault,"D"*40,self.policy.recipients),
                    Policy(self.policy.vault,self.policy.signer,("E"*40,"F"*40))):
            with self.assertRaises(Held):
                self.journal.protect("A","saved",never_send,new,self.keys)
        self.assertEqual(self.journal.protect("A","saved",never_send,self.policy,self.keys),first)
        with self.journal._db() as db:
            db.execute("UPDATE recovery_events SET signed_receipt = ? WHERE project=? AND event=?", (b"tampered","A","saved"))
        with self.assertRaises(Held):
            self.journal.protect("A","saved",never_send,self.policy,self.keys)

    def test_explicit_receipt_import_preserves_first_signature_and_refuses_rotation(self):
        self.journal.commit("A","saved","w","checkpoint",{},{"data":b"keep"})
        status=self.protect("A","saved")
        prior=self.journal.proof("A","saved")
        original=base64.b64decode(prior["receipt"])
        class AlternatePacket(FixtureKeys):
            def verify(self,signed,signer):
                return super().verify(signed.removeprefix(b"alternate:"),signer)
        alt=AlternatePacket()
        self.assertEqual(self.journal.accept(b"alternate:"+original,self.policy,alt),status)
        self.assertEqual(self.journal.proof("A","saved"),prior)
        body=alt.verify(original,self.policy.signer)
        for policy in (Policy("second",self.policy.signer,self.policy.recipients),
                       Policy(self.policy.vault,"E"*40,self.policy.recipients),
                       Policy(self.policy.vault,self.policy.signer,("E"*40,"F"*40))):
            signed=alt.sign(body|{"vault":policy.vault,"signer":policy.signer,"recipients":list(policy.recipients)},policy.signer)
            with self.assertRaises(Held):self.journal.accept(signed,policy,alt)
            self.assertEqual(self.journal.proof("A","saved"),prior)
        # A receipt must carry the ciphertext's SHA-256, or the vault has not said which bytes it holds.
        without_hash={k:v for k,v in body.items() if k!="cipher_sha256"}
        for receipt in (without_hash,without_hash|{"cipher_sha256":"not a hash"}):
            with self.assertRaisesRegex(Held,"Receipt lacks a ciphertext hash"):
                self.journal.accept(alt.sign(receipt,self.policy.signer),self.policy,alt)
        self.assertEqual(self.journal.proof("A","saved"),prior)

    def test_two_acks_real_bytes_replay_and_quarantine(self):
        record = self.journal.commit(
            "A", "e", "w", "checkpoint", {"revision": "fixture"}, {"dirty/a": b"hello"}
        )
        self.assertEqual(record["state"], "COMMITTED")
        with self.assertRaises(Held):
            self.journal.prune_source("A", "e")
        self.assertEqual(self.protect("A", "e")["state"], "PROTECTED")
        self.assertEqual(
            self.journal.commit(
                "A",
                "e",
                "w",
                "checkpoint",
                {"revision": "fixture"},
                {"dirty/a": b"hello"},
            )["state"],
            "PROTECTED",
        )
        with self.assertRaises(Held):
            self.journal.commit(
                "A",
                "e",
                "w",
                "checkpoint",
                {"revision": "changed"},
                {"dirty/a": b"changed"},
            )
        self.assertTrue(self.journal.status("A", "e")["quarantined"])
        self.journal.commit(
            "B", "e", "w", "checkpoint", {}, {"dirty/a": b"different project"}
        )
        self.assertEqual(self.protect("B", "e")["state"], "PROTECTED")

    def test_a_quarantine_records_a_redacted_reason_and_its_resolver(self):
        # Start from a journal made before quarantines named a reason and a resolver.
        with self.journal._db() as db:
            db.execute("DROP TABLE recovery_conflicts")
            db.execute(
                "CREATE TABLE recovery_conflicts (project TEXT NOT NULL,event TEXT NOT NULL,"
                "incoming_digest TEXT NOT NULL,at TEXT NOT NULL,PRIMARY KEY(project,event,incoming_digest))"
            )
        journal = Journal(self.root / "board")
        saved = journal.commit(
            "A", "e", "w", "checkpoint", {"note": "private words"}, {"dirty/a": b"hello"}
        )

        with self.assertRaises(Held):
            journal.commit(
                "A", "e", "w", "checkpoint", {"note": "other words"}, {"dirty/a": b"changed"}
            )

        self.assertTrue(journal.status("A", "e")["quarantined"])
        with journal._db() as db:
            conflict = db.execute(
                "SELECT reason, resolver FROM recovery_conflicts WHERE project='A' AND event='e'"
            ).fetchone()
        # This journal is not in a board ledger, so the record has no work item that names a resolver.
        self.assertIsNone(conflict["resolver"])
        self.assertIn(saved["manifest_sha256"], conflict["reason"])
        self.assertNotIn("words", conflict["reason"])

    def test_a_young_record_keeps_history_from_steward_review(self):
        self.journal.commit("A", "other", "closed", "checkpoint", {}, {"b": b"shared"})
        self.protect("A", "other")
        self.journal.release_pin("A", "closed", "open-work", "Recovery steward")
        young = self.journal.retention("A", "other")
        self.assertEqual((young["floor_elapsed"], young["eligible_for_steward_review"]), (False, False))

        with sqlite3.connect(self.journal.database) as db:
            db.execute("UPDATE recovery_events SET created_at='2000-01-01T00:00:00+00:00'")
        self.assertTrue(self.journal.retention("A", "other")["eligible_for_steward_review"])

    def test_restore_held_after_retention_floor_even_after_source_loss(self):
        self.journal.commit(
            "A", "old", "held", "checkpoint", {}, {"dirty/a": b"shared"}
        )
        self.journal.commit("A", "other", "closed", "checkpoint", {}, {"b": b"shared"})
        self.protect("A", "old")
        self.protect("A", "other")
        with sqlite3.connect(self.journal.database) as db:
            db.execute(
                "UPDATE recovery_events SET created_at='2000-01-01T00:00:00+00:00'"
            )
        self.journal.release_pin("A", "closed", "open-work", "Recovery steward")
        self.assertTrue(self.journal.retention("A", "old")["floor_elapsed"])
        self.assertFalse(
            self.journal.retention("A", "old")["eligible_for_steward_review"]
        )
        self.assertTrue(
            self.journal.retention("A", "other")["eligible_for_steward_review"]
        )
        self.journal.prune_source("A", "old")
        self.assertEqual(len(list(self.journal.objects.iterdir())), 1)
        self.journal.prune_source("A", "other")
        self.assertEqual(list(self.journal.objects.iterdir()), [])
        shutil.rmtree(self.journal.root)
        restored = self.root / "replacement"
        self.vault.restore("A", "old", restored)
        self.assertEqual((restored / "files/dirty/a").read_bytes(), b"shared")
        self.assertEqual(
            self.keys.verify(
                (restored / "receipt.gpg").read_bytes(), self.policy.signer
            )["recipients"],
            list(self.policy.recipients),
        )

    def test_wrong_scope_keys_corrupt_bytes_and_vault_policy_are_held(self):
        self.journal.commit("A", "e", "w", "checkpoint", {}, {"a": b"abc"})
        with self.assertRaises(ProtectionError):
            self.journal.commit(
                "A", "escape", "w", "checkpoint", {}, {"../scenario": b"x"}
            )
        bundle = self.root / "bundle"
        self.journal.export("A", "e", bundle)
        signed = self.vault.store(bundle)
        for policy in (
            Policy("wrong", self.policy.signer, self.policy.recipients),
            Policy(self.policy.vault, "D" * 40, self.policy.recipients),
            Policy(self.policy.vault, self.policy.signer, ("B" * 40, "D" * 40)),
        ):
            with self.assertRaises(Held):
                self.journal.accept(signed, policy, self.keys)
        with self.assertRaises(Held):
            self.journal.accept(signed[:-1] + b"x", self.policy, self.keys)
        self.assertEqual(self.journal.status("A", "e")["state"], "COMMITTED")
        (self.vault._folder("A", "e") / "archive.gpg").write_bytes(b"corrupt")
        with self.assertRaises(Held):
            self.vault.restore("A", "e", self.root / "restore")
        self.assertFalse((self.root / "restore").exists())

    def test_board_db_integration_and_wrong_schema_rejection(self):
        database = self.root / "ledger"
        Ledger(database)
        journal = Journal(self.root / "source", database=database)
        receipt = journal.commit("A", "e", "w", "checkpoint", {}, {"a": b"abc"})
        self.assertEqual(receipt["state"], "COMMITTED")
        with sqlite3.connect(database) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM recovery_events").fetchone()[0], 1
            )
        wrong = self.root / "legacy"
        with sqlite3.connect(wrong) as db:
            db.execute("CREATE TABLE existing(a)")
        original = wrong.read_bytes()
        with self.assertRaises(ProtectionError):
            Journal(self.root / "unused", database=wrong)
        self.assertEqual(wrong.read_bytes(), original)


@unittest.skipUnless(
    shutil.which("gpg") and shutil.which("gpgconf"), "OpenPGP tool not installed"
)
class GpgCustodyTest(unittest.TestCase):
    def test_independent_recipient_restores_without_custodian_signing_key(self):
        with tempfile.TemporaryDirectory(
            prefix="gvc-", dir="/private/tmp" if Path("/private/tmp").exists() else None
        ) as root:
            root = Path(root)
            signer_home = root / "sign"
            recover_home = root / "recover"
            second_home = root / "other"
            verify_home = root / "verify"
            for home in (signer_home, recover_home, second_home, verify_home):
                home.mkdir(mode=0o700)
                self.addCleanup(
                    subprocess.run,
                    ["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )

            def gpg(home, args, data=None):
                return subprocess.run(
                    [
                        "gpg",
                        "--no-options",
                        "--homedir",
                        str(home),
                        "--batch",
                        "--yes",
                        "--pinentry-mode",
                        "loopback",
                        "--passphrase",
                        "",
                        *args,
                    ],
                    input=data,
                    capture_output=True,
                    check=True,
                ).stdout

            def gen(home, name):
                gpg(home, ["--quick-generate-key", name, "ed25519", "sign", "1d"])
                fingerprints = (
                    gpg(home, ["--with-colons", "--fingerprint", "--list-keys"])
                    .decode()
                    .splitlines()
                )
                fingerprint = next(
                    row.split(":")[9] for row in fingerprints if row.startswith("fpr:")
                )
                return fingerprint

            signer = gen(signer_home, "Offline test receipt signer")
            recipients = [
                gen(home, name)
                for home, name in (
                    (recover_home, "Test custodian one"),
                    (second_home, "Test custodian two"),
                )
            ]
            for home, fpr in zip((recover_home, second_home), recipients):
                gpg(home, ["--quick-add-key", fpr, "cv25519", "encr", "1d"])
                gpg(signer_home, ["--import"], gpg(home, ["--export", fpr]))
                gpg(home, ["--import"], gpg(signer_home, ["--export", signer]))
            gpg(verify_home, ["--import"], gpg(signer_home, ["--export", signer]))
            policy = Policy("externally-enrolled-fixture", signer, tuple(recipients))
            journal = Journal(root / "source")
            vault = Vault(root / "vault", policy, GPG(signer_home))
            submit = journal.commit(
                "A",
                "e",
                "w",
                "checkpoint",
                {"case": "fixture"},
                {"dirty/file": b"private example"},
            )
            self.assertEqual(
                journal.protect("A", "e", vault.store, policy, GPG(verify_home))[
                    "state"
                ],
                "PROTECTED",
            )
            journal.prune_source("A", "e")
            shutil.rmtree(journal.root)
            for idx, home in enumerate((recover_home, second_home)):
                target = root / ("restored" + str(idx))
                restored = Vault(root / "vault", policy, GPG(home)).restore(
                    "A", "e", target
                )
                self.assertEqual(restored["manifest_sha256"], submit["manifest_sha256"])
                self.assertEqual(
                    (target / "files/dirty/file").read_bytes(), b"private example"
                )
            ciphertext = (vault._folder("A", "e") / "archive.gpg").read_bytes()
            self.assertNotIn(b"private example", ciphertext)


if __name__ == "__main__":
    unittest.main()
