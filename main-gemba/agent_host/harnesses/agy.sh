# The harness of Antigravity (the program "agy"). gemba-session loads this file when it works with the tool.
# README.md in this folder tells what each function must do and print.

harness_title() { echo "Antigravity"; }

# The model and the effort when the board chose none.
harness_default() { echo "gemini-4-argon high"; }

# A model of Antigravity can have no effort.
harness_needs_effort() { false; }

harness_takes_text() { true; }

harness_start() {
  local m=$1 e=$2 message=$3 resume=$4
  # agy's auto mode still asks before a plain pwd, and its --sandbox makes .git read-only, so a session never asks,
  # like Codex. The worktree is trusted for this session only. --continue takes the newest conversation of this
  # folder, and each session has its own worktree.
  tmux new-session -d -s "$name" -c "$wt" -e "PATH=$PATH" agy ${resume:+--continue} --dangerously-skip-permissions \
    --settings "{\"trustedWorkspaces\": [\"$wt\"]}" --model "$m${e:+-$e}" -i "$message"
}

# When the session's screen last changed, as seen at the board's minute reads. agy redraws its screen every second
# even while it waits, so tmux's window activity cannot show that it waits. Its screen is still while a long command
# runs, so a screen that shows a running command ("  ● [19:24:21] make test running", and "1 task(s)" on the status
# line) counts as a change.
harness_activity() {
  local screen file=~/gemba-sessions/$1/screen
  screen=$(tmux capture-pane -p -t "=$1:" 2>/dev/null || true)
  if grep -Eq '^ *● .* running *$|[0-9]+ task\(s\)' <<< "$screen" || [[ ! -f "$file" ]] || [[ "$(head -n 1 "$file")" != "$(cksum <<< "$screen")" ]]; then
    printf '%s\n%s\n' "$(cksum <<< "$screen")" "$(date +%s)" > "$file"
  fi
  tail -n 1 "$file"
}

# Antigravity has no command that tells if it is signed in.
harness_signed_in() { echo null; }

harness_models() {
  python3 -IB - "$harnesses" <<'PY'
import json
import sys

sys.path.insert(0, sys.argv[1])
from shared import EFFORTS, run

# Each line is "<id><tab><name>", and the effort is the end of the id: gemini-4-neon-high.
pairs = []
for line in run(["agy", "models"])[1].splitlines():
    name, tab, _ = line.partition("\t")
    model, _, effort = name.strip().rpartition("-")
    if tab and name.strip():
        pairs.append([model, effort] if model and effort in EFFORTS else [name.strip(), ""])
print(json.dumps({"models": pairs}))
PY
}

harness_usage() {
  python3 -I - <<'PY'
import calendar
import json
import subprocess
import time


def agy():
    """agy's /quota prints one line per limit: group or model, limit name, percent remaining, reset time (UTC). The
    factory runs Gemini 4 Argon, so each window takes the most used of the Gemini lines."""
    try:
        lines = subprocess.run(["agy", "-p", "/quota"], capture_output=True, text=True, timeout=30).stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return None
    report = {"at": time.time()}
    for line in lines:
        fields = line.split("\t")
        if len(fields) != 4 or not fields[0].startswith("Gemini") or not fields[2].endswith("%"):
            continue
        window = "five_hour" if "Five Hour" in fields[1] else "seven_day" if "Weekly" in fields[1] else None
        try:
            used = 100 - float(fields[2][:-1])
            resets = calendar.timegm(time.strptime(fields[3], "%Y-%m-%dT%H:%M:%SZ"))
        except ValueError:
            continue
        if window and used >= report.get(window, {}).get("used_percentage", -1):
            report[window] = {"used_percentage": used, "resets_at": resets}
    return report if len(report) > 1 else None


print(json.dumps(agy()))
PY
}

# Antigravity keeps no record of its tokens on this computer, so it has no count.
harness_tokens() { echo null; }

harness_update() { "$here/with-timeout" 240 agy update; }

# agy mcp add writes the server to ~/.gemini/config/mcp_config.json, under "mcpServers"
# (https://antigravity.google/docs/mcp, the part for the CLI).
harness_plugin_installed() {
  python3 -Ic 'import json, os
try:
    servers = json.load(open(os.path.expanduser("~/.gemini/config/mcp_config.json")))["mcpServers"]
    print(json.dumps("gemba" in servers))
except (OSError, ValueError, KeyError, TypeError):
    print("false")'
}

harness_install_plugin() { agy mcp add gemba python3 "$here/gemba_plugin.py"; }
