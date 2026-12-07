"""The board package installs on its own, and docs/compatibility.md matches the code."""

import ast
from contextlib import closing
import importlib.metadata
from pathlib import Path
import re
import sqlite3
import sys
import tomllib

from gemba.work.ledger import Ledger

REPO = Path(__file__).resolve().parents[2]
BOARD = REPO / "gemba"


def normalized(distribution):
    return re.sub(r"[-_.]+", "-", distribution).lower()


def test_the_board_imports_only_itself_the_standard_library_and_its_declared_dependencies():
    # The runtime files that the wheel installs. The files for an agent machine run outside the board.
    files = [p for p in BOARD.rglob("*.py") if "agent_host" not in p.parts]
    requirements = tomllib.loads((REPO / "pyproject.toml").read_text())["project"].get("dependencies", [])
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
                    top == "gemba"
                    or top in siblings
                    or top in sys.stdlib_module_names
                    or any(normalized(d) in declared for d in providers.get(top, []))
                ):
                    foreign.append(f"{path.relative_to(REPO)} imports {module}")

    assert foreign == []


def test_the_compatibility_matrix_lists_the_versions_in_the_code(tmp_path):
    version = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    Ledger(tmp_path / "board")
    with closing(sqlite3.connect(tmp_path / "board")) as db:
        ledger_schema = db.execute("PRAGMA user_version").fetchone()[0]

    assert f"| {version} | {ledger_schema} |" in (REPO / "docs/compatibility.md").read_text()


def test_the_board_wheel_ships_every_shelf_of_the_package():
    # A new folder of the package that the list in pyproject.toml does not name is left out of the wheel silently.
    packages = set(tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["setuptools"]["packages"])
    shelves = {".".join(p.parent.relative_to(REPO).parts) for p in BOARD.rglob("__init__.py")}
    assert shelves and shelves <= packages


def test_the_board_wheel_ships_every_template_file():
    # The board renders from the installed wheel. A template file left out of package-data passes
    # every test here, which run from the source tree, and breaks every page in production.
    globs = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]["gemba.pages.templates"]
    folder = BOARD / "pages/templates"
    templates = [p.relative_to(folder) for p in folder.iterdir() if p.is_file()]
    assert templates and [str(p) for p in templates if not any(p.match(g) for g in globs)] == []


def test_the_board_wheel_ships_the_page_bundle():
    # "npm run build" in ui/ makes gemba/pages/dist, and git does not hold it. The wheel build stops when a listed
    # package has no directory, so a wheel exists only with the bundle. A bundle file that no glob names would be
    # left out silently.
    setuptools = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["setuptools"]
    assert {"gemba.pages.dist", "gemba.pages.dist.assets"} <= set(setuptools["packages"])
    assert (BOARD / "pages/dist/index.html").is_file()
    for package, folder in (("gemba.pages.dist", BOARD / "pages/dist"), ("gemba.pages.dist.assets", BOARD / "pages/dist/assets")):
        files = [p for p in folder.iterdir() if p.is_file()]
        assert [p.name for p in files if not any(p.match(g) for g in setuptools["package-data"][package])] == []
