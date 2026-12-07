# Harnesses

A harness is a coding agent program that the board starts, such as Claude Code. The code of the board calls a harness
a "tool".

Each harness has one file in this folder: `<tool>.sh`. The session script `../gemba-session` loads the file of the
tool that it works with. The list of tools is the list of the `.sh` files in this folder. No other list exists.

`shared.py` holds the Python helpers that more than one harness uses. It is not a harness.

## How to add a harness

1. Find the name of the program, for example `mytool`. This name is the name of the tool.
   Use only small letters, digits, `-` and `_`. Start with a letter.
2. Copy `codex.sh` to `mytool.sh`.
3. Change each function in the new file. The table below tells what each function must do.
4. Do not change `gemba-session` or the board. They find the new file.
5. Run `bash -n mytool.sh`.
6. Test the harness. See "How to test".

The program must accept `mytool --version`. The script prints the first line of the answer as the version.

## The functions

Each harness file defines all of these functions. A function prints to the standard output.

| Function | What it must do |
| --- | --- |
| `harness_title` | Print the name of the tool for people, for example `Claude Code`. |
| `harness_default` | Print the model and the effort that a session uses when the board chose none: `<model> <effort>`. Print only the model when it has no effort. |
| `harness_needs_effort` | Return 0 when each model must have an effort. Return 1 when a model can have no effort. Print nothing. |
| `harness_takes_text` | Return 0 when a running session accepts typed text. Return 1 when it does not. The script then stops the session and starts it again with the message. Print nothing. |
| `harness_start <model> <effort> <message> <resume>` | Start the tool in a new tmux session. See "How to start a session". |
| `harness_activity <session> <time>` | Print the time when the session last worked, in seconds since 1970. `<time>` is the last window activity that tmux saw. Print `<time>` when that is correct for the tool. |
| `harness_signed_in` | Print `true` or `false`. Print `null` when the tool cannot tell, or when its command gives no answer. |
| `harness_models` | Print a JSON object with `"models"`: the list of the `[model, effort]` pairs that `harness_start` accepts. Use `""` for no effort. See "More keys of harness_models". |
| `harness_usage` | Print the plan usage as JSON. See "The forms of a usage reading". Print `null` when the tool has no reading. |
| `harness_tokens` | Print the tokens of each of the last 14 days (UTC) as JSON: `{"2026-11-29": 1200}`. Print `null` when the tool keeps no record. |
| `harness_update` | Run the update command of the tool. Return its exit code. |
| `harness_plugin_installed` | Print `true` when the report plugin is registered in the tool. Print `false` when it is not. Print `null` when the tool cannot tell. |
| `harness_install_plugin` | Register the report plugin in the configuration of the tool, for this user. See "The report plugin". |

When a tool cannot do an action, the function must tell that:

- `harness_signed_in`, `harness_usage`, `harness_tokens` and `harness_plugin_installed` print `null`.
- `harness_update` and `harness_install_plugin` print `not supported` to the error output and return 6.

## What the script gives to a harness

The script sets these variables before it calls a function:

- `here`: the folder of the script. The report plugin is `$here/gemba_plugin.py`.
- `harnesses`: this folder.

For `harness_start` it also sets these variables:

- `name`: the name of the session, for example `gf-7`.
- `wt`: the folder where the session works.
- `dir`: the folder of the files of the session.
- `repo`: the checkout of the repository.

A harness can use these helpers:

- `signed_in_when_zero <command>...` prints the answer for `harness_signed_in` from the exit code of a command.
- `"$here/with-timeout" <seconds> <command>...` stops a command that runs too long. Use it, because macOS has no
  `timeout` command.

Write commands that run on Linux and on macOS.

## How to start a session

`harness_start` gets the model, the effort, the first message, and `resume`. `resume` is empty for a new session. It
is not empty when the session must continue its last conversation.

1. Start the tool with `tmux new-session -d -s "$name" -c "$wt" -e "PATH=$PATH" <command>`.
2. Give the tool the model, the effort and the message.
3. Set the flags that stop each question of the tool. A session must not wait for a person.
4. When the tool can end at once with a message, write its output to a file. Set `start_log` to the path of that
   file. The script then shows the last line to the owner.

Do not check that the session runs. The script does that.

## More keys of harness_models

`harness_models` can print more keys than `"models"`. The script puts each key in the report of the tool. The board
reads this key:

- `"allowances"`: the dollars of use that the plan gives each model for a month: `{"<model>": 15}`. Use it only when
  the plan has an allowance for each model.

## The forms of a usage reading

The board accepts two forms. Use the first form for a new harness.

1. Named windows. `at` is the time of the reading in seconds since 1970. Each window is optional.

   ```json
   {"at": 1794590000, "five_hour": {"used_percentage": 42, "resets_at": 1794600000},
    "seven_day": {"used_percentage": 10, "resets_at": 1795000000},
    "month": {"used_percentage": 5, "resets_at": 1796000000}}
   ```

2. The form of Codex. `at` is the time as ISO text. Each window tells its length in minutes.

   ```json
   {"at": "2026-11-08T10:21:34Z", "primary": {"used_percent": 86, "window_minutes": 300, "resets_at": 1794590354},
    "secondary": null}
   ```

## The report plugin

The report plugin is `../gemba_plugin.py`. It is an MCP server (Model Context Protocol) that runs on standard input
and output. A session reports to the board with its tool `report`.

`gemba-session install-plugin <tool>` registers the plugin. The script first calls `harness_plugin_installed`. When
the answer is `true`, the script changes nothing. If not, the script calls `harness_install_plugin`.

`harness_install_plugin` must register a server with the name `gemba` and the command
`python3 "$here/gemba_plugin.py"`. Use the command of the tool that adds an MCP server. Read the help of the tool to
find it. Do not guess the form of a configuration file.

## How to test

You do not need the real program for these tests. The tests in `../../test_autopilot.py` use stand-in programs.

1. Run `bash -n mytool.sh`.
2. Run `./gemba-session tools` in the folder `agent_host`. Make sure that the answer has your tool.
3. Run `./gemba-session install-plugin mytool`. Run it again. Make sure that the second call changes nothing.
4. Run the tests: `.venv/bin/python -m pytest -q tests/gemba/agents/test_autopilot.py` in the folder of the repository.
5. Start one real session from the board on a test repository.

## Rules of the board for single tools

Some rules for a tool are the policy of an owner and not facts of the tool. They are not in this folder. They are in
`../../autopilot.py`, in the block "The rules of the first owner for single tools". A new tool needs no line there.
