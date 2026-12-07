"""A stand-in for the GnuPG calls of the vault, for tests of more than one shelf. tests/conftest.py puts this
folder on the import path."""
import hmac
import json
import shutil

from gemba.work.protection import Held


class FixtureKeys:
    """Only synthetic race tests use this in-process fake. test_protection.py covers the real GnuPG calls."""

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
