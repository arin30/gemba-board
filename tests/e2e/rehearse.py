"""The rehearsal, as it runs inside its container (tests/e2e/run.sh starts it; docs/rehearsal.md).

It makes a local repository, starts `gemba serve`, makes the first account on the set-up page, captures one request,
turns the autopilot on, and waits until the item is done and the commit of the build is in the work branch. A good
run leaves no open alert of the factory.
It prints PASS or FAIL. For FAIL it also prints the state of the board.
"""
from datetime import date, timedelta
from http.cookiejar import CookieJar
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ORIGIN = "http://localhost:8080"
REPOSITORY, BRANCH = "example/project", "main"
BARE = Path.home() / "gemba-forge" / f"{REPOSITORY}.git"
BOARD_LOG = Path("/tmp/board.log")
MINUTES = 20  # the autopilot works one time each minute, and the item needs about seven of its steps
browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def run(*command, **more):
    return subprocess.run(command, capture_output=True, text=True, **more)


def make_repository():
    """The bare repository that the stand-in forge serves (local.sh), with one commit in its work branch."""
    run("git", "config", "--global", "user.name", "Rehearsal", check=True)
    run("git", "config", "--global", "user.email", "rehearsal@example.invalid", check=True)
    run("git", "init", "-q", "--bare", "-b", BRANCH, str(BARE), check=True)
    first = Path("/tmp/first")
    run("git", "init", "-q", "-b", BRANCH, str(first), check=True)
    (first / "README.md").write_text("The repository of the rehearsal.\n")
    run("git", "add", "README.md", cwd=first, check=True)
    run("git", "commit", "-q", "-m", "docs: start the repository", cwd=first, check=True)
    run("git", "push", "-q", str(BARE), BRANCH, cwd=first, check=True)


def get(path):
    with browser.open(ORIGIN + path, timeout=30) as response:
        return response.read().decode()


def post(path, **fields):
    """Send a form as a browser does. Returns the address of the page that the board shows after it."""
    request = urllib.request.Request(ORIGIN + path, urllib.parse.urlencode(fields).encode(), {"Origin": ORIGIN})
    with browser.open(request, timeout=60) as response:
        return response.url


def wait_for_board():
    for _ in range(60):
        try:
            get("/healthz")
            return
        except OSError:
            time.sleep(1)
    raise RuntimeError("the board did not start in 60 seconds")


def capture_and_start():
    """The steps of the owner in the browser. Returns the number of the captured item."""
    post("/setup", code=Path("/data/setup-code").read_text().strip(), name="owner",
         password="a password for the rehearsal", repository=REPOSITORY, branch=BRANCH)
    csrf = json.loads(get("/api/shell"))["csrf"]
    today = date.today()
    page = post("/work", csrf=csrf, key="rehearsal-capture", kind="request", title="Add the rehearsal file",
                detail="Add the file rehearsal.txt to the repository.",
                start=today.isoformat(), target=(today + timedelta(days=7)).isoformat())
    post("/operations/autopilot", csrf=csrf, key="rehearsal-autopilot", enabled="on", max_sessions="2")
    return int(page.rsplit("/", 1)[1])


def merged():
    """Whether the commit of the build session is in the work branch of the bare repository."""
    log = run("git", "--git-dir", str(BARE), "log", "--format=%s", BRANCH).stdout
    file = run("git", "--git-dir", str(BARE), "show", f"{BRANCH}:rehearsal.txt")
    return "test(rehearsal): add the rehearsal file" in log.splitlines() and file.returncode == 0


def open_alerts():
    """The texts of the open alerts of the factory. A good run leaves none."""
    return [alert["text"] for alert in json.loads(get("/api/alerts"))["alerts"] if alert["closed"] is None]


def wait_for_merge(number):
    """Print each new place of the item. Returns True when the item is done, its commit is merged and no alert is open."""
    where = None
    for _ in range(MINUTES * 6):
        item = json.loads(get(f"/api/work/{number}"))
        if item["where"] != where:
            where = item["where"]
            print(f"GF-{number}: {where}", flush=True)
        if item["stage"] == 4:
            return merged() and not open_alerts()
        time.sleep(10)
    return False


def print_board_state(number):
    for path in (f"/api/work/{number}", "/api/agents", "/api/alerts"):
        try:
            print(f"--- {path}\n{get(path)[:6000]}")
        except OSError as problem:
            print(f"--- {path}: {problem}")
    print("--- the tmux sessions\n" + run("tmux", "list-sessions").stdout)
    for report in sorted((Path.home() / "gemba-sessions").glob("*/report.json")):
        print(f"--- {report}\n{report.read_text()[:2000]}")
    print("--- the work branch\n" + run("git", "--git-dir", str(BARE), "log", "--oneline", "--all", "--graph").stdout)
    print("--- the last lines of the board\n" + BOARD_LOG.read_text()[-6000:])


def main():
    make_repository()
    with BOARD_LOG.open("w") as log:
        board = subprocess.Popen(["gemba", "serve"], stdout=log, stderr=subprocess.STDOUT)
    number = 0
    try:
        wait_for_board()
        number = capture_and_start()
        passed = wait_for_merge(number)
    except (OSError, RuntimeError, ValueError, KeyError) as problem:
        print(f"The rehearsal stopped: {type(problem).__name__}: {problem}")
        if isinstance(problem, urllib.error.HTTPError):
            print(problem.read().decode()[:2000])
        passed = False
    if not passed:
        print_board_state(number)
    board.terminate()
    print("PASS: the item is done, its commit is in the work branch and no alert is open." if passed
          else f"FAIL: the item did not merge in {MINUTES} minutes, an alert is open, or the rehearsal stopped before.")
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
