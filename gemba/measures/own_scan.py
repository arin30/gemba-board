"""The board's own measure of the code of a project. It needs no outside service and no key.

The agent machine sends the files of the work branch (gemba-session source). The board measures them with lizard,
which reads most programming languages. For each file it counts the lines of code and the cyclomatic complexity: the
number of paths through its functions that a test must cover. The page "Quality" shows the newest measure of a
project that has no scan service.

shortcut: lizard does not measure cognitive complexity (the effort to read). The page shows it only from a scan
service. Add a second tool here when users ask for it.
"""
import base64
import io
import json
from pathlib import Path
import tarfile
import tempfile

import lizard

SCHEMA = "CREATE TABLE IF NOT EXISTS code_scans(project TEXT PRIMARY KEY, report TEXT NOT NULL)"
# A function above this cyclomatic complexity counts as hard to test. It is the limit of the board's own code.
FUNCTION_LIMIT = 10
# The page shows this number of files at most (feeds._stored_files has the same limit).
MOST_FILES = 5000


def revision_of(archive):
    """The commit of the archive. The host of the repository names the one top folder <owner>-<name>-<commit>."""
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        return tar.next().name.split("/")[0].rsplit("-", 1)[-1]


def measure(archive, repository, branch, now):
    """Measure the files of the archive (the bytes of a .tar.gz). Returns the report in the shape that the page
    "Quality" reads from a scan service: the totals in "metrics" and one row for each file in "files"."""
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            tar.extractall(folder, filter="data")  # "data" refuses a path outside the folder and a special file
        top = next(Path(folder).iterdir())
        measured = sorted(lizard.analyze([str(top)]), key=lambda file: -file.CCN)
        functions = [function for file in measured for function in file.function_list]
        files = [{"path": str(Path(file.filename).relative_to(top)), "cyclomatic": file.CCN, "cognitive": None}
                 for file in measured[:MOST_FILES]]
    revision = top.name.rsplit("-", 1)[-1]
    return {"component": repository, "branch": branch, "analysis_at": now, "analysis_id": revision, "revision": revision,
            "metrics": {"ncloc": sum(file.nloc for file in measured), "complexity": sum(file.CCN for file in measured),
                        "functions": len(functions),
                        "complex_functions": sum(f.cyclomatic_complexity > FUNCTION_LIMIT for f in functions)},
            "unavailable_metrics": ["cognitive_complexity"], "files": files,
            # The board's own measure finds no problems and has no pass conditions.
            "findings": None, "new_findings": [], "open_issues": [], "quality_gate": None}


def latest(db, project):
    """The newest report of the project, or None."""
    db.execute(SCHEMA)
    row = db.execute("SELECT report FROM code_scans WHERE project=?", (project,)).fetchone()
    return json.loads(row["report"]) if row else None


def refresh(db, host, project, repository, branch, now):
    """Measure the work branch of the project when it has a new commit, and save the report."""
    archive = base64.b64decode(host.source(repository, branch))
    last = latest(db, project)
    if last and (last["component"], last["branch"], last["revision"]) == (repository, branch, revision_of(archive)):
        return
    report = measure(archive, repository, branch, now)
    with db:
        db.execute("INSERT INTO code_scans(project,report) VALUES(?,?) ON CONFLICT(project) DO UPDATE SET report=excluded.report",
                   (project, json.dumps(report)))
