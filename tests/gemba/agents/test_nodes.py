from contextlib import closing

import pytest

from gemba.agents import nodes
from gemba.work.ledger import Ledger, LedgerInvalid


def saved_nodes(ledger):
    with closing(ledger._connect()) as db:
        return nodes.nodes(db)


def test_a_new_board_has_no_node_so_no_node_runs_the_agents(tmp_path):
    ledger = Ledger(tmp_path / "work.sqlite")
    assert saved_nodes(ledger) == []
    with closing(ledger._connect()) as db:
        assert nodes.node_with_role(db, "agents") is None


def test_a_saved_node_is_listed_changed_by_its_name_and_removed(tmp_path):
    ledger = Ledger(tmp_path / "work.sqlite")
    nodes.add_node(ledger, "P", "owner", "add-1", "build-1", "agent@build-1.example.com", ["agents"])
    nodes.add_node(ledger, "P", "owner", "add-2", "store", "vault@192.0.2.7", ["vault"], port=2222)
    assert saved_nodes(ledger) == [
        dict(name="build-1", target="agent@build-1.example.com", port=22, roles=["agents"]),
        dict(name="store", target="vault@192.0.2.7", port=2222, roles=["vault"])]
    with closing(ledger._connect()) as db:
        assert nodes.node_with_role(db, "vault")["name"] == "store"

    nodes.add_node(ledger, "P", "owner", "change", "build-1", "agent@build-2.example.com", ["vault", "agents"])
    assert saved_nodes(ledger)[0] == dict(name="build-1", target="agent@build-2.example.com", port=22,
                                          roles=["agents", "vault"])

    nodes.remove_node(ledger, "P", "owner", "remove", "build-1")
    assert [node["name"] for node in saved_nodes(ledger)] == ["store"]
    with pytest.raises(LedgerInvalid, match="No node has the name build-1"):
        nodes.remove_node(ledger, "P", "owner", "remove-again", "build-1")


@pytest.mark.parametrize("target", ["build-1.example.com", "-oProxyCommand=sh@host", "agent@host;reboot", "agent@-host",
                                    "agent@host name", ""])
def test_a_target_that_is_not_user_at_host_is_refused(tmp_path, target):
    ledger = Ledger(tmp_path / "work.sqlite")
    with pytest.raises(LedgerInvalid, match="user@host"):
        nodes.add_node(ledger, "P", "owner", "add", "build-1", target, ["agents"])
    assert saved_nodes(ledger) == []


@pytest.mark.parametrize("roles", [[], ["agents", "agents"], ["root"]])
def test_a_node_needs_roles_that_the_board_knows(tmp_path, roles):
    ledger = Ledger(tmp_path / "work.sqlite")
    with pytest.raises(LedgerInvalid, match="roles"):
        nodes.add_node(ledger, "P", "owner", "add", "build-1", "agent@host", roles)


def test_the_board_makes_one_key_pair_and_its_line_allows_only_the_session_script(tmp_path):
    line = nodes.authorized_line(tmp_path)
    assert line.startswith('command="/usr/local/sbin/gemba-session",restrict ssh-ed25519 ')
    assert (tmp_path / "node-key").stat().st_mode & 0o077 == 0  # only the board's user reads the private key
    assert nodes.authorized_line(tmp_path) == line  # the second call keeps the key


def test_the_ssh_call_accepts_a_host_key_only_at_the_first_contact(tmp_path):
    node = dict(name="build-1", target="agent@build-1.example.com", port=2222, roles=["agents"])
    later = nodes.ssh_command(tmp_path, node)
    first = nodes.ssh_command(tmp_path, node, first_contact=True)
    assert later[-1] == "agent@build-1.example.com" and later[later.index("-p") + 1] == "2222"
    assert "StrictHostKeyChecking=yes" in later and "StrictHostKeyChecking=accept-new" in first
    assert f"UserKnownHostsFile={tmp_path / 'node-known-hosts'}" in later


def test_the_agents_run_on_the_board_machine_until_a_node_has_the_role_agents(tmp_path):
    ledger = Ledger(tmp_path / "work.sqlite")
    with closing(ledger._connect()) as db:
        local = nodes.agent_command(db, tmp_path)
    assert local == [nodes.LOCAL_SESSION_COMMAND] and local[0].endswith("agent_host/gemba-session")

    nodes.add_node(ledger, "P", "owner", "add", "build-1", "agent@build-1.example.com", ["agents"])
    with closing(ledger._connect()) as db:
        remote = nodes.agent_command(db, tmp_path)
    assert remote[0] == "ssh" and remote[-1] == "agent@build-1.example.com"
