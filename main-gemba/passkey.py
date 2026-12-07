"""The checks of a passkey (WebAuthn) for the board sign-in.

A passkey is a key pair. A device or a security key holds the private key, and the board holds the public key.
At sign-in the board sends a random challenge. The passkey signs the challenge together with the address of the site.
The openssl program checks the signature, so the board needs no extra library."""
import base64
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

USER_PRESENT, USER_VERIFIED = 0x01, 0x04
# The start of a public key in DER form names its kind. These are the two kinds that passkey.js asks for.
EC_P256_START = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")
RSA_KIND = bytes.fromhex("300d06092a864886f70d0101010500")  # after the four bytes that give the length
EC_P256_BYTES, RSA_2048_BYTES = 91, 294


def decoded(text):
    """The bytes of base64url text without padding. A browser sends each passkey value in this form."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def signed_challenge(client_data, purpose, origin):
    """Return the challenge in the browser's record of a passkey request.

    Raise ValueError when the record is for another purpose or another site. The browser writes the address
    of the page into the record, so an answer that a fake copy of the board collects has no use here."""
    try:
        record = json.loads(client_data)
    except RecursionError:  # a record nested very deep is not a ValueError, and the callers refuse on ValueError
        record = None
    if not isinstance(record, dict) or record.get("type") != purpose or record.get("origin") != origin or record.get("crossOrigin"):
        raise ValueError("The passkey answer is not for this board")
    return str(record.get("challenge", ""))


def checked_sign_in(public_key, origin, client_data, authenticator_data, signature):
    """Check the answer of a passkey at sign-in. Return its challenge and its use count, or raise ValueError.

    The caller must then make sure that the board issued the challenge and that nobody used it before."""
    challenge = signed_challenge(client_data, "webauthn.get", origin)
    # The authenticator data starts with: 32 bytes hash of the site name, 1 byte of flags, 4 bytes use count.
    site, flags, count = authenticator_data[:32], authenticator_data[32:33], authenticator_data[33:37]
    if len(count) != 4 or site != hashlib.sha256(urlsplit(origin).hostname.encode()).digest():
        raise ValueError("The passkey answer is not for this board")
    # A passkey is the only proof at sign-in, so it must check its user: a fingerprint, a face or a PIN.
    if flags[0] & (USER_PRESENT | USER_VERIFIED) != USER_PRESENT | USER_VERIFIED:
        raise ValueError("The passkey did not check its user")
    if not signature_matches(public_key, signature, authenticator_data + hashlib.sha256(client_data).digest()):
        raise ValueError("The signature of the passkey does not match")
    return challenge, int.from_bytes(count, "big")


def signature_matches(public_key, signature, message):
    """True when the private half of this public key (DER bytes) signed the message."""
    with tempfile.TemporaryDirectory() as folder:
        key_file, signature_file = Path(folder) / "key.der", Path(folder) / "signature"
        key_file.write_bytes(public_key)
        signature_file.write_bytes(signature)
        return openssl_accepts(
            ["dgst", "-sha256", "-keyform", "DER", "-verify", str(key_file), "-signature", str(signature_file)], message)


def usable_key(public_key):
    """True for a public key that the board can check at sign-in: EC P-256, or RSA of 2048 bits or more."""
    is_ec = public_key.startswith(EC_P256_START) and len(public_key) == EC_P256_BYTES
    is_rsa = public_key[4:19] == RSA_KIND and len(public_key) >= RSA_2048_BYTES
    return (is_ec or is_rsa) and openssl_accepts(["pkey", "-pubin", "-inform", "DER", "-noout"], public_key)


def openssl_accepts(arguments, data):
    """True when the openssl program reads this input and ends with success."""
    try:
        return subprocess.run(["openssl", *arguments], input=data, capture_output=True, timeout=10).returncode == 0
    except subprocess.TimeoutExpired:
        return False
