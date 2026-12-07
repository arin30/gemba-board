# Compatibility

| Board (`main-gemba`) | Work ledger schema |
|---|---|
| 2.0.0a3 | 3 |

`main-gemba/test_packaging.py` reads these values from the code and fails when no row matches them.

## What each column is

- **Board**: the version in `main-gemba/pyproject.toml`.
- **Work ledger schema**: the SQLite `user_version` that the board writes when it makes its ledger
  (`main-gemba/ledger.py`). The board refuses a ledger from a newer release. It upgrades an older ledger one
  version at a time.

## Changing a version

A new ledger schema is a breaking change. Record a decision first (see [CONTRIBUTING.md](../CONTRIBUTING.md)).
Add a row for the new release and keep the old rows, so that each installation can see what it needs before it
upgrades.
