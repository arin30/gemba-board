"""The key that the code scan of a project's repository uses to send its results to SonarQube Cloud.

The owner enters a new key on the Settings page. The board checks the key with SonarQube Cloud, sends it to GitHub
as the repository secret SONAR_TOKEN through the agent container, and records only the expiry date. The board keeps
no copy of the key: no table, no event and no log holds it."""
from datetime import date
import json
import re
import urllib.error
import urllib.request

SECRET = "SONAR_TOKEN"
COMMAND = "sonar_key"
VALIDATE = "https://sonarcloud.io/api/authentication/validate"
NEW_KEY_PAGE = "https://sonarcloud.io/account/security"


def accepted(key):
    """True when SonarQube Cloud accepts the key. It answers {"valid": false} for a wrong key."""
    request = urllib.request.Request(VALIDATE, headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(request, timeout=20) as answer:
            return json.load(answer).get("valid") is True
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return False
        raise ValueError(f"SonarQube Cloud answered with the error {exc.code}. Try again later.") from exc
    except (OSError, ValueError) as exc:
        raise ValueError(f"SonarQube Cloud did not answer ({type(exc).__name__}). Try again later.") from exc


def check(repository, new_key, expires):
    """A ValueError tells the owner what to correct in the form. The last check asks SonarQube Cloud."""
    if not repository:
        raise ValueError("This project has no repository, so it has no code scan.")
    if not re.fullmatch(r"[A-Za-z0-9_]{20,200}", new_key):
        raise ValueError("A Sonar key has only letters, digits and underscores. Copy the key again.")
    try:
        expiry = date.fromisoformat(expires)
    except ValueError:
        raise ValueError("Write the expiry date as year-month-day, for example 2027-03-01.") from None
    if expiry <= date.today():
        raise ValueError("The expiry date must be after today.")
    if not accepted(new_key):
        raise ValueError("SonarQube Cloud does not accept this key. Copy the key again, or make a new key.")


def send(ledger, project, owner, command_key, repository, host, new_key, expires):
    """Sends a checked key to GitHub through the agent container, and records only its expiry date."""
    host.set_secret(repository, SECRET, new_key)
    ledger._command(project, owner, command_key, COMMAND, dict(repository=repository, expires=expires),
                    lambda conn, now: (None, {}))


def state(events, today=None):
    """What the Settings page tells about the key, from the recorded replacements (oldest first): the expiry date of
    the last one and the days until it, or None when the board has no record."""
    if not events:
        return None
    expires = events[-1]["payload"]["expires"]
    days = (date.fromisoformat(expires) - (today or date.today())).days
    return dict(expires=expires, days=days, replaced=events[-1]["created_at"], by=events[-1]["actor"])
