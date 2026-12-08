"""The checks of the set-up page: each thing that the agents need, and the step that repairs a missing one.

The agent machine reports the facts (gemba-session check and gemba-session tools). This file makes the lines of the
page from them. A line is {"name", "ok", "fix", "plugin"}: `fix` is the step for the person, and `plugin` is the tool
whose report plugin the page can register with a button.
"""


def line(name, ok, fix, plugin=None):
    return {"name": name, "ok": bool(ok), "fix": "" if ok else fix, "plugin": None if ok else plugin}


def machine_lines(facts, repository, branch):
    """The programs and the repository. The lines of the repository stop at the first one that is not ready,
    because each later line depends on it."""
    forge = facts["forge"]
    lines = [
        line("git is installed", facts["git"], "Install git on the machine that runs the agents."),
        line("tmux is installed", facts["tmux"], "Install tmux, for example with: brew install tmux, or: sudo apt install tmux"),
    ]
    chain = [
        ("The GitHub program gh is installed", forge["program"], "Install gh. See https://cli.github.com"),
        ("gh is signed in", forge["signed_in"], "Run: gh auth login"),
        (f"gh can read the repository {repository}", forge["repository"],
         "Make sure that the name of the repository is correct and that the account of gh can open it."),
        ("gh can push to the repository", forge["push"], "Give the account of gh write access to the repository."),
        (f"The work branch {branch} exists", forge["branch"],
         f"Make the branch {branch} in the repository, or name another work branch on the Settings page."),
    ]
    for name, ok, fix in chain:
        lines.append(line(name, ok, fix))
        if not ok:
            break
    return lines


def tool_lines(tools):
    """The agent tools. `tools` is what gemba-session tools prints. A value of None means that the tool cannot
    tell, and the line then counts as ready."""
    found = {name: tool for name, tool in tools.items() if tool["installed"]}
    if not found:
        return [line("An agent tool is installed", False,
                     "Install one of these tools and sign in: " + ", ".join(sorted(t["title"] for t in tools.values())) + ".")]
    lines = []
    for name, tool in sorted(found.items()):
        lines.append(line(f"{tool['title']} is signed in", tool["signed_in"] is not False,
                          f"Run {name} in a terminal and sign in."))
        lines.append(line(f"{tool['title']} has the report plugin of the board", tool["plugin"] is not False,
                          "Register the plugin with the button.", plugin=name))
    return lines


def can_start(facts, tools, repository, branch):
    """True when the agents can work: each line of the machine is ready, and one tool or more is installed, not
    signed out and has the report plugin."""
    return (all(row["ok"] for row in machine_lines(facts, repository, branch))
            and any(t["installed"] and t["signed_in"] is not False and t["plugin"] is not False for t in tools.values()))
