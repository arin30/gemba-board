# The rehearsal

The rehearsal moves one work item from its capture to its merge on a real board. It uses the real session script,
real `tmux` and real `git`. It needs no agent tool, no sign-in and no GitHub.

Run the rehearsal after a change to the autopilot, the session script, a harness or a forge.

A maintainer can also start it on GitHub: open Actions, select the workflow `rehearsal` and select "Run workflow".

## How to run it

1. Install Docker and start it.
2. Open a terminal in the folder of the repository.
3. Run `tests/e2e/run.sh`.
4. Wait about 10 minutes. The autopilot works one time each minute.
5. Read the last line. It starts with `PASS` or `FAIL`.

The script ends with 0 only for `PASS`. Docker removes the container when the script ends.

## What the rehearsal does

1. It builds the image of the board from `Dockerfile`. Then it adds the stand-in files to a second image.
2. It makes a repository on the disk of the container, with the work branch `main`.
3. It starts `gemba serve`.
4. It makes the first account on the page `/setup`.
5. It captures one request and turns the autopilot on. It uses the routes that the pages use.
6. It waits until the item is done and the commit of the build is in the work branch.
7. It makes sure that the factory has no open alert.

## The stand-in files

The files are in `tests/e2e/`. The board package does not contain them.

| File | What it is |
| --- | --- |
| `demo.sh` | The harness of the stand-in agent. It has the functions that the [harness guide](../gemba/agents/agent_host/harnesses/README.md) lists. |
| `demo` | The stand-in agent. A plan session reports a plan. A build session makes one commit and reports done. A review session approves. The agent reports through the report plugin, as a real tool does. |
| `local.sh` | The stand-in forge. It has the functions that the [forge guide](../gemba/agents/agent_host/forges/README.md) lists. A pull request is a file in the repository on the disk. |
| `rehearse.py` | The steps of the rehearsal. It runs in the container. |
| `Dockerfile` | The second image. It copies `demo.sh` and `local.sh` into the installed board and sets `GEMBA_FORGE=local`. |

## When the rehearsal fails

For `FAIL`, the script prints the state of the board: the item, the agent sessions, the alerts, the reports, the
branches and the last lines of the board.

Find the cause in the board. Do not make the stand-in files easier to pass.

## Limits

- The stand-in forge has no checks and no merge queue. Each pull request is mergeable.
- The stand-in agent does not read its prompt. The rehearsal does not show that a prompt is correct.
- The rehearsal does not use a node. The board runs the session script on its own machine.
