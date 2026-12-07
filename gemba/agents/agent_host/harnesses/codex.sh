# The harness of Codex (the program "codex"). gemba-session loads this file when it works with the tool.
# README.md in this folder tells what each function must do and print.

harness_title() { echo "Codex"; }

# The model and the effort when the board chose none.
harness_default() { echo "gpt-6.1-sol xhigh"; }

harness_needs_effort() { true; }

harness_takes_text() { true; }

# trust_for_codex: Codex asks "Do you trust this folder?" in a repository that it does not know, and a session would
# wait at that question. A -c flag for the trust does not stop the question (tested with codex-cli 0.172.0,
# 2026-11-28), so the trust goes into Codex's settings file, as Codex writes it itself.
trust_for_codex() {
  grep -qxF "[projects.\"$repo\"]" ~/.codex/config.toml \
    || printf '\n[projects."%s"]\ntrust_level = "trusted"\n' "$repo" >> ~/.codex/config.toml
}

harness_start() {
  local m=$1 e=$2 message=$3 resume=$4
  # Same Codex flags as the manual sessions: never stop for approval, write only the
  # worktree, this session's report folder and what a commit writes in the shared .git. No apps: Codex's GitHub
  # app posts around the gh wrapper's voice check, and "never" refuses its writes, so the session asked the owner (GF-6).
  # opencode (the free models for small tasks, common.md) fails at start when it cannot write its log and state.
  # Near a rate limit Codex asks to switch to a smaller model, and option 1 (switch) is the default. The next Enter
  # chose it: gf-10 ran on gpt-6-luna medium and gf-74 froze at the menu (2026-11-10). The notice key hides the menu.
  # Hooks run without the trust menu: after each update of a plugin, Codex asks a person to review the plugin's
  # hooks, and each session waited at that menu (found 2026-11-28, after the ponytail update of 2026-11-22). A
  # session must not wait for a person. The owner trusts the hooks of the plugins on the agent host by design.
  # The -c flags fix the model and effort, because a settings file can override them.
  trust_for_codex
  local g=$repo/.git
  local flags=(--sandbox workspace-write --ask-for-approval never -c features.apps=false --dangerously-bypass-hook-trust
    -c "model=$m" -c "model_reasoning_effort=$e" -c notice.hide_rate_limit_model_nudge=true
    -c sandbox_workspace_write.network_access=true
    -c 'mcp_servers.gemba.default_tools_approval_mode="approve"'
    -c "sandbox_workspace_write.writable_roots=[\"$g/objects\",\"$g/refs\",\"$g/logs\",\"$g/worktrees/$name\",\"$dir\",\"$HOME/.local/share/opencode\",\"$HOME/.local/state/opencode\",\"$HOME/.cache/opencode\"]")
  tmux new-session -d -s "$name" -c "$wt" -e "PATH=$PATH" codex ${resume:+resume --last} "${flags[@]}" "$message"
}

harness_activity() { echo "$2"; }

harness_signed_in() { signed_in_when_zero codex login status; }

harness_models() {
  python3 -IB - "$harnesses" <<'PY'
import json
import sys

sys.path.insert(0, sys.argv[1])
from shared import run

try:
    listed = json.loads(run(["codex", "debug", "models"])[1])["models"]
    models = [[model["slug"], level["effort"]] for model in listed if model.get("visibility") == "list"
              for level in model.get("supported_reasoning_levels", [])]
except (ValueError, KeyError, TypeError):
    models = []
print(json.dumps({"models": models}))
PY
}

harness_usage() {
  python3 -I - <<'PY'
import json
import subprocess
import threading
import time


def window(limit):
    return limit and {"used_percent": limit["usedPercent"], "window_minutes": limit["windowDurationMins"],
                      "resets_at": limit["resetsAt"]}


def codex():
    """Codex's app server reads the account's rate limits without a model turn: it uses nothing, and a reset or use
    on another computer shows at once. A session log only has them from the last turn a session here took."""
    try:
        server = subprocess.Popen(["codex", "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return None
    watchdog = threading.Timer(30, server.kill)  # a server that does not answer must not hold up the board's tick
    watchdog.start()
    try:
        for request in ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "gemba-session", "version": "1"}}},
                        {"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read"}):
            server.stdin.write(json.dumps({"jsonrpc": "2.0", **request}) + "\n")
        server.stdin.flush()  # stdin stays open: the server stops without answering when it closes
        for line in server.stdout:
            answer = json.loads(line)
            if answer.get("id") == 2:
                limits = answer["result"]["rateLimits"]
                return {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "primary": window(limits.get("primary")), "secondary": window(limits.get("secondary"))}
    except (OSError, ValueError, KeyError, TypeError):  # no reading this time; the board keeps the last one
        pass
    finally:
        watchdog.cancel()
        server.kill()
        server.wait()
    return None


print(json.dumps(codex()))
PY
}

harness_tokens() {
  python3 -IB - "$harnesses" <<'PY'
import json
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from shared import add, entries, recent

# Codex writes the running total of a session after each turn, and writes it again when nothing was used. So each
# event counts the rise of the total. A continued session starts its log with the total of the earlier log, so the
# first event of a log counts only its last turn.
days = {}
for path in recent(Path.home() / ".codex" / "sessions", "*/*/*/rollout-*.jsonl"):
    before = None
    for entry in entries(path):
        try:
            if entry["payload"]["type"] != "token_count":
                continue
            info = entry["payload"]["info"]
            total = info["total_token_usage"]
            total = total["input_tokens"] - total["cached_input_tokens"] + total["output_tokens"]
            last = info["last_token_usage"]
            last = last["input_tokens"] - last["cached_input_tokens"] + last["output_tokens"]
            add(days, entry["timestamp"], last if before is None else max(total - before, 0))
            before = total
        except (KeyError, TypeError):
            continue
print(json.dumps(days))
PY
}

harness_update() { "$here/with-timeout" 240 codex update; }

# codex mcp get ends with 0 when Codex has an MCP server of this name.
harness_plugin_installed() {
  if "$here/with-timeout" 30 codex mcp get gemba > /dev/null 2>&1; then echo true; else echo false; fi
}

# Codex writes the server to ~/.codex/config.toml, for each folder that this user works in.
harness_install_plugin() { codex mcp add gemba -- python3 "$here/gemba_plugin.py"; }
