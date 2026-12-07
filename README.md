# Gemba Board

Gemba Board is a web board that runs AI coding agents against your repository. You add a work item. The board
starts agent sessions that plan the item, build it, review it and merge the pull request. You see each step on
the board and you answer only the questions that need a person.

"Gemba" is the place where the work is done. The board shows that place.

## Status

This repository is in preparation for its first release, `0.1.0`. You can start the board and set it up, but it is
not ready for real work yet. The list below shows what works now and what the first release adds.

| Part | Now | In `0.1.0` |
|---|---|---|
| Start with one command on one computer | Yes | Yes |
| Work items, the factory floor, measures, alerts | Yes | Yes |
| Agent sessions with Claude Code, Codex, Antigravity and OpenCode | Yes, with one adapter file for each tool. A [rehearsal](docs/rehearsal.md) with a stand-in agent runs one item from capture to merge. A run with a real tool is not yet tested in this repository. | Yes |
| GitHub repositories | Yes | Yes |
| GitLab repositories | No. One file holds all calls to the repository host, so GitLab is one more file. | No |
| Limits of the autopilot in Settings | Yes | Yes |
| Agents on other machines through SSH | You add a node in Settings and test the connection. | Each node that you add in Settings |
| One page for all agents: sessions with their models, background agents and scheduled jobs | Yes | Yes |
| Accounts and roles on the Settings page | Yes | Yes |
| Phone notices through ntfy, set up in Settings | Yes | Yes |

## Start the board

With Docker:

```sh
docker compose up
```

Without Docker (Python 3.11 or later, Node.js 20.19 or later, `git`, `tmux`):

```sh
(cd ui && npm ci --ignore-scripts && npm run build)
python3 -m venv .venv
.venv/bin/pip install -c constraints.txt .
.venv/bin/gemba serve
```

Then open http://localhost:8080 . A new board shows the set-up page. The start command prints the set-up code
that the page asks for. On the page, you make the first account and name your GitHub repository.

The board keeps all its data in one folder: `gemba-data` in the current folder, or the Docker volume `gemba-data`.
The board listens only on this computer. To open it to other computers, put an HTTPS proxy before it and start it
with `--origin https://your-address`.

The Docker image does not contain the agent tools. Install the tools in your own image, or run the agents on a
second machine.

## Parts of the repository

- `gemba/`: the board. A Python package (FastAPI, SQLite). [docs/README.md](docs/README.md) tells where each thing lives.
- `ui/`: the React pages of the board.
- `gemba/agents/agent_host/`: the files for a machine that runs agent sessions. `gemba-session` starts and reads the sessions.
- `tests/`: the tests, in folders with the names of the code that they test.
- `deploy/`: the scripts for the optional vault machine.
- `tools/`: the checks that CI runs.
- `docs/`: the guides, the decision records and the description of how the agents work.

## Guides

- [Quick start on one computer](docs/quick-start.md)
- [Run the agents on a second machine](docs/nodes.md)
- [Accounts and roles](docs/roles.md)
- [Add a repository host](gemba/agents/agent_host/forges/README.md)
- [The vault, an optional second machine](docs/vault.md)
- [Add an agent tool](gemba/agents/agent_host/harnesses/README.md)
- [How the factory works](docs/autopilot-factory.md)

## Build and test

You need Python 3.11 or later, Node.js 20.19 or later, `git`, `openssl` and GnuPG.

```sh
(cd ui && npm ci --ignore-scripts && npm run build)
python3 -m venv .venv
.venv/bin/pip install -c constraints.txt -e . -r requirements-test.txt
.venv/bin/python -m pytest -q -n auto
```

See [CONTRIBUTING.md](.github/CONTRIBUTING.md) for the rules of a change and [SECURITY.md](.github/SECURITY.md) to report a
security problem.

## Licence

Apache License 2.0. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
