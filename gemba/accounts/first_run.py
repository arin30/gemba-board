"""The first run of a new board: one person makes the owner account and connects the repository.

A new board has no account, so no person can sign in. The set-up page makes the first account. The page asks for the
set-up code, which only a person who can read the board's data folder or its start output knows. Without the code, the
first stranger who reaches a new board could make themselves its owner.
"""
import hmac
import re
import secrets

from gemba.accounts.access import password_hash

# The same form that the session script accepts (agent_host/gemba-session).
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*")
ACCOUNT = re.compile(r"[a-z][a-z0-9_.-]{0,39}")


class Refused(ValueError):
    """A field of the set-up form is not correct. `field` is the name of the input, so that the page can mark it."""

    def __init__(self, field, text):
        super().__init__(text)
        self.field = field


def needed(access):
    """True while the board has no account."""
    return not access.projects()


def code_path(root):
    return root / "setup-code"


def setup_code(root):
    """The set-up code of a board that has no account. The first call makes it, in a file that only the board's
    user reads."""
    path = code_path(root)
    if not path.exists():
        path.touch(mode=0o600)
        path.write_text(secrets.token_urlsafe(9))
    return path.read_text().strip()


def create_owner(*, root, access, workflow, autopilot, project, form):
    """Make the first account as the owner of `project` and connect the repository. Returns the account name.
    Raises Refused with the field and the text for the person when a field is not correct."""
    # A person can type "Maria" for the account "maria", as on the sign-in page.
    name, password = form.get("name", "").strip().lower(), form.get("password", "")
    repository, branch = form.get("repository", "").strip(), form.get("branch", "").strip()
    if not hmac.compare_digest(form.get("code", "").strip(), setup_code(root)):
        raise Refused("code", "The set-up code is not correct. Read it in the output of the board's start command.")
    if not ACCOUNT.fullmatch(name):
        raise Refused("name", "Give the account a name of 1 to 40 letters, digits, dots, hyphens or underscores. "
                         "Start with a letter.")
    if len(password) < 12 or len(password) > 1024:
        raise Refused("password", "Use a password of 12 characters or more.")
    if not REPOSITORY.fullmatch(repository) or len(repository) > 140:
        raise Refused("repository", "Give the repository as GitHub names it, for example octocat/hello-world.")
    # save_settings checks the branch name. It runs first, so that a refused branch makes no account.
    autopilot.save_settings(project, name, "first-run-settings", False, 2, branch)
    workflow.register_project(project, name, "first-run-project", revision=1, steward=name, repos=[repository], hosts=[])
    access.enroll(name, password_hash(password), project, "owner", reason="First owner, made on the set-up page")
    code_path(root).unlink()
    return name
