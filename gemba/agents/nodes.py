"""The machines that do the board's work: the nodes.

A node is a machine that the board reaches through SSH. A node has one or more roles:

- "agents": the node runs the agent sessions (gemba/agents/agent_host/gemba-session).
- "vault": the node keeps the signed receipts of the board's changes.

A board with no node that has the role "agents" runs the agent sessions on its own machine.

The board has one SSH key pair of its own, in its data folder. A person never gives the board a private key: the
person puts the board's public key on the node (authorized_line). So the board holds no key that opens other systems.
"""
from pathlib import Path
import re
import subprocess

from gemba.work.ledger import LedgerInvalid, identity

ROLES = ("agents", "vault")
# The session script on the board's own machine.
LOCAL_SESSION_COMMAND = str(Path(__file__).resolve().parent / "agent_host" / "gemba-session")
# The session script on a node. The board's key can run this command and no other.
SESSION_COMMAND = "/usr/local/sbin/gemba-session"

_SCHEMA = """CREATE TABLE IF NOT EXISTS nodes(
 name TEXT PRIMARY KEY, target TEXT NOT NULL, port INTEGER NOT NULL, roles TEXT NOT NULL
)"""
# user@host. The host is a name or an IPv4 address. These characters cannot start an ssh option or a shell command.
_TARGET = re.compile(r"[a-z_][a-z0-9_-]{0,31}@[A-Za-z0-9][A-Za-z0-9.-]{0,252}")


def nodes(db):
    """Each node, in the order of its name: name, target (user@host), port and roles (a list)."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nodes'").fetchone():
        return []
    return [dict(name=row["name"], target=row["target"], port=row["port"], roles=row["roles"].split(","))
            for row in db.execute("SELECT name,target,port,roles FROM nodes ORDER BY name")]


def add_node(ledger, project, actor, key, name, target, roles, port=22):
    """Save a node, or change the node that has this name."""
    identity(name)
    if not _TARGET.fullmatch(target):
        raise LedgerInvalid("Give the node as user@host, for example agent@build-1.example.com")
    if type(port) is not int or not 1 <= port <= 65535:
        raise LedgerInvalid("The SSH port is a number from 1 to 65535")
    if not roles or set(roles) - set(ROLES) or len(set(roles)) != len(roles):
        raise LedgerInvalid("Choose one or more of the roles: " + ", ".join(ROLES))
    saved = ",".join(sorted(roles))

    def apply(db, now):
        db.execute(_SCHEMA)
        db.execute("INSERT INTO nodes(name,target,port,roles) VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                   "target=excluded.target,port=excluded.port,roles=excluded.roles", (name, target, port, saved))
        return None, dict(name=name, target=target, port=port, roles=sorted(roles))

    return ledger._command(project, actor, key, "add_node", dict(name=name, target=target, port=port, roles=saved), apply)


def remove_node(ledger, project, actor, key, name):
    """Remove a node. The work of its roles returns to the board's own machine."""
    def apply(db, now):
        if not any(node["name"] == name for node in nodes(db)):
            raise LedgerInvalid(f"No node has the name {name}")
        db.execute("DELETE FROM nodes WHERE name=?", (name,))
        return None, dict(name=name)

    return ledger._command(project, actor, key, "remove_node", dict(name=name), apply)


def node_with_role(db, role):
    """The first node, by name, that has the role, or None. One node does the work of a role."""
    return next((node for node in nodes(db) if role in node["roles"]), None)


def key_path(data):
    """The board's private SSH key. The public key is the same path with ".pub"."""
    return data / "node-key"


def public_key(data):
    """The board's public SSH key as one line. The first call makes the key pair."""
    path = key_path(data)
    if not path.exists():
        made = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "gemba-board", "-f", str(path)],
                              capture_output=True, text=True)
        if made.returncode:
            raise OSError("ssh-keygen could not make the board's key: " + made.stderr.strip()[-200:])
    return path.with_name(path.name + ".pub").read_text().strip()


def authorized_line(data):
    """The line that a person adds to ~/.ssh/authorized_keys of the node's user. With it, the board's key runs the
    session script and nothing else."""
    return f'command="{SESSION_COMMAND}",restrict {public_key(data)}'


def ssh_command(data, node, first_contact=False):
    """The start of each ssh call to the node. The board accepts the node's host key at the first contact (the test
    of a new node) and refuses a changed host key after that."""
    # shortcut: trust on first use; a person who needs more compares the host key in node-known-hosts by hand.
    return ["ssh", "-F", "/dev/null", "-i", str(key_path(data)), "-p", str(node["port"]),
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", f"UserKnownHostsFile={data / 'node-known-hosts'}",
            "-o", "StrictHostKeyChecking=" + ("accept-new" if first_contact else "yes"),
            "-o", "ConnectTimeout=10", node["target"]]


def agent_command(db, data):
    """The start of each call of the session script: on the node with the role "agents", or on the board's own
    machine when no node has that role."""
    node = node_with_role(db, "agents")
    return ssh_command(data, node) if node else [LOCAL_SESSION_COMMAND]
