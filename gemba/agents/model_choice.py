"""Which model and effort a tool uses for each kind of work (decision record 0002, stage 2).

The agent host reports the models and the efforts of each tool (gemba-session tools). Artificial Analysis publishes
two numbers for each model and effort: its score (the Intelligence Index) and the cost to run that index. Each kind
of work has two lines, as a chart of score against cost has: a lowest score and a highest cost. For each tool, the
board takes the model and effort with the best score between the two lines. So the top efforts, which cost many
times more for a small gain, stay out, and a new model comes into use with no change by hand.

A plan can give each model its own allowance for a month. The board then counts the cost of a model for its
allowance, and the highest cost is a hard line for that tool: see USUAL_ALLOWANCE.

A build has one of three sizes, and each size is a kind of work with its own lowest score. The plan of an item tells
the size, and a powerful model writes the plan. So a small, cheap model gets only a small build whose plan tells
exactly what to do. It does not plan and it does not review.

The cost is the cost to run the index, not the price of a million tokens: one model has one price at each effort,
but a higher effort uses more tokens.

The board reads the data with the key of this installation (Settings, Models). Artificial Analysis allows internal
use only, so the data stays in the board's database. It is not in the repository.

Each function with `db` takes an open connection to the board's database, whose rows are dicts, and leaves the
commit to its caller.
"""
import http.client
import json
import re
import time
import urllib.error
import urllib.request

SCHEMA = """
-- `name` is one of: key, a kind of work in KINDS (its lowest score, in percent), that kind of work and "_cost"
-- (its highest cost), read_at, read_result.
CREATE TABLE IF NOT EXISTS model_settings(name TEXT PRIMARY KEY, value TEXT NOT NULL);
-- The models and efforts of each tool, as gemba-session tools reports them.
CREATE TABLE IF NOT EXISTS agent_tool_models(
  tool TEXT NOT NULL, model TEXT NOT NULL, effort TEXT NOT NULL, PRIMARY KEY(tool, model, effort));
-- The dollars of use that the plan of a tool gives a model for a month, when the plan has such an allowance.
CREATE TABLE IF NOT EXISTS agent_model_allowances(
  tool TEXT NOT NULL, model TEXT NOT NULL, allowance REAL NOT NULL, PRIMARY KEY(tool, model));
-- The data of Artificial Analysis. `model` and `effort` are its names: see model_and_effort.
CREATE TABLE IF NOT EXISTS model_scores(
  model TEXT NOT NULL, effort TEXT NOT NULL, name TEXT NOT NULL, released TEXT NOT NULL, score REAL, cost REAL,
  PRIMARY KEY(model, effort));
-- A model that its tool stopped at the usage limit of that model, and when the limit resets (Unix time). Claude Code
-- has a limit for each model: "You've hit your Fable limit". The board does not choose the model before the reset.
CREATE TABLE IF NOT EXISTS model_limits(
  tool TEXT NOT NULL, model TEXT NOT NULL, until REAL NOT NULL, PRIMARY KEY(tool, model));
"""
URL = "https://artificialanalysis.ai/api/v2/language/models/free"
SITE = "https://artificialanalysis.ai"
KINDS = ("plan", "small_build", "build", "large_build", "review")
# The kind of work of a build of each size. `build` is the build of normal size.
SIZES = {"small": "small_build", "normal": "build", "large": "large_build"}
# The lowest score of each kind of work, in percent of the best score that a model of the tools has. These are the
# first values; the owner changes them in Settings. A plan and a review ask for a powerful model, but not for the
# best one at its highest effort, which costs much more for a small gain. A small build asks for much less.
LOWEST = {"plan": 85, "small_build": 40, "build": 75, "large_build": 85, "review": 85}
# The highest cost of each kind of work, in the unit of Artificial Analysis: the dollars to run its index. These are
# the first values; the owner changes them in Settings. The tools run on plans with a monthly price, so the board
# does not look for the cheapest model: a model of middle cost that is better is the right one.
HIGHEST_COST = {"plan": 4000, "small_build": 600, "build": 3000, "large_build": 4000, "review": 4000}
# Some plans give each model its own allowance for a month, in dollars of use. OpenCode Go gave 15 dollars to an
# expensive model and 100 dollars to a cheap one on 2026-11-30. A dollar of a model with a small allowance uses more
# of the plan. So the board counts the cost of such a model as if its allowance were this many dollars: a model with
# an allowance of 15 dollars costs 100 / 15 times more. Such a plan is small, and a model above the highest cost
# uses it up in a few requests. So its tool never runs a model above the highest cost.
USUAL_ALLOWANCE = 100
READ_SECONDS = 86400  # the board reads the data this often
MAX_PAGES = 20  # the free key allows 100 reads a day; the data had 4 pages on 2026-11-29


class ReadError(Exception):
    """The data did not arrive. The text tells the owner why."""


def _get(url, key):
    request = urllib.request.Request(url, headers={"x-api-key": key, "User-Agent": "gemba-board"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.load(answer)


def model_and_effort(slug, name):
    """The model and the effort of one entry of Artificial Analysis. The effort is the first word in the brackets
    of the name: "GPT-6.2 Sol (Xhigh)" has the slug gpt-6-2-sol-xhigh. The top effort of a model has no such
    ending: "GPT-6.2 Sol (Max)" has the slug gpt-6-2-sol. A name with no brackets has the effort ""."""
    brackets = re.search(r"\(([^)]*)\)\s*$", name)
    effort = brackets.group(1).split(",")[0].strip().lower() if brackets else ""
    return (slug.removesuffix("-" + effort) if effort else slug), effort


def read(key, get=_get):
    """Each entry of Artificial Analysis as a row of model_scores: (model, effort, name, released, score, cost).
    The score or the cost is None when Artificial Analysis has none."""
    rows = []
    try:
        for page in range(1, MAX_PAGES + 1):
            answer = get(f"{URL}?page={page}", key)
            for entry in answer["data"]:
                score = (entry.get("evaluations") or {}).get("artificial_analysis_intelligence_index")
                cost = (entry.get("artificial_analysis_intelligence_index_cost") or {}).get("total_cost")
                rows.append((*model_and_effort(entry["slug"], entry["name"]), entry["name"],
                             entry.get("release_date") or "", score, cost))
            if not answer["pagination"]["has_more"]:
                break
    except urllib.error.HTTPError as exc:
        reasons = {401: "Artificial Analysis refused the key", 403: "Artificial Analysis refused the key",
                   429: "the key has no reads left for today"}
        raise ReadError(reasons.get(exc.code, f"Artificial Analysis answered with the error {exc.code}")) from exc
    # No connection, no answer in time, an answer that ends early, or an answer that is not JSON.
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise ReadError(f"Artificial Analysis did not answer ({type(exc).__name__})") from exc
    except (KeyError, TypeError, AttributeError) as exc:
        raise ReadError("the data of Artificial Analysis has a form that the board does not know") from exc
    if not rows:
        raise ReadError("Artificial Analysis sent no models")
    return rows


def settings(db):
    """The key ("" when there is none), the lowest score of each kind of work in percent, its highest cost, and the
    last read."""
    saved = {row["name"]: row["value"] for row in db.execute("SELECT name, value FROM model_settings")}
    return dict(key=saved.get("key", ""), lowest={kind: int(saved.get(kind, LOWEST[kind])) for kind in KINDS},
                highest_cost={kind: int(saved.get(f"{kind}_cost", HIGHEST_COST[kind])) for kind in KINDS},
                read_at=float(saved.get("read_at", 0)), read_result=saved.get("read_result", ""))


def save_setting(db, name, value):
    db.execute("INSERT INTO model_settings VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
               (name, str(value)))


def record_limit(db, tool, model, until):
    db.execute("INSERT INTO model_limits VALUES (?,?,?) ON CONFLICT(tool, model) DO UPDATE SET until=excluded.until",
               (tool, model, until))


def save_key(db, key):
    """A new key, or "" to remove the key. With no key, the data goes too, and each tool runs its usual model. The
    board reads the data of a new key in its next minute."""
    save_setting(db, "key", key)
    db.execute("DELETE FROM model_settings WHERE name IN ('read_at','read_result')")
    if not key:
        db.execute("DELETE FROM model_scores")


def record_read(db, rows=None, error=""):
    """The result of one read. After a read that failed, the data of the last good read stays in use."""
    if rows is not None:
        db.execute("DELETE FROM model_scores")
        db.executemany("INSERT OR REPLACE INTO model_scores VALUES (?,?,?,?,?,?)", rows)
    save_setting(db, "read_at", time.time())
    save_setting(db, "read_result", f"Failed: {error}" if error else f"{len(rows)} models read")


def record_tool_models(db, report):
    """Keep the models of each tool, and the allowance of each model when the plan of the tool has one, from the
    agent host's report of its tools. An agent host with an older session script reports no models."""
    db.execute("DELETE FROM agent_tool_models")
    db.executemany("INSERT OR IGNORE INTO agent_tool_models VALUES (?,?,?)",
                   [(tool, model, effort) for tool, t in report.items() for model, effort in t.get("models", [])])
    db.execute("DELETE FROM agent_model_allowances")
    db.executemany("INSERT OR IGNORE INTO agent_model_allowances VALUES (?,?,?)",
                   [(tool, model, dollars) for tool, t in report.items()
                    for model, dollars in t.get("allowances", {}).items() if type(dollars) in (int, float) and dollars > 0])


def _scores_of(model, scores):
    """The entries of Artificial Analysis for a model of a tool, by effort. Codex writes gpt-6.2-sol where Artificial
    Analysis writes gpt-6-2-sol. A tool runs the newest version of a model, and Artificial Analysis keeps each
    version: a version can have its month and day at the end, as in deepseek-v4-1-flash-1017. Claude Code names a
    model by its family, as in opus, where the data has claude-opus-5-5. So of these names, the one that was released
    last gives the entries."""
    name = model.lower().replace(".", "-")
    versions = [m for m in scores
                if m == name or re.fullmatch(re.escape(name) + r"-\d{4}", m) or m.startswith(f"claude-{name}-")]
    newest = max(versions, key=lambda m: max(row["released"] for row in scores[m].values()), default=None)
    return scores.get(newest, {})


def own_choices(db):
    """What the owner chose by hand: {kind of work: {"tool", "model", "effort"}}. A choice whose tool does not
    report that model and effort now is left out."""
    known = {(row["tool"], row["model"], row["effort"]) for row in db.execute("SELECT * FROM agent_tool_models")}
    own = {}
    for row in db.execute("SELECT name, value FROM model_settings WHERE name LIKE 'own/%'"):
        tool, model, effort = row["value"].split(" ")
        if (tool, model, effort) in known:
            own[row["name"][len("own/"):]] = dict(tool=tool, model=model, effort=effort)
    return own


def save_own_choice(db, kind, tool="", model="", effort=""):
    """Save the owner's choice for a kind of work. With no tool, the board chooses again."""
    db.execute("DELETE FROM model_settings WHERE name=?", (f"own/{kind}",))
    if tool:
        save_setting(db, f"own/{kind}", f"{tool} {model} {effort}")


def choices(db):
    """What the board chose, and what it could not judge:

    `chosen`    {tool: {kind of work: the entry of the model and effort to use, with `model` and `effort` as the tool
                names them}}. None for a kind of work tells that no model of the tool reaches the lowest score, so
                the tool gets no work of that kind. An entry can cost more than the highest cost of the work: no
                good model of the tool costs less. A tool whose plan gives allowances has no such entry: it gets
                None. The `cost` of its entries is the cost for the allowance of the model (USUAL_ALLOWANCE). A tool
                that is not here runs its usual model: the board has no data, the agent host did not report the
                tool's models, or none of them has a score.
    `unscored`  the (tool, model, effort) that the board does not choose, because Artificial Analysis has no score
                or no cost for them.
    `own`       what own_choices gives: the owner's choice for a kind of work comes before the choice of the board.
    `reported`  each (tool, model, effort) that the agent host reported.
    """
    scores = {}
    for row in db.execute("SELECT * FROM model_scores"):
        scores.setdefault(row["model"], {})[row["effort"]] = row
    allowances = {(row["tool"], row["model"]): row["allowance"] for row in db.execute("SELECT * FROM agent_model_allowances")}
    with_allowances = {tool for tool, _ in allowances}
    scored, unscored, reported = {}, [], []
    for row in db.execute("SELECT * FROM agent_tool_models ORDER BY tool, model, effort"):
        reported.append((row["tool"], row["model"], row["effort"]))
        entry = _scores_of(row["model"], scores).get(row["effort"])
        if entry is None or entry["score"] is None or entry["cost"] is None:
            unscored.append((row["tool"], row["model"], row["effort"]))
            continue
        entry = dict(entry, model=row["model"], effort=row["effort"])
        if (row["tool"], row["model"]) in allowances:
            entry["cost"] = entry["cost"] * USUAL_ALLOWANCE / allowances[row["tool"], row["model"]]
        scored.setdefault(row["tool"], []).append(entry)
    if not scored:
        return dict(chosen={}, unscored=unscored, own=own_choices(db), reported=reported)
    best = max(entry["score"] for entries in scored.values() for entry in entries)
    lines = settings(db)
    at_limit = {(row["tool"], row["model"])
                for row in db.execute("SELECT * FROM model_limits WHERE until>?", (time.time(),))}
    chosen = {}
    for tool, entries in scored.items():
        chosen[tool] = {}
        # A model at its own usage limit does not run until the limit resets: the next good model of the tool runs.
        entries = [e for e in entries if (tool, e["model"]) not in at_limit]
        for kind in KINDS:
            good = [e for e in entries if e["score"] >= best * lines["lowest"][kind] / 100]
            between = [e for e in good if e["cost"] <= lines["highest_cost"][kind]]
            # Between the two lines, the best score; of two with the same score, the cheaper one.
            choice = max(between, key=lambda e: (e["score"], -e["cost"]), default=None)
            if choice is None and tool not in with_allowances:
                # Each good one costs more than the highest cost. The work must not wait for a setting, so the tool
                # runs the cheapest good one. A tool whose plan gives allowances does not: see USUAL_ALLOWANCE.
                choice = min(good, key=lambda e: (e["cost"], -e["score"]), default=None)
            chosen[tool][kind] = choice
    return dict(chosen=chosen, unscored=unscored, own=own_choices(db), reported=reported)
