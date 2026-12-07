"""Named accounts, revocable sessions, and project-scoped authorization."""
import base64
import getpass
import hashlib
import hmac
import json
import logging
import secrets
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from zoneinfo import available_timezones

import casbin
from casbin.model import Model

# casbin logs every denied check as a warning. Its own off switch is undone when uvicorn configures logging,
# and the board already answers a denial itself, so only casbin's errors reach the service log.
logging.getLogger("casbin").setLevel(logging.ERROR)
log = logging.getLogger(__name__)
# casbin parses its matcher with ast.parse on each check. On Python 3.11.0 to 3.11.7, ast.parse can raise SystemError
# when two threads run it at the same time (CPython issue gh-106905). So one thread at a time asks casbin.
CASBIN_LOCK = threading.Lock()

MODEL = """
[request_definition]
r = principal, scope, granted_scope, action
[policy_definition]
p = principal, action
[policy_effect]
e = some(where (p.eft == allow))
[matchers]
m = r.principal == p.principal && r.scope == r.granted_scope && r.action == p.action
"""
ROLE_ACTIONS = {
    "owner": {"read", "history", "write", "triage", "tune", "operate", "own_action"},
    "maintainer": {"read", "history", "write", "triage", "tune", "own_action"},
    "member": {"read", "own_action"},
    "viewer": {"read", "history"},
}
# Each person's own display choices (PRD line 204). The first value of each is the default.
THEMES = {"system": "Follow the system", "light": "Light", "dark": "Dark"}
DENSITIES = {"comfortable": "Comfortable", "compact": "Compact"}


def time_zones():
    """The time zones a person may choose: UTC, the board's default, and every zone the system's tz database knows."""
    return ["UTC"] + sorted(available_timezones() - {"UTC"})
SESSION_SECONDS = 8 * 3600
LOGIN_BURST = 10
LOGIN_SPACING_MS = 30000
DEVICE_SECONDS = 90 * 24 * 3600
PASSKEY_CHALLENGE_SECONDS = 300

def password_hash(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"

def matches(stored, password):
    try:
        salt, _ = stored.split(":")
        return hmac.compare_digest(stored, password_hash(password, bytes.fromhex(salt)))
    except (ValueError, TypeError):
        return False

def valid_csrf(presented, expected):
    return presented.isascii() and hmac.compare_digest(presented,expected)

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

# A change to the model or the role table gives a new version, so each recorded grant names the policy it used.
POLICY_VERSION = digest(MODEL + json.dumps({role: sorted(actions) for role, actions in ROLE_ACTIONS.items()}, sort_keys=True))[:16]
# The version of every built-in role table a release has shipped. When ROLE_ACTIONS changes, append the new
# POLICY_VERSION here: a board still on an earlier, unchanged built-in table then moves to the new one at start.
RELEASED_POLICY_VERSIONS = ("379f3d201d86a939",)

def record_grant_change(db, action, name, project, previous, new, reason, actor=None):
    # Without a board actor, the OS account that ran the local admin command made the change.
    # Read the row directly: stored_policies() would refuse a grant or revoke on a policy fault or when no policy is stored.
    active = db.execute("SELECT version FROM policies WHERE state='active'").fetchone()
    db.execute("INSERT INTO grant_changes VALUES(?,?,?,?,?,?,?,?,?)", (
        int(time.time()), actor or getpass.getuser(), action, name, project,
        json.dumps(dict(previous)) if previous else None, json.dumps(new) if new else None, reason,
        active[0] if active else POLICY_VERSION))

def open_session(db, name, now):
    """Record a new session for the account and return its token."""
    db.execute("DELETE FROM sessions WHERE until_s<=?", (now,))
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    db.execute("INSERT INTO sessions(token_hash,name,csrf,until_s) VALUES(?,?,?,?)", (digest(token), name, csrf, now + SESSION_SECONDS))
    return token

def sealed(key, body):
    """The keyed hash that shows that the holder of this key made these bytes."""
    return hmac.digest(key, body, "sha256")

class Access:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # shortcut: the key of the passkey challenges lives in this process, so a restart ends the open challenges
        # (five minutes of them at most). Keep the key in the store if the board ever runs as more than one process.
        self.challenge_key = secrets.token_bytes(32)
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts(
                    name TEXT PRIMARY KEY, password_hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS grants(
                    name TEXT NOT NULL REFERENCES accounts(name), project TEXT NOT NULL,
                    role TEXT NOT NULL, until_s INTEGER, PRIMARY KEY(name, project)
                );
                CREATE TABLE IF NOT EXISTS sessions(
                    token_hash TEXT PRIMARY KEY, name TEXT NOT NULL REFERENCES accounts(name),
                    csrf TEXT NOT NULL, until_s INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS login_limits(
                    peer TEXT PRIMARY KEY, next_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS login_devices(
                    token_hash TEXT PRIMARY KEY, name TEXT NOT NULL, until_s INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS grant_changes(
                    at_s INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, name TEXT NOT NULL,
                    project TEXT NOT NULL, previous TEXT, new TEXT, reason TEXT NOT NULL, policy TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS delegations(
                    name TEXT NOT NULL, project TEXT NOT NULL, department TEXT NOT NULL,
                    until_s INTEGER NOT NULL, PRIMARY KEY(name, project, department)
                );
                CREATE TABLE IF NOT EXISTS personal_settings(
                    name TEXT PRIMARY KEY REFERENCES accounts(name), theme TEXT NOT NULL, density TEXT NOT NULL,
                    changed_s INTEGER NOT NULL, timezone TEXT NOT NULL DEFAULT 'UTC', previous TEXT
                );
                CREATE TABLE IF NOT EXISTS passkeys(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL REFERENCES accounts(name), public_key BLOB NOT NULL,
                    sign_count INTEGER NOT NULL, label TEXT NOT NULL, added_s INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS used_passkey_challenges(
                    challenge TEXT PRIMARY KEY, until_s INTEGER NOT NULL
                );
            """)
            # Existing sessions came from the single-project board. Close them so each person signs in again.
            db.execute("BEGIN IMMEDIATE")
            if "project" not in {r["name"] for r in db.execute("PRAGMA table_info(sessions)")}:
                db.execute("ALTER TABLE sessions ADD COLUMN project TEXT")
                db.execute("DELETE FROM sessions")
            columns = {r["name"] for r in db.execute("PRAGMA table_info(personal_settings)")}
            if "timezone" not in columns:
                db.execute("ALTER TABLE personal_settings ADD COLUMN timezone TEXT NOT NULL DEFAULT 'UTC'")
            if "previous" not in columns:
                db.execute("ALTER TABLE personal_settings ADD COLUMN previous TEXT")
        self.path.chmod(0o600)
        with self.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS policies(
                id INTEGER PRIMARY KEY, version TEXT NOT NULL, roles TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('active','shadow','retired')),
                at_s INTEGER NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL
            )""")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_policy_per_state ON policies(state) WHERE state!='retired'")
            store_builtin_policy(db, RELEASED_POLICY_VERSIONS, {role: sorted(actions) for role, actions in ROLE_ACTIONS.items()})
        self.rules = PolicyRules(self.path)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def projects(self):
        with self.connection() as db:
            return [r[0] for r in db.execute("SELECT DISTINCT project FROM grants ORDER BY project")]

    def project_grants(self, project):
        """Current grants of one project and its recorded grant changes, newest change first."""
        with self.connection() as db:
            grants = [dict(r) for r in db.execute(
                "SELECT name,role,until_s FROM grants WHERE project=? ORDER BY name", (project,))]
            changes = [dict(r) for r in db.execute(
                "SELECT at_s,actor,action,name,previous,new,reason FROM grant_changes WHERE project=? ORDER BY rowid DESC LIMIT 50",
                (project,))]
        return grants, changes

    def readable_projects(self, name):
        with self.connection() as db:
            rows=db.execute("SELECT project,role FROM grants WHERE name=? AND (until_s IS NULL OR until_s>?) ORDER BY project",
                            (name,int(time.time()))).fetchall()
        return [r["project"] for r in rows if self.rules.enforce(r["role"],r["project"],r["project"],"read")]

    @staticmethod
    def _validate_verifier(stored):
        salt, digest_hex = stored.split(":")
        if len(bytes.fromhex(salt)) != 16 or len(bytes.fromhex(digest_hex)) != 64:
            raise ValueError("Invalid password verifier")

    @staticmethod
    def _is_last_current_owner(db, name, project):
        """Checked inside the write's transaction, so two owners cannot each remove the other."""
        owners = {r[0] for r in db.execute(
            "SELECT name FROM grants WHERE project=? AND role='owner' AND (until_s IS NULL OR until_s>?)",
            (project, int(time.time())))}
        return owners == {name}

    def enroll(self, name, stored, project, role, until_s=None, reason="", actor=None):
        if role not in ROLE_ACTIONS or not name or not project:
            raise ValueError("Valid principal, project and role required")
        if role != "owner" and (until_s is None or until_s <= int(time.time())):
            raise ValueError("Invitations require a future expiration")
        if stored is not None:
            self._validate_verifier(stored)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if role != "owner" and self._is_last_current_owner(db, name, project):
                raise ValueError("This project needs another current owner before this owner's role can change.")
            current = db.execute("SELECT password_hash FROM accounts WHERE name=?", (name,)).fetchone()
            if current is None:
                if stored is None:
                    raise ValueError("Create the named account before granting it a project")
                db.execute("INSERT INTO accounts VALUES(?,?)", (name, stored))
            elif stored is not None and not hmac.compare_digest(current[0], stored):
                raise ValueError("Account already exists. Use grant for project access or reset-password for the account")
            old = db.execute("SELECT role,until_s FROM grants WHERE name=? AND project=?", (name, project)).fetchone()
            db.execute("INSERT INTO grants VALUES(?,?,?,?) ON CONFLICT(name,project) DO UPDATE SET role=excluded.role, until_s=excluded.until_s",
                       (name, project, role, until_s))
            if old is not None and tuple(old) != (role, until_s):
                db.execute("DELETE FROM sessions WHERE name=? AND (project=? OR project IS NULL)", (name, project))
            if old is not None and old["role"] != role:
                # A delegation belongs to the maintainer grant it was given under; a later re-grant starts without it.
                db.execute("DELETE FROM delegations WHERE name=? AND project=?", (name, project))
            if old is None or tuple(old) != (role, until_s):
                record_grant_change(db, "grant", name, project, old, {"role": role, "until_s": until_s}, reason, actor)

    def reset_password(self, name, stored):
        self._validate_verifier(stored)
        with self.connection() as db:
            if not db.execute("UPDATE accounts SET password_hash=? WHERE name=?", (stored, name)).rowcount:
                raise ValueError("Unknown account")
            db.execute("DELETE FROM sessions WHERE name=?", (name,))
            # A reset answers a lost or stolen password. A person who had the account can have added a passkey.
            db.execute("DELETE FROM passkeys WHERE name=?", (name,))

    def personal_settings(self, name):
        """A person's theme, density and time zone, or the defaults until they choose; changed_s is None then.
        previous holds the three choices their latest save replaced, for that save's Undo (F-27)."""
        with self.connection() as db:
            row = db.execute("SELECT theme,density,timezone,changed_s,previous FROM personal_settings WHERE name=?",
                             (name,)).fetchone()
        if not row:
            return dict(theme="system", density="comfortable", timezone="UTC", changed_s=None, previous=None)
        return dict(row) | {"previous": json.loads(row["previous"]) if row["previous"] else None}

    def set_personal_settings(self, name, theme, density, timezone):
        if theme not in THEMES or density not in DENSITIES or timezone not in time_zones():
            raise ValueError("Choose a theme, a density and a time zone from the lists.")
        replaced = self.personal_settings(name)
        previous = json.dumps({key: replaced[key] for key in ("theme", "density", "timezone")})
        with self.connection() as db:
            db.execute("""INSERT INTO personal_settings(name,theme,density,changed_s,timezone,previous) VALUES (?,?,?,?,?,?)
                ON CONFLICT(name) DO UPDATE SET theme=excluded.theme,density=excluded.density,
                changed_s=excluded.changed_s,timezone=excluded.timezone,previous=excluded.previous""",
                       (name, theme, density, int(time.time()), timezone, previous))

    def revoke(self, name, project, reason="", actor=None):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if self._is_last_current_owner(db, name, project):
                raise ValueError("This project needs another current owner before this owner can be revoked.")
            old = db.execute("SELECT role,until_s FROM grants WHERE name=? AND project=?", (name, project)).fetchone()
            db.execute("DELETE FROM grants WHERE name=? AND project=?", (name, project))
            db.execute("DELETE FROM delegations WHERE name=? AND project=?", (name, project))
            db.execute("DELETE FROM sessions WHERE name=? AND (project=? OR project IS NULL)", (name, project))
            if old is not None:
                record_grant_change(db, "revoke", name, project, old, None, reason, actor)

    def login(self, name, password, peer="local", device=None):
        # Use the transport peer only. The listener ignores untrusted proxy headers.
        # Every visitor through the tunnel shares one peer, so a browser that already signed in to this
        # account (its device token) gets lanes of its own: guesses from elsewhere cannot lock it out.
        now_ms = int(time.time() * 1000)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM login_limits WHERE next_ms<=?", (now_ms,))
            # A person can type "Riley" for the account "riley". Use the stored name from here on, so that each
            # spelling of one name shares one lane of the limiter. A name with the exact spelling comes first.
            name = name.strip()
            known = db.execute("SELECT name FROM accounts WHERE name=? COLLATE NOCASE ORDER BY name<>?", (name, name)).fetchone()
            name = known[0] if known else name.lower()
            if device and len(device) <= 128 and db.execute(
                    "SELECT 1 FROM login_devices WHERE token_hash=? AND name=? AND until_s>?",
                    (digest(device), name, now_ms // 1000)).fetchone():
                peer = "device:" + digest(device)
            # Give each account a lane behind a shared proxy. The aggregate lane bounds
            # password spraying and the number of rows for invented names from one peer.
            lanes = ((digest("peer:" + peer), 60, 1000),
                     (digest("login:" + peer + "\0" + name), LOGIN_BURST, LOGIN_SPACING_MS))
            reserved = []
            delay = 0
            for bucket, burst, spacing in lanes:
                row = db.execute("SELECT next_ms FROM login_limits WHERE peer=?", (bucket,)).fetchone()
                next_ms = row[0] if row else now_ms
                if next_ms > now_ms + (burst + 1) * spacing:
                    next_ms = now_ms  # Clock stepped backward.
                wait = max(0, next_ms - now_ms - (burst - 1) * spacing)
                if wait > spacing:
                    log.warning("Sign-in refused: too many attempts, the limiter asks for a wait")
                    return None
                delay = max(delay, wait)
                reserved.append((bucket, next_ms + spacing))
            db.executemany("INSERT OR REPLACE INTO login_limits VALUES(?,?)", reserved)
            account = db.execute("SELECT password_hash FROM accounts WHERE name=?", (name,)).fetchone()
        if delay:
            time.sleep(delay / 1000)
        stored = account[0] if account else ("00" * 16 + ":" + "00" * 64)
        if not matches(stored, password) or account is None:
            # The log never has the typed name or the password: a person can type a password into the name field.
            log.warning("Sign-in refused: %s", "wrong password" if account else "no account has this name")
            return None
        now = int(time.time())
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("""SELECT 1 FROM accounts a JOIN grants g ON a.name=g.name
                    WHERE a.name=? AND a.password_hash=? AND (g.until_s IS NULL OR g.until_s>?)""",
                    (name, stored, now)).fetchone():
                log.warning("Sign-in refused: the account has no current access")
                return None
            return open_session(db, name, now)

    # ---- Passkeys. passkey.py checks the answer of a passkey; these methods keep the records. ----

    def passkey_challenge(self):
        """Return a new random challenge for one passkey request. It is good for five minutes and for one use.

        A visitor gets a challenge before the sign-in, so the board must not record each one: a visitor could
        then fill the table. The challenge holds its end time and a keyed hash, and the board records it only
        when a passkey has answered it."""
        end = int(time.time()) + PASSKEY_CHALLENGE_SECONDS
        body = end.to_bytes(8, "big") + secrets.token_bytes(16)
        return base64.urlsafe_b64encode(body + sealed(self.challenge_key, body)).rstrip(b"=").decode()

    def spend_challenge(self, db, challenge, now):
        """True when this board issued the passkey challenge, it is not too old, and nobody used it before."""
        try:
            issued = base64.urlsafe_b64decode(challenge + "=" * (-len(challenge) % 4))
        except ValueError:
            return False
        body, seal, end = issued[:24], issued[24:], int.from_bytes(issued[:8], "big")
        if not hmac.compare_digest(seal, sealed(self.challenge_key, body)) or end <= now:
            return False
        db.execute("DELETE FROM used_passkey_challenges WHERE until_s<=?", (now,))
        # Record the bytes, not the text: more than one text can give the same bytes.
        return db.execute("INSERT OR IGNORE INTO used_passkey_challenges VALUES(?,?)", (body.hex(), end)).rowcount == 1

    def add_passkey(self, name, label, credential, public_key, challenge):
        """Record a passkey for this account. `challenge` is the one that the passkey answered."""
        if not credential.isascii() or not 16 <= len(credential) <= 1400:
            raise ValueError("The browser did not send a passkey. Try again.")
        now = int(time.time())
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.spend_challenge(db, challenge, now):
                raise ValueError("The request was open for too long. Try again.")
            # Another account cannot take the place of a recorded passkey.
            if db.execute("SELECT 1 FROM passkeys WHERE id=?", (credential,)).fetchone():
                raise ValueError("This passkey is already added.")
            db.execute("INSERT INTO passkeys VALUES(?,?,?,0,?,?)",
                       (credential, name, public_key, " ".join(label.split())[:40] or "Passkey", now))

    def passkeys(self, name):
        with self.connection() as db:
            return [dict(row) for row in db.execute("SELECT id,label,added_s FROM passkeys WHERE name=? ORDER BY added_s,id", (name,))]

    def remove_passkey(self, name, credential):
        with self.connection() as db:
            db.execute("DELETE FROM passkeys WHERE name=? AND id=?", (name, credential))

    def passkey(self, credential):
        """The account and the public key of a recorded passkey, or None."""
        with self.connection() as db:
            row = db.execute("SELECT id,name,public_key FROM passkeys WHERE id=?", (credential,)).fetchone()
            return dict(row) if row else None

    def passkey_session(self, credential, challenge, count):
        """Open a session for the account of a passkey whose signature the caller has checked. Return the token,
        or None. `challenge` and `count` are the values that the passkey signed."""
        now = int(time.time())
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.spend_challenge(db, challenge, now):
                log.warning("Sign-in refused: the passkey answered a challenge that is old, used or not from this board")
                return None
            # A passkey that counts its uses must count up. A count that does not rise shows a copy of the passkey.
            # Many passkeys do not count and always send 0.
            if not db.execute("UPDATE passkeys SET sign_count=? WHERE id=? AND (sign_count<? OR (sign_count=0 AND ?=0))",
                              (count, credential, count, count)).rowcount:
                log.warning("Sign-in refused: the use count of the passkey did not rise")
                return None
            account = db.execute("""SELECT p.name FROM passkeys p JOIN grants g ON g.name=p.name
                WHERE p.id=? AND (g.until_s IS NULL OR g.until_s>?)""", (credential, now)).fetchone()
            if not account:
                log.warning("Sign-in refused: the account has no current access")
                return None
            return open_session(db, account[0], now)

    def remember_device(self, name, device=None):
        """Return the browser's device token for this account, issuing a new one unless it already holds one."""
        now = int(time.time())
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM login_devices WHERE until_s<=?", (now,))
            if device and len(device) <= 128 and db.execute(
                    "SELECT 1 FROM login_devices WHERE token_hash=? AND name=?", (digest(device), name)).fetchone():
                return device
            device = secrets.token_urlsafe(32)
            db.execute("INSERT INTO login_devices VALUES(?,?,?)", (digest(device), name, now + DEVICE_SECONDS))
            return device

    def session(self, token):
        if not token or len(token)>128:
            return None
        with self.connection() as db:
            row=db.execute("SELECT name,csrf,project FROM sessions WHERE token_hash=? AND until_s>?",(digest(token),int(time.time()))).fetchone()
            return dict(row) if row else None

    def select_project(self, token, csrf, previous, target):
        """Compare and switch atomically; every successful switch invalidates older forms."""
        now=int(time.time())
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("""SELECT s.csrf,g.role FROM sessions s JOIN grants g ON g.name=s.name AND g.project=?
                WHERE s.token_hash=? AND s.project IS ? AND s.until_s>? AND (g.until_s IS NULL OR g.until_s>?)""",
                (target,digest(token),previous,now,now)).fetchone()
            if not row or not valid_csrf(csrf,row["csrf"]) or not self.rules.enforce(row["role"],target,target,"read"):
                return False
            db.execute("UPDATE sessions SET project=?,csrf=? WHERE token_hash=?",
                       (target,secrets.token_urlsafe(32),digest(token)))
        return True

    def logout(self, token):
        with self.connection() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?",(digest(token),))

    @contextmanager
    def command_guard(self, token, expected_csrf, project, actor, permission, primary):
        with self.connection() as db:
            # Hold through the ledger commit. Revocation and project changes use this same DB.
            db.execute("BEGIN IMMEDIATE")
            now=int(time.time())
            row=db.execute("""SELECT s.name,s.csrf,s.project,g.role FROM sessions s JOIN grants g
                    ON g.name=s.name AND g.project=s.project WHERE s.token_hash=? AND s.until_s>?
                    AND (g.until_s IS NULL OR g.until_s>?)""",(digest(token),now,now)).fetchone()
            if (not row or row["name"]!=actor or row["project"]!=project or
                    not hmac.compare_digest(row["csrf"],expected_csrf) or
                    not self.rules.enforce(row["role"],project,row["project"],permission)):
                raise PermissionError("This session no longer authorizes the command")
            def verify_scope(ledger_db):
                if project!=primary and not ledger_db.execute("SELECT 1 FROM wf_projects WHERE project=?",(project,)).fetchone():
                    raise PermissionError("Project is no longer enrolled")
            yield verify_scope

    def allows(self, name, project, action):
        with self.connection() as db:
            row=db.execute("SELECT role, project FROM grants WHERE name=? AND project=? AND (until_s IS NULL OR until_s>?)",
                           (name,project,int(time.time()))).fetchone()
        return bool(row and self.rules.enforce(row["role"],project,row["project"],action))

    def delegate(self, name, project, department, until_s, reason):
        """Let a current project maintainer enroll and drain one department's agents until `until_s`."""
        now = int(time.time())
        if not department or until_s is None or until_s <= now:
            raise ValueError("A delegation names a department and a future expiration")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            grant = db.execute("SELECT role FROM grants WHERE name=? AND project=? AND (until_s IS NULL OR until_s>?)",
                               (name, project, now)).fetchone()
            if not grant or grant["role"] != "maintainer":
                raise ValueError("Only a current project maintainer can hold a department delegation")
            old = db.execute("SELECT department,until_s FROM delegations WHERE name=? AND project=? AND department=?",
                             (name, project, department)).fetchone()
            db.execute("""INSERT INTO delegations VALUES(?,?,?,?)
                ON CONFLICT(name,project,department) DO UPDATE SET until_s=excluded.until_s""", (name, project, department, until_s))
            record_grant_change(db, "delegate", name, project, old, {"department": department, "until_s": until_s}, reason)

    def undelegate(self, name, project, department, reason):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT department,until_s FROM delegations WHERE name=? AND project=? AND department=?",
                             (name, project, department)).fetchone()
            db.execute("DELETE FROM delegations WHERE name=? AND project=? AND department=?", (name, project, department))
            if old is not None:
                record_grant_change(db, "undelegate", name, project, old, None, reason)

    def delegated(self, name, project, department):
        with self.connection() as db:
            return db.execute("SELECT 1 FROM delegations WHERE name=? AND project=? AND department=? AND until_s>?",
                              (name, project, department, int(time.time()))).fetchone() is not None

    def active_policy_version(self):
        with self.connection() as db:
            return stored_policies(db)["active"][0]

    def active_roles(self):
        """The active policy: each role with the sorted list of the actions that it allows."""
        with self.connection() as db:
            return stored_policies(db)["active"][1]

    def unassigned_actions(self):
        """Actions the code checks that no role in the active policy holds, so they are denied to everyone.
        Under the built-in table there are none; under an owner's policy they are often actions a later release added."""
        with self.connection() as db:
            roles = stored_policies(db)["active"][1]
        return sorted(POLICY_ACTIONS - set().union(*roles.values()))

    def preview_policy(self, roles):
        """Compare a proposed role table with the active policy: both versions, the changed actions,
        the current grants they affect, and what a shadow of the proposal has decided so far."""
        proposed = checked_policy(roles)
        version = policy_version(proposed)
        with self.connection() as db:
            current_version, current = stored_policies(db)["active"]
            grants = db.execute("SELECT name,project,role FROM grants WHERE until_s IS NULL OR until_s>? ORDER BY project,name",
                                (int(time.time()),)).fetchall()
        changes = {role: {"added": sorted(set(proposed[role]) - set(current[role])),
                          "removed": sorted(set(current[role]) - set(proposed[role]))}
                   for role in proposed if proposed[role] != current[role]}
        return {"current": current_version, "proposed": version, "changes": changes,
                "affected": [dict(g) for g in grants if g["role"] in changes],
                "shadow": self.rules.shadow_decisions(version)}

    def change_policy(self, roles, expected, actor, reason, state):
        """Store a valid role table as the active policy, or as a shadow that is compared but not enforced.
        Refused unless `expected` is still the active version, so an Apply never acts on a stale preview."""
        if state not in ("active", "shadow"):
            raise ValueError("A policy change makes the proposal active or shadow")
        if not reason.strip():
            raise ValueError("A policy change needs a reason")
        proposed = checked_policy(roles)
        version = policy_version(proposed)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = stored_policies(db)["active"][0]
            if current != expected:
                raise ValueError(f"The active policy is {current}, not {expected}. Preview the change again")
            if version == current:
                raise ValueError("The proposal is the active policy")
            # A new candidate or a new active policy ends the previous comparison.
            db.execute("UPDATE policies SET state='retired' WHERE state='shadow'")
            if state == "active":
                db.execute("UPDATE policies SET state='retired' WHERE state='active'")
            db.execute("INSERT INTO policies(version,roles,state,at_s,actor,reason) VALUES(?,?,?,?,?,?)",
                       (version, json.dumps(proposed, sort_keys=True), state, int(time.time()), actor, reason))
        return version


# Policy as data. The code defines the roles and the actions it checks; the stored policy says which
# role holds which action. A load or validation fault refuses every check and names the fault.

POLICY_ACTIONS = frozenset().union(*ROLE_ACTIONS.values())

class PolicyError(RuntimeError):
    """The stored access policy cannot be loaded, so every authorization check is refused."""

def policy_version(roles):
    # B-148's formula, so the built-in role table keeps the version already recorded on grant changes.
    return digest(MODEL + json.dumps(roles, sort_keys=True))[:16]

def checked_policy(roles):
    """Return a role table in canonical form, or raise ValueError naming what is wrong with it."""
    if not isinstance(roles, dict) or set(roles) != set(ROLE_ACTIONS):
        raise ValueError("A policy assigns actions to exactly these roles: " + ", ".join(sorted(ROLE_ACTIONS)))
    for role, actions in roles.items():
        if not isinstance(actions, list) or not all(isinstance(a, str) for a in actions) or len(set(actions)) != len(actions):
            raise ValueError(f"Role {role} needs a list of distinct action names")
        unknown = set(actions) - POLICY_ACTIONS
        if unknown:
            raise ValueError(f"Role {role} names unknown actions: {', '.join(sorted(unknown))}")
    if "operate" not in roles["owner"]:
        raise ValueError("The owner role keeps operate, so the policy can still be changed")
    return {role: sorted(actions) for role, actions in roles.items()}

def stored_policies(db):
    """Return {state: (version, roles)} for the active policy and any shadow. Any fault raises PolicyError."""
    try:
        rows = db.execute("SELECT state,version,roles FROM policies WHERE state!='retired'").fetchall()
    except sqlite3.Error as error:
        raise PolicyError(f"Access policy unavailable: {error}") from error
    policies = {}
    for state, version, text in rows:
        try:
            roles = checked_policy(json.loads(text))
        except (ValueError, TypeError) as error:
            raise PolicyError(f"Access policy {version} is invalid: {error}") from error
        if policy_version(roles) != version:
            raise PolicyError(f"Access policy {version} does not match its stored content")
        policies[state] = (version, roles)
    if "active" not in policies:
        raise PolicyError("Access policy unavailable: no active policy is stored")
    return policies

def matches_its_version(version, text):
    """Whether stored policy text is still the table its version names. Unlike checked_policy, this accepts
    actions this release does not know, so it can recognise a later release's table after a rollback."""
    try:
        return policy_version(json.loads(text)) == version
    except ValueError:
        return False

def store_builtin_policy(db, released, builtin):
    """Run at start. Store the built-in role table `builtin` as the first policy. On a later start, make it the
    active policy when the active one is another release's built-in table that the system stored:
    - after an upgrade, an earlier table: `released` lists its version and it still loads;
    - after a rollback, a later table: a release upgrade or rollback stored it, it still matches its version,
      and this board once ran `builtin` itself.
    A policy an owner applied, or a damaged one, is never replaced here."""
    version = policy_version(builtin)
    roles = json.dumps(builtin, sort_keys=True)
    db.execute("BEGIN IMMEDIATE")
    db.execute("""INSERT INTO policies(version,roles,state,at_s,actor,reason)
        SELECT ?,?,'active',?,'system','Built-in role table' WHERE NOT EXISTS(SELECT 1 FROM policies)""",
        (version, roles, int(time.time())))
    row = db.execute("SELECT version,actor,reason FROM policies WHERE state='active'").fetchone()
    if row is None:
        return  # Every check keeps refusing with "no active policy is stored". A release does not repair it.
    active, actor, cause = row
    if actor != "system" or active == version:
        return
    if active in released:
        try:
            stored_policies(db)
        except PolicyError:
            return  # A damaged policy keeps refusing every check and naming its fault. A release does not repair it.
        reason = f"Release upgrade from built-in role table {active}"
    else:
        # This code may not know every action of a later table, so it checks only that each stored row is intact.
        stored = db.execute("SELECT version,roles FROM policies WHERE state!='retired'").fetchall()
        ran_before = db.execute("SELECT 1 FROM policies WHERE state='retired' AND actor='system' AND version=?",
                                (version,)).fetchone()
        written_by_a_release = cause.startswith(("Release upgrade from built-in role table",
                                                 "Release rollback to built-in role table"))
        if not (written_by_a_release and ran_before and all(matches_its_version(v, text) for v, text in stored)):
            return
        reason = f"Release rollback to built-in role table {version}"
    # As an Apply does: the new active policy also ends any comparison with a shadow. Retired rows keep the history.
    db.execute("UPDATE policies SET state='retired' WHERE state IN ('active','shadow')")
    db.execute("INSERT INTO policies(version,roles,state,at_s,actor,reason) VALUES(?,?,'active',?,'system',?)",
               (version, roles, int(time.time()), reason))

class PolicyRules:
    """Enforce the stored policy. Each check reads it again, so an Apply from another process takes effect at once."""

    def __init__(self, path):
        self.path = path
        # Checks run inside callers' locked access.sqlite transactions, so shadow decisions have their own file.
        self.shadow_path = path.with_name(path.stem + "-shadow.sqlite")
        self.enforcers = {}

    def enforcer(self, version, roles):
        # A version is a digest of its roles, so it names exactly one enforcer.
        if version not in self.enforcers:
            model = Model()
            model.load_model_from_text(MODEL)
            enforcer = casbin.Enforcer(model)
            for role, actions in roles.items():
                for action in actions:
                    enforcer.add_policy(role, action)
            self.enforcers[version] = enforcer
        return self.enforcers[version]

    def enforce(self, role, scope, granted_scope, action):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            policies = stored_policies(db)
        with CASBIN_LOCK:
            allowed = self.enforcer(*policies["active"]).enforce(role, scope, granted_scope, action)
        if "shadow" in policies:
            version, roles = policies["shadow"]
            with CASBIN_LOCK:
                would = self.enforcer(version, roles).enforce(role, scope, granted_scope, action)
            try:
                with closing(sqlite3.connect(self.shadow_path, timeout=10)) as db, db:
                    db.execute("""CREATE TABLE IF NOT EXISTS shadow_decisions(
                        version TEXT NOT NULL, role TEXT NOT NULL, action TEXT NOT NULL, active INTEGER NOT NULL,
                        shadow INTEGER NOT NULL, seen INTEGER NOT NULL, last_s INTEGER NOT NULL,
                        PRIMARY KEY(version,role,action,active,shadow))""")
                    db.execute("""INSERT INTO shadow_decisions VALUES(?,?,?,?,?,1,?)
                        ON CONFLICT(version,role,action,active,shadow) DO UPDATE SET seen=seen+1, last_s=excluded.last_s""",
                        (version, role, action, allowed, would, int(time.time())))
                self.shadow_path.chmod(0o600)
            except (sqlite3.Error, OSError) as error:
                raise PolicyError(f"Shadow policy {version} cannot record its decision: {error}") from error
        return allowed

    def shadow_decisions(self, version):
        """What the shadow of `version` decided next to the active policy, one row per role, action and outcome."""
        if not self.shadow_path.exists():
            return []
        with closing(sqlite3.connect(self.shadow_path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(
                "SELECT role,action,active,shadow,seen,last_s FROM shadow_decisions WHERE version=? ORDER BY role,action,active",
                (version,))]
