## What this changes

<!-- One or two sentences: what the board did before, and what it does after. -->

## Why

<!-- The problem that this change solves. -->

Closes #<!-- the issue; a small fix can have none -->

## How you verified it

<!-- The tests that you ran, or the steps that you did by hand. "It should work" is not a check. -->

## Checklist

- [ ] `.venv/bin/python -m pytest -q -n auto` passes
- [ ] `.venv/bin/ruff check .` and `.venv/bin/python tools/quality/check.py` pass
- [ ] A test covers the new behavior, or a note tells why not
- [ ] The documents in `docs/` agree with the change
- [ ] The commits have no `Co-Authored-By` line for an AI tool
- [ ] I can explain each line of this change
