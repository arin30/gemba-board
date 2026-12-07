"""Passkey sign-in: a person adds a passkey in Personal settings and then signs in without a password."""
import base64
import hashlib
import json
import subprocess
import time

import pytest
from starlette.testclient import TestClient

from gemba.accounts import passkey
from gemba.accounts.access import Access, password_hash
from gemba.pages.web import COOKIE, DEVICE_COOKIE, create_app

ORIGIN = "https://board.example.test"
SITE = hashlib.sha256(b"board.example.test").digest()
PRESENT_AND_VERIFIED = 0x05


def text(data):
    """Bytes as a browser sends them: base64url without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def new_private_key(folder, kind=("EC", "ec_paramgen_curve:P-256")):
    """The private half of a passkey, as a security key holds it."""
    path = folder / f"passkey-{'-'.join(kind).replace(':', '-')}.pem"
    options = [part for option in kind[1:] for part in ("-pkeyopt", option)]
    subprocess.run(["openssl", "genpkey", "-algorithm", kind[0], *options, "-out", str(path)], check=True, capture_output=True)
    return path


def public_key(private_key):
    return subprocess.run(["openssl", "pkey", "-in", str(private_key), "-pubout", "-outform", "DER"],
                          check=True, capture_output=True).stdout


def answer(private_key, challenge, purpose="webauthn.get", origin=ORIGIN, site=SITE, flags=PRESENT_AND_VERIFIED, count=0):
    """What a security key and the browser make at sign-in: the browser's record, the key's data and the signature."""
    client_data = json.dumps({"type": purpose, "challenge": challenge, "origin": origin}).encode()
    authenticator_data = site + bytes([flags]) + count.to_bytes(4, "big")
    signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(private_key)],
                               input=authenticator_data + hashlib.sha256(client_data).digest(),
                               check=True, capture_output=True).stdout
    return client_data, authenticator_data, signature


def test_a_passkey_added_in_personal_settings_signs_in_without_a_password(tmp_path):
    app = create_app(root=tmp_path / "state", project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    private_key = new_private_key(tmp_path)
    headers = {"origin": ORIGIN, "content-type": "application/x-www-form-urlencoded"}  # as the browser sends each form

    # The owner signs in with the password and adds the passkey.
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": "long test password"}, headers=headers)
    challenge = owner.post("/login/challenge", headers=headers).json()["challenge"]
    made = json.dumps({"type": "webauthn.create", "challenge": challenge, "origin": ORIGIN}).encode()
    added = owner.post("/personal-settings/passkey", headers=headers, data={
        "csrf": app.state.access.session(owner.cookies[COOKIE])["csrf"], "label": "Desktop", "password": "long test password",
        "id": "credential-id-0001", "client_data": text(made), "public_key": text(public_key(private_key))})
    assert added.url.path == "/personal-settings"
    assert [key["label"] for key in owner.get("/api/personal-settings").json()["passkeys"]] == ["Desktop"]

    # A browser with no session gets the sign-in page with the button and its script.
    visitor = TestClient(app, base_url=ORIGIN)
    assert 'data-passkey="sign-in"' in visitor.get("/login").text
    assert "navigator.credentials.get" in visitor.get("/login/passkey.js").text

    # It asks for a challenge, the passkey signs it, and the board opens a session for the owner.
    challenge = visitor.post("/login/challenge", headers=headers).json()["challenge"]
    client_data, authenticator_data, signature = answer(private_key, challenge)
    sign_in = {"id": "credential-id-0001", "client_data": text(client_data),
               "authenticator_data": text(authenticator_data), "signature": text(signature)}
    assert visitor.post("/login/passkey", data=sign_in, headers=headers).url.path == "/"
    assert app.state.access.session(visitor.cookies[COOKIE])["name"] == "owner"
    # Only a correct password makes a remembered browser, which has its own count of wrong passwords.
    assert DEVICE_COOKIE in owner.cookies and DEVICE_COOKIE not in visitor.cookies

    # The same answer does not open a second session.
    thief = TestClient(app, base_url=ORIGIN)
    assert thief.post("/login/passkey", data=sign_in, headers=headers).status_code == 401
    assert COOKIE not in thief.cookies


@pytest.mark.parametrize("change", [
    dict(origin="https://board.example.test.attacker.test"),          # a fake copy of the board collected the answer
    dict(site=hashlib.sha256(b"attacker.test").digest()),             # the passkey belongs to another site
    dict(purpose="webauthn.create"),                                  # the answer was made to add a passkey
    dict(flags=0x01),                                                 # the passkey did not ask for a fingerprint or a PIN
])
def test_an_answer_that_is_not_a_sign_in_to_this_board_is_refused(tmp_path, change):
    private_key = new_private_key(tmp_path)
    good = answer(private_key, "challenge-1")
    assert passkey.checked_sign_in(public_key(private_key), ORIGIN, *good) == ("challenge-1", 0)

    with pytest.raises(ValueError):
        passkey.checked_sign_in(public_key(private_key), ORIGIN, *answer(private_key, "challenge-1", **change))


def test_a_record_that_is_not_json_or_is_nested_very_deep_is_refused(tmp_path):
    for record in (b"not json", b"\xff", b"[]", b"[" * 20000):
        with pytest.raises(ValueError):
            passkey.signed_challenge(record, "webauthn.get", ORIGIN)


def test_the_board_uses_ec_p256_keys_and_rsa_keys_of_2048_bits_or_more(tmp_path):
    rsa = new_private_key(tmp_path, ("RSA", "rsa_keygen_bits:2048"))
    assert passkey.usable_key(public_key(new_private_key(tmp_path)))
    assert passkey.usable_key(public_key(rsa))
    assert passkey.checked_sign_in(public_key(rsa), ORIGIN, *answer(rsa, "challenge-1")) == ("challenge-1", 0)

    assert not passkey.usable_key(public_key(new_private_key(tmp_path, ("RSA", "rsa_keygen_bits:1024"))))
    assert not passkey.usable_key(public_key(new_private_key(tmp_path, ("ED25519",))))  # the board cannot check its signature
    assert not passkey.usable_key(passkey.EC_P256_START + bytes(65))                    # the right start, and no point of the curve


def test_an_answer_that_another_key_signed_or_that_changed_after_the_signature_is_refused(tmp_path):
    private_key = new_private_key(tmp_path)
    client_data, authenticator_data, signature = answer(private_key, "challenge-1")
    (tmp_path / "other").mkdir()
    other_key = public_key(new_private_key(tmp_path / "other"))

    with pytest.raises(ValueError, match="signature"):
        passkey.checked_sign_in(other_key, ORIGIN, client_data, authenticator_data, signature)
    with pytest.raises(ValueError, match="signature"):
        more_uses = authenticator_data[:33] + (7).to_bytes(4, "big")
        passkey.checked_sign_in(public_key(private_key), ORIGIN, client_data, more_uses, signature)


def test_a_challenge_opens_one_session_and_only_when_the_board_issued_it(tmp_path):
    access = Access(tmp_path / "private.sqlite")
    access.enroll("owner", password_hash("long test password"), "P", "owner")
    access.add_passkey("owner", "Desktop", "credential-id-0001", b"public key", access.passkey_challenge())

    challenge = access.passkey_challenge()
    assert access.session(access.passkey_session("credential-id-0001", challenge, 0))["name"] == "owner"
    assert access.passkey_session("credential-id-0001", challenge, 0) is None
    assert access.passkey_session("credential-id-0001", "a challenge from elsewhere", 0) is None
    another_board = Access(tmp_path / "another.sqlite")
    assert access.passkey_session("credential-id-0001", another_board.passkey_challenge(), 0) is None


def test_a_visitor_who_asks_for_many_challenges_does_not_end_the_challenge_of_another_browser(tmp_path):
    access = Access(tmp_path / "private.sqlite")
    access.enroll("owner", password_hash("long test password"), "P", "owner")
    access.add_passkey("owner", "Desktop", "credential-id-0001", b"public key", access.passkey_challenge())

    challenge = access.passkey_challenge()
    for _ in range(2000):
        access.passkey_challenge()
    assert access.passkey_session("credential-id-0001", challenge, 0)


def test_a_challenge_is_too_old_after_five_minutes(tmp_path, monkeypatch):
    access = Access(tmp_path / "private.sqlite")
    access.enroll("owner", password_hash("long test password"), "P", "owner")
    access.add_passkey("owner", "Desktop", "credential-id-0001", b"public key", access.passkey_challenge())

    challenge = access.passkey_challenge()
    later = time.time() + 301
    monkeypatch.setattr(time, "time", lambda: later)
    assert access.passkey_session("credential-id-0001", challenge, 0) is None


def test_a_passkey_that_counts_its_uses_must_count_up(tmp_path):
    access = Access(tmp_path / "private.sqlite")
    access.enroll("owner", password_hash("long test password"), "P", "owner")
    access.add_passkey("owner", "Desktop", "credential-id-0001", b"public key", access.passkey_challenge())

    assert access.passkey_session("credential-id-0001", access.passkey_challenge(), 5)
    assert access.passkey_session("credential-id-0001", access.passkey_challenge(), 5) is None  # a copy of the passkey
    assert access.passkey_session("credential-id-0001", access.passkey_challenge(), 6)


def test_a_removed_passkey_a_revoked_account_and_a_password_reset_end_the_passkey_sign_in(tmp_path):
    access = Access(tmp_path / "private.sqlite")
    for name in ("removes", "revoked", "reset", "keeps"):
        access.enroll(name, password_hash("long test password"), "P", "owner")
        access.add_passkey(name, "Desktop", f"credential-id-{name}", b"public key", access.passkey_challenge())

    access.remove_passkey("removes", "credential-id-removes")
    access.revoke("revoked", "P")
    access.reset_password("reset", password_hash("another long password"))

    for name in ("removes", "revoked", "reset"):
        assert access.passkey_session(f"credential-id-{name}", access.passkey_challenge(), 0) is None, name
    assert access.passkey_session("credential-id-keeps", access.passkey_challenge(), 0)


def test_one_account_cannot_remove_or_replace_the_passkey_of_another_account(tmp_path):
    access = Access(tmp_path / "private.sqlite")
    access.enroll("owner", password_hash("long test password"), "P", "owner")
    access.enroll("member", password_hash("long test password"), "P", "member", int(time.time()) + 600)
    access.add_passkey("owner", "Desktop", "credential-id-0001", b"public key", access.passkey_challenge())

    access.remove_passkey("member", "credential-id-0001")
    with pytest.raises(ValueError, match="already added"):
        access.add_passkey("member", "Mine", "credential-id-0001", b"key of the member", access.passkey_challenge())

    assert access.passkey("credential-id-0001")["name"] == "owner"
    assert access.passkey("credential-id-0001")["public_key"] == b"public key"


def test_adding_a_passkey_needs_the_form_token_the_password_and_an_answer_made_for_this_board(tmp_path):
    app = create_app(root=tmp_path / "state", project="P", origin=ORIGIN)
    app.state.access.enroll("owner", password_hash("long test password"), "P", "owner")
    headers = {"origin": ORIGIN, "content-type": "application/x-www-form-urlencoded"}  # as the browser sends each form
    owner = TestClient(app, base_url=ORIGIN)
    owner.post("/login", data={"name": "owner", "password": "long test password"}, headers=headers)
    csrf = app.state.access.session(owner.cookies[COOKIE])["csrf"]
    key = text(public_key(new_private_key(tmp_path)))

    def add(csrf=csrf, password="long test password", origin=ORIGIN, purpose="webauthn.create", public_key=key):
        challenge = owner.post("/login/challenge", headers=headers).json()["challenge"]
        made = json.dumps({"type": purpose, "challenge": challenge, "origin": origin}).encode()
        return owner.post("/personal-settings/passkey", headers=headers, data={
            "csrf": csrf, "password": password, "label": "Desktop", "id": "credential-id-0001",
            "client_data": text(made), "public_key": public_key})

    assert add(csrf="a token from another session").status_code == 403
    assert add(password="").status_code == 403  # a session alone, such as a stolen one, adds no passkey
    assert add(password="a wrong password").status_code == 403
    assert add(origin="https://attacker.test").status_code == 400
    assert add(purpose="webauthn.get").status_code == 400
    assert add(public_key=text(b"not a key")).status_code == 400
    assert app.state.access.passkeys("owner") == []

    # A browser with no session cannot add a passkey.
    visitor = TestClient(app, base_url=ORIGIN)
    assert visitor.post("/personal-settings/passkey", headers=headers, data={"csrf": csrf}).status_code == 401
