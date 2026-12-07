"""What the Python parts of more than one harness use. A harness gives this folder to its Python part as the first
argument, and the part puts it on sys.path (see claude.sh). It runs python3 with -B, so that Python writes no cache
folder here."""
import json
import subprocess
import time

EFFORTS = ("low", "medium", "high", "xhigh", "max")
# gemba-session tokens counts this many days (UTC), with today.
DAYS = 14
FIRST_DAY = time.strftime("%Y-%m-%d", time.gmtime(time.time() - (DAYS - 1) * 86400))


def run(command):
    """The command's exit code and its output. (None, "") when it does not answer in 30 seconds."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None, ""
    return done.returncode, done.stdout


def entries(path):
    """The JSON objects of a session log, one for each line. A line that is cut off or is no object is left out."""
    try:
        with open(path, errors="replace") as log:
            for line in log:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    yield entry
    except OSError:
        return


def recent(folder, pattern):
    """The logs under the folder that changed in the counted days."""
    oldest = time.time() - DAYS * 86400
    return [path for path in folder.glob(pattern) if path.stat().st_mtime >= oldest]


def add(days, moment, tokens):
    """Adds the tokens to the UTC day of the ISO time `moment`, when it is one of the counted days."""
    if moment[:10] >= FIRST_DAY:
        days[moment[:10]] = days.get(moment[:10], 0) + tokens
