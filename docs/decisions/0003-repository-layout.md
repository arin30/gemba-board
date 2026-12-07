# 0003: The repository is laid out like a library

- Status: accepted
- Date: 2026-12-07
- Decided by: the project owner
- Discussion: the owner asked for the library layout rules of an earlier project in this repository.

## Problem

A person who has never seen the repository must find a thing where its name says it is. The tree did not allow
that. One flat folder, `main-gemba`, held 58 modules of the board and 51 test files side by side, with the page
source, the templates and the agent files below it. The name of the folder did not match the name of the package.
A new file had no clear place.

## Decision

The repository is a set of shelves, kept by these rules.

1. **One subject for each shelf.** A folder holds one subject, and its name tells the subject. A folder with one
   item is not a shelf: the item goes to the shelf of its subject.
2. **The root.** `gemba/` is the board, one Python package with the same name as its import and its command.
   `ui/` is the source of the React pages. `tests/`, `docs/`, `deploy/` and `tools/` hold what their names tell.
   A file that a tool reads from the root stays at the root: `pyproject.toml`, `Dockerfile`,
   `docker-compose.yml`, `constraints.txt`, `ruff.toml`. The community files that GitHub reads are in `.github/`.
3. **The package has one shelf for each subject:** `work`, `accounts`, `agents`, `notices`, `measures`, `pages`
   and `vault`. A module imports another module by its full name, for example
   `from gemba.work.ledger import Ledger`, so that a reader sees the shelf.
4. **Tests mirror the code.** `tests/gemba/agents/` tests `gemba/agents/`. A test of more than one module goes to
   the shelf of its subject. TypeScript checks stay in `ui/`, where their tool looks.
5. **Data is not documentation.** A file that a program reads is filed with that program, not in `docs/`.
6. **One catalog.** `docs/README.md` holds one table, "Where things live", with one line for each shelf. A change
   that moves a shelf changes its line. A shelf gets no README for this purpose.
7. **About 25 entries.** About 25 entries in a folder is a soft limit: a reason to look for a missing shelf, never
   a check that fails. A folder stays flat where a sub-folder adds a place to look and no subject.
8. **A move changes each reader in the same change:** the links, the paths in code and tests, the package list
   in `pyproject.toml` and the baseline of the complexity check. A test fails when a shelf of the package is not
   in the package list, so that a wheel cannot lose a shelf silently.

Options that were not taken:

- Keep the flat folder and only rename it. That keeps 109 files in one place.
- One installable package for each shelf. The shelves are parts of one program and release together.

## Packages and owners

All shelves change place. No behaviour changes. The owner agreed.

## Compatibility

The import name changes from `gemba_main` to `gemba`, and the administrator command from `main-gemba-admin` to
`gemba-admin`. The version starts again at `0.1.0a1` for the public board. No release exists with the old names.
The work ledger schema does not change.

## Rollback

Revert the change. The data folder of a board does not depend on the layout.

## Acceptance checks

- All tests pass from the root with `pytest`.
- `tools/quality/check.py` reports no new violation with the moved baseline.
- The page build writes to `gemba/pages/dist`, and the Docker image builds and starts.
- `tests/gemba/test_packaging.py` passes: each shelf, template and bundle file is in the wheel.
