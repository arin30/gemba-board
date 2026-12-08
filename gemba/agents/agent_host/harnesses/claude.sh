# The harness of Claude Code (the program "claude"). gemba-session loads this file when it works with the tool.
# README.md in this folder tells what each function must do and print.

harness_title() { echo "Claude Code"; }

# The model and the effort when the board chose none.
harness_default() { echo "opus high"; }

harness_needs_effort() { true; }

harness_takes_text() { true; }

# trust_for_claude: Claude asks "Do you trust this folder?" in a repository that it does not know, and a session would
# wait at that question. A worktree is trusted through its repository.
trust_for_claude() {
  python3 -I - "$repo" <<'PY'
import json
import os
import sys

path = os.path.expanduser("~/.claude.json")
# A new installation of Claude Code can have no settings file yet.
settings = json.load(open(path)) if os.path.exists(path) else {}
project = settings.setdefault("projects", {}).setdefault(sys.argv[1], {})
if not project.get("hasTrustDialogAccepted"):
    project["hasTrustDialogAccepted"] = True
    with open(path + ".new", "w") as new:
        json.dump(settings, new, indent=2)
    os.chmod(path + ".new", os.stat(path).st_mode if os.path.exists(path) else 0o600)
    os.replace(path + ".new", path)
PY
}

harness_start() {
  local m=$1 e=$2 message=$3 resume=$4
  trust_for_claude
  [[ "$m" != opus ]] || m='opus[1m]'  # Opus with its long context
  # The launch flags fix the model and effort, because a settings file can override them: a modelSettings entry for
  # Opus 5.5 kept Claude at xhigh while the top-level effortLevel said high (2026-11-10).
  tmux new-session -d -s "$name" -c "$wt" -e "PATH=$PATH" claude ${resume:+--continue} --permission-mode auto \
    --model "$m" --effort "$e" "$message"
}

harness_activity() { echo "$2"; }

harness_signed_in() { signed_in_when_zero claude auth status; }

harness_models() {
  python3 -IB - "$harnesses" <<'PY'
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

sys.path.insert(0, sys.argv[1])
from shared import EFFORTS


def claude_at_limit():
    """The Claude model families at their own weekly limit, such as {"fable"}. Claude Code shows each limit on its
    /usage screen, and it has no command that prints them. So a hidden Claude Code session opens the screen in tmux.
    The screen uses no tokens. set() when the screen does not come: the board then sees the limit on the screen of
    the first session that reaches it."""
    name = f"gemba-usage-{os.getpid()}"

    def screen():
        return subprocess.run(["tmux", "capture-pane", "-p", "-J", "-t", f"={name}:"],
                              capture_output=True, text=True).stdout

    if subprocess.run(["tmux", "new-session", "-d", "-s", name, "-x", "120", "-y", "60", "-c", str(Path.home()),
                       "claude", "--model", "haiku", "--setting-sources", "", "--strict-mcp-config"]).returncode != 0:
        return set()
    try:
        for _ in range(20):  # Claude Code starts in a few seconds
            time.sleep(1)
            if "❯" in screen():
                break
        subprocess.run(["tmux", "send-keys", "-t", f"={name}:", "/usage"])
        time.sleep(1)
        subprocess.run(["tmux", "send-keys", "-t", f"={name}:", "Enter"])
        for _ in range(10):  # the screen asks the usage service of the account
            time.sleep(1)
            shown = screen()
            if "Current week" in shown:
                break
    finally:
        subprocess.run(["tmux", "kill-session", "-t", f"={name}:"], capture_output=True)
    # "Current week (Fable)", then a bar line that ends with "100% used". "(all models)" is the limit of the account.
    return {family.lower() for family, used in re.findall(r"Current week \((\w+)\)\s*\n[^\n]*?(\d+)% used", shown)
            if int(used) >= 100}


# Claude Code has no command that lists its models. It takes the name of a family and runs the newest model of that
# family. A family at its own limit is not reported, so the board chooses the next model at once.
at_limit = claude_at_limit()
print(json.dumps({"models": [[model, effort] for model in ("fable", "opus", "sonnet", "haiku") if model not in at_limit
                             for effort in EFFORTS]}))
PY
}

harness_usage() {
  python3 -I - <<'PY'
import json
import subprocess
import time
from pathlib import Path

CLAUDE_USAGE = Path.home() / ".gemba" / "claude-usage.json"


def claude():
    """The status line of each Claude session saves the account's usage in CLAUDE_USAGE (gemba-statusline). When no
    session saved it for 15 minutes, a short Haiku turn reads it again and saves it in the same shape. Otherwise an
    old reading stays: after a re-login to a new account, the old account's 93% held Claude for days (2026-11-10).
    The turn loads none of the user's settings, hooks or MCP servers. Claude Code's rate_limit_event gives each
    window's utilization as a fraction; the status line shows it as a percent, rounded to 0.1."""
    try:
        saved = json.loads(CLAUDE_USAGE.read_text())
        if time.time() - saved["at"] < 15 * 60:
            return saved
    except (OSError, ValueError, KeyError, TypeError):
        saved = None
    try:
        lines = subprocess.run(["claude", "-p", "ok", "--model", "haiku", "--setting-sources", "", "--strict-mcp-config",
                                "--no-session-persistence", "--max-turns", "1", "--output-format", "stream-json",
                                "--verbose"], capture_output=True, text=True, timeout=60, cwd="/tmp").stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return saved
    windows = {}
    for line in lines:
        try:
            event = json.loads(line)
            if event["type"] == "rate_limit_event":
                for name, reading in event["rate_limit_info"]["unifiedWindows"].items():
                    if name in ("five_hour", "seven_day"):
                        windows[name] = {"used_percentage": min(round(reading["utilization"] * 1000) / 10, 100),
                                         "resets_at": reading["resetsAt"]}
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    if not windows:
        return saved  # no reading this time; the board keeps the last one
    report = {"at": time.time(), "session": "usage probe", **windows}
    part = CLAUDE_USAGE.with_name(f"{CLAUDE_USAGE.name}.probe")
    CLAUDE_USAGE.parent.mkdir(exist_ok=True)
    part.write_text(json.dumps(report))
    part.replace(CLAUDE_USAGE)
    return report


print(json.dumps(claude()))
PY
}

harness_tokens() {
  python3 -IB - "$harnesses" <<'PY'
import json
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from shared import add, entries, recent

# Claude Code writes an answer of the model to the session's log each time the answer grows, so the last line of an
# answer has its full count.
answers = {}
for path in recent(Path.home() / ".claude" / "projects", "**/*.jsonl"):
    for entry in entries(path):
        try:
            message = entry["message"]
            used = message["usage"]
            answers[message["id"], entry.get("requestId")] = (
                entry["timestamp"],
                used["input_tokens"] + used.get("cache_creation_input_tokens", 0) + used["output_tokens"])
        except (KeyError, TypeError):
            continue
days = {}
for moment, tokens in answers.values():
    add(days, moment, tokens)
print(json.dumps(days))
PY
}

harness_update() { "$here/with-timeout" 240 claude update; }

# claude mcp get ends with 0 when Claude Code has an MCP server of this name.
harness_plugin_installed() {
  if "$here/with-timeout" 30 claude mcp get gemba > /dev/null 2>&1; then echo true; else echo false; fi
}

# --scope user: for each folder that this user works in.
harness_install_plugin() { claude mcp add --scope user gemba -- python3 "$here/gemba_plugin.py"; }
