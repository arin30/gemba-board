# The harness of OpenCode (the program "opencode"). gemba-session loads this file when it works with the tool.
# README.md in this folder tells what each function must do and print.
# A session runs only the models of the paid plan, OpenCode Go. The free models are for small tasks only (the owner,
# 2026-11-10), so the board chooses none of them.

harness_title() { echo "OpenCode"; }

# The model when the board chose none: DeepSeek V4.1 Flash of the paid OpenCode Go plan, with no effort (the owner,
# 2026-11-27). It is a small model, so the board gives it small builds only: autopilot.py, USUAL_WORK.
harness_default() { echo "deepseek-v4.1-flash"; }

# A model of OpenCode can have no effort.
harness_needs_effort() { false; }

# opencode run takes no text while it works. gemba-session ends the run and continues its conversation.
harness_takes_text() { false; }

harness_start() {
  local m=$1 e=$2 message=$3 resume=$4
  # opencode run works on one message and ends when its work is done: it has no screen that takes a message later.
  # All worktrees of a repository share one list of conversations, so a restart finds its conversation by the
  # title, which is the session name. --auto: a session never asks, like agy. The run prints why it ended at once,
  # a refused model say, and its pane closes with it, so a log keeps what it printed. OpenCode names the effort of
  # a model a variant and takes it after the model: opencode-go/glm-5.3#high.
  # shortcut: a run that hangs is not seen (see harness_activity); the 4 hours end it, and the board then starts it again.
  local conversation=
  [[ -z "$resume" ]] || conversation=$(cd "$wt" && opencode session list 2>/dev/null |
    awk -F'\t' -v title="$name" '$2 == title {print $1; exit}')
  tmux new-session -d -s "$name" -c "$wt" -e "PATH=$PATH" bash -c '"$1" 14400 opencode run "${@:2}" 2>&1 | tee "$0"' \
    "$dir/screen.log" "$here/with-timeout" --auto --model "opencode-go/$m${e:+#$e}" --title "$name" ${conversation:+--session "$conversation"} "$message"
  start_log=$dir/screen.log
}

# An opencode run prints nothing while one long command runs, so a quiet screen does not show that it waits.
harness_activity() { date +%s; }

# OpenCode lists its stored sign-ins and ends with 0 with none too, so its output is read.
harness_signed_in() {
  local listed code=0
  listed=$("$here/with-timeout" 30 opencode auth list 2>/dev/null) || code=$?
  if [[ $code == 124 ]]; then echo null; elif [[ $code == 0 && "$listed" == *stored* ]]; then echo true; else echo false; fi
}

harness_models() {
  python3 -IB - "$harnesses" <<'PY'
import json
import sys

sys.path.insert(0, sys.argv[1])
from shared import run

# The public list of the models of the OpenCode Go plan. It needs no key.
GO_MODELS = "https://opencode.ai/inference/go/v1/models"


def go_allowances():
    """The dollars of use that the OpenCode Go plan gives each model for a month, by the name of the model. A model
    with a small allowance uses up the plan fast, so the board counts its cost for this allowance. {} when the
    list does not arrive."""
    # shortcut: this is the allowance of the 10 dollar plan. A larger plan gives more, so the board is then only
    # more careful than necessary. Read the allowance of the plan in use when OpenCode tells which plan that is.
    try:
        listed = json.loads(run(["curl", "--silent", "--fail", "--max-time", "20", GO_MODELS])[1])["data"]
        return {model["id"]: model["go"]["monthly_usage"]["go"] for model in listed
                if isinstance(model.get("go"), dict) and isinstance(model["go"].get("monthly_usage"), dict)}
    except (ValueError, KeyError, TypeError):
        return {}


# OpenCode's server lists each model with its variants, which are the efforts of the model. A model also runs with no
# variant.
try:
    listed = json.loads(run(["opencode", "api", "model.list"])[1])["data"]
    models = [[model["modelID"], effort] for model in listed
              if model["providerID"] == "opencode-go" and "free" not in model["modelID"]
              for effort in ["", *(variant["id"] for variant in model.get("variants", []))]]
except (ValueError, KeyError, TypeError):
    models = []
# The board must know the allowance of each model that it can choose: an expensive model uses up the plan in a few
# requests. A model with no allowance is not reported. With no model, the board runs the usual small model of
# OpenCode for small work only.
allowances = go_allowances()
models = [pair for pair in models if pair[0] in allowances]
print(json.dumps({"models": models, "allowances": {model: allowances[model] for model, _ in models}}))
PY
}

harness_usage() {
  python3 -I - <<'PY'
import calendar
import json
import subprocess
import time

# The public list of the models of the OpenCode Go plan, with their prices and allowances. It needs no key.
GO_MODELS = "https://opencode.ai/inference/go/v1/models"
# The usage service of the OpenCode Go plan. It needs the key that OpenCode is signed in with.
GO_USAGE = "https://opencode.ai/inference/go/v1/usage"


def printed_json(*command):
    """The JSON that the command prints."""
    return json.loads(subprocess.run(command, capture_output=True, text=True, timeout=30).stdout)


def opencode():
    """How much of the OpenCode Go plan is used: the last 5 hours, the week and the month. The usage service of the
    plan tells it. When the service gives no answer, the script counts the use: see opencode_counted."""
    for reading in (opencode_told, opencode_counted):
        try:
            return reading()
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, IndexError):
            pass
    return None


def opencode_told():
    """The use of the OpenCode Go plan, as the usage service of the plan tells it. The service sees the use of the
    plan on each computer. It needs the key that OpenCode is signed in with: the script takes the
    key from OpenCode and sends it only to this service."""
    credentials = printed_json("opencode", "auth", "export", "opencode")
    key = [c["value"]["key"] for c in credentials if c["active"] and c["value"]["type"] == "key"][0]
    # curl reads the key from its standard input, so that the list of processes does not show the key.
    told = subprocess.run(["curl", "--silent", "--fail", "--max-time", "20", "--config", "-", GO_USAGE],
                          input=f'header = "Authorization: Bearer {key}"\n', capture_output=True, text=True, timeout=30)
    usage = json.loads(told.stdout)["usage"]

    def window(name):
        resets = calendar.timegm(time.strptime(usage[name]["resetsAt"][:19], "%Y-%m-%dT%H:%M:%S"))
        return {"used_percentage": usage[name]["percent"], "resets_at": resets}

    return {"at": time.time(), "five_hour": window("rolling"), "seven_day": window("weekly"), "month": window("monthly")}


def opencode_counted():
    """The use of the OpenCode Go plan, counted from the tokens that OpenCode recorded on this computer.

    The plan gives each model an allowance for a month, in dollars. It counts the tokens of a model at the public
    prices of the model: 1.50 dollars of a model with an allowance of 15 dollars is 10 percent of the month. A week
    has half of the month and starts on Monday (UTC).

    The count has no 5 hours: the records are for whole days. It does not see the use of the plan on another
    computer. The month of the plan starts on a day that only the account knows, so the count is for the last 30
    days: this is not less than the real month."""
    # shortcut: the prices are the usual ones and the allowance is that of the 10 dollar plan. A price that is
    # higher at some hours or for a long conversation is not counted. The count is only for the time when the usage
    # service gives no answer.
    now = time.time()
    midnight = now - now % 86400
    weekday = time.gmtime(now).tm_wday  # Monday is 0
    # The records first: with no OpenCode on this computer, the script asks nothing from the network.
    week = printed_json("opencode", "stats", "--json", "--days", str(weekday + 1))["models"]  # today is one of the days
    month = printed_json("opencode", "stats", "--json", "--days", "30")["models"]
    listed = printed_json("curl", "--silent", "--fail", "--max-time", "20", GO_MODELS)["data"]
    plan = {model["id"]: model for model in listed if (model.get("go") or {}).get("monthly_usage")}

    def month_used(records):
        """The percent of the month that these records of the models used."""
        used = 0
        for record in records:
            model = plan.get(record["model"]["id"])
            if record["model"]["providerID"] != "opencode-go" or model is None:
                continue  # a free model does not use the plan
            tokens, price = record["tokens"], model["cost"]["text"]
            cache = price["input"].get("cache", {})
            write = cache.get("write", price["input"]["price"])
            if isinstance(write, dict):  # one price for each time that the cache keeps the text: the highest counts
                write = max(write.values())
            dollars = (tokens["input"] * price["input"]["price"]
                       + (tokens["output"] + tokens["reasoning"]) * price["output"]["price"]
                       + tokens["cache"]["read"] * cache.get("read", price["input"]["price"])
                       + tokens["cache"]["write"] * write) / 1_000_000
            used += 100 * dollars / model["go"]["monthly_usage"]["go"]
        return min(used, 100)

    return {"at": now,
            "seven_day": {"used_percentage": min(2 * month_used(week), 100), "resets_at": midnight + (7 - weekday) * 86400},
            "month": {"used_percentage": month_used(month), "resets_at": midnight + 86400}}


print(json.dumps(opencode()))
PY
}

harness_tokens() {
  python3 -IB - "$harnesses" <<'PY'
import json
import subprocess
import sys
import time

sys.path.insert(0, sys.argv[1])
from shared import DAYS


def opencode():
    """opencode stats counts all its conversations on this computer for the last n days, so a day is the
    difference of two answers. The start of its range is the first of those days."""
    days = {}
    before = 0
    for n in range(1, DAYS + 1):
        try:
            stats = json.loads(subprocess.run(["opencode", "stats", "--json", "--days", str(n)], capture_output=True,
                                              text=True, timeout=30).stdout)
            used = stats["tokens"]
            total = used["input"] + used["output"] + used["reasoning"] + used["cache"]["write"]
            day = time.strftime("%Y-%m-%d", time.gmtime(stats["range"]["from"] / 1000))
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
            return None
        if total > before:
            days[day] = total - before
        before = total
    return days


print(json.dumps(opencode()))
PY
}

# The board keeps only the error output of a failed command, and OpenCode writes the cause to its normal output.
# gemba-session sends both to the error output.
harness_update() { "$here/with-timeout" 240 opencode upgrade; }

# opencode mcp add --global writes the server to the configuration file of this user, under "mcp", "servers"
# (seen with opencode 2.4.2). The file is read here, because opencode mcp list needs the service of OpenCode.
harness_plugin_installed() {
  python3 -Ic 'import json, sys
try:
    print(json.dumps("gemba" in json.load(open(sys.argv[1]))["mcp"]["servers"]))
except (OSError, ValueError, KeyError, TypeError):
    print("false")' "${XDG_CONFIG_HOME:-$HOME/.config}/opencode/opencode.json"
}

harness_install_plugin() { opencode mcp add --global gemba -- python3 "$here/gemba_plugin.py"; }
