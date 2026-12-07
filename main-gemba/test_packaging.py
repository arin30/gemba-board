"""The board package installs on its own, and docs/compatibility.md matches the code."""

import ast
from contextlib import closing
import importlib.metadata
from pathlib import Path
import re
import sqlite3
import sys
import tomllib

from gemba_main.ledger import Ledger

REPO = Path(__file__).resolve().parent.parent


def normalized(distribution):
    return re.sub(r"[-_.]+", "-", distribution).lower()


def test_the_board_imports_only_itself_the_standard_library_and_its_declared_dependencies():
    # The runtime files that the wheel installs. The test modules sit beside them and are left out, as is setup.py,
    # which only builds the wheel.
    board = REPO / "main-gemba"
    files = [p for p in board.glob("*.py") if not p.name.startswith("test_") and p.name not in ("setup.py", "conftest.py")]
    requirements = tomllib.loads((board / "pyproject.toml").read_text())["project"].get("dependencies", [])
    declared = {normalized(re.match(r"[A-Za-z0-9_.-]+", r).group()) for r in requirements}
    providers = importlib.metadata.packages_distributions()
    # A bare sibling import (`import fence` when a module runs as a script) stays inside the package.
    siblings = {path.stem for path in files}

    foreign = []
    for path in files:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = [node.module]
            else:
                continue
            for module in modules:
                top = module.split(".")[0]
                if not (
                    top == "gemba_main"
                    or top in siblings
                    or top in sys.stdlib_module_names
                    or any(normalized(d) in declared for d in providers.get(top, []))
                ):
                    foreign.append(f"{path.relative_to(REPO)} imports {module}")

    assert foreign == []


def test_the_compatibility_matrix_lists_the_versions_in_the_code(tmp_path):
    version = tomllib.loads((REPO / "main-gemba/pyproject.toml").read_text())["project"]["version"]
    Ledger(tmp_path / "board")
    with closing(sqlite3.connect(tmp_path / "board")) as db:
        ledger_schema = db.execute("PRAGMA user_version").fetchone()[0]

    assert f"| {version} | {ledger_schema} |" in (REPO / "docs/compatibility.md").read_text()


def test_the_board_wheel_ships_every_template_file():
    # The board renders from the installed wheel. A template file left out of package-data passes
    # every test here, which run from the source tree, and breaks every page in production.
    board = REPO / "main-gemba"
    globs = tomllib.loads((board / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["gemba_main.templates"]
    templates = [p.relative_to(board / "templates") for p in (board / "templates").iterdir() if p.is_file()]
    assert [str(p) for p in templates if not any(p.match(g) for g in globs)] == []


def test_the_board_wheel_ships_the_page_bundle():
    # "npm run build" makes ui/dist, and git does not hold it. The wheel build stops when a listed package has no
    # directory, so a wheel exists only with the bundle. A bundle file that no glob names would be left out silently.
    board = REPO / "main-gemba"
    setuptools = tomllib.loads((board / "pyproject.toml").read_text())["tool"]["setuptools"]
    assert {"gemba_main.ui.dist", "gemba_main.ui.dist.assets"} <= set(setuptools["packages"])
    assert (board / "ui/dist/index.html").is_file()
    for package, folder in (("gemba_main.ui.dist", board / "ui/dist"), ("gemba_main.ui.dist.assets", board / "ui/dist/assets")):
        files = [p for p in folder.iterdir() if p.is_file()]
        assert [p.name for p in files if not any(p.match(g) for g in setuptools["package-data"][package])] == []
