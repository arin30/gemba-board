"""The choice of a model and effort for each tool and kind of work (model_choice.py).

The models and the numbers here are made up. The data of Artificial Analysis must not be in the repository.
"""
import sqlite3
import urllib.error

import pytest

from gemba.agents import model_choice


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = lambda cursor, row: {c[0]: v for c, v in zip(cursor.description, row)}
    db.executescript(model_choice.SCHEMA)
    return db


def entry(slug, name, score, cost, released="2026-01-01"):
    """One model as Artificial Analysis sends it."""
    return {"slug": slug, "name": name, "release_date": released,
            "evaluations": {"artificial_analysis_intelligence_index": score},
            "artificial_analysis_intelligence_index_cost": None if cost is None else {"total_cost": cost}}


def test_a_read_takes_each_page_and_gives_each_model_its_effort_score_and_cost():
    pages = {
        1: {"data": [entry("sun-9-1", "Sun 9.1 (Max)", 58, 200), entry("sun-9-1-xhigh", "Sun 9.1 (Xhigh, Preview)", 52, 50)],
            "pagination": {"has_more": True}},
        2: {"data": [entry("old-model", "Old Model", None, None)], "pagination": {"has_more": False}},
    }
    asked = []

    def get(url, key):
        asked.append((url, key))
        return pages[len(asked)]

    rows = model_choice.read("the-key", get)

    assert rows == [("sun-9-1", "max", "Sun 9.1 (Max)", "2026-01-01", 58, 200),
                    ("sun-9-1", "xhigh", "Sun 9.1 (Xhigh, Preview)", "2026-01-01", 52, 50),
                    ("old-model", "", "Old Model", "2026-01-01", None, None)]
    # The key goes in a header (see _get), never in the address.
    assert asked == [(f"{model_choice.URL}?page=1", "the-key"), (f"{model_choice.URL}?page=2", "the-key")]


def test_a_read_that_fails_tells_why():
    def refused(url, key):
        raise urllib.error.HTTPError(url, 401, "Unauthorized", None, None)

    with pytest.raises(model_choice.ReadError, match="Artificial Analysis refused the key"):
        model_choice.read("a-wrong-key", refused)

    with pytest.raises(model_choice.ReadError, match="a form that the board does not know"):
        model_choice.read("the-key", lambda url, key: {"models": []})


def test_each_tool_gets_its_best_model_and_effort_between_the_lowest_score_and_the_highest_cost_of_the_work():
    db = database()
    model_choice.record_read(db, rows=[
        # (model, effort, name, released, score, cost)
        ("claude-opus-8", "max", "Claude Opus 8 (Max)", "2025-05-01", 70, 100),  # an older model of the family
        ("claude-opus-9", "max", "Claude Opus 9 (Max)", "2026-03-01", 60, 900),
        ("claude-opus-9", "high", "Claude Opus 9 (High)", "2026-03-01", 55, 300),
        ("claude-opus-9", "medium", "Claude Opus 9 (Medium)", "2026-03-01", 50, 100),
        ("sun-9-1", "max", "Sun 9.1 (Max)", "2026-02-01", 58, 200),
        ("sun-9-1", "xhigh", "Sun 9.1 (Xhigh)", "2026-02-01", 52, 50),
        ("star-2", "high", "Star 2 (High)", "2026-02-01", 40, 10),
        ("star-2", "low", "Star 2 (Low)", "2026-02-01", 30, None),  # a score with no cost
        ("moon-3-flash", "high", "Moon 3 Flash (High)", "2026-01-10", None, None),  # the first version of the model
        ("moon-3-flash-0420", "high", "Moon 3 Flash 0420 (High)", "2026-04-20", 25, 5),  # the version that tools run
    ])
    model_choice.record_tool_models(db, {
        "claude": {"models": [["opus", "max"], ["opus", "high"], ["opus", "medium"]]},
        "codex": {"models": [["sun-9.1", "max"], ["sun-9.1", "xhigh"], ["sun-9.1", "ultra"]]},
        "agy": {"models": [["star-2", "high"], ["star-2", "low"]]},
        "opencode": {"models": [["moon-3-flash", "high"], ["free-model", ""]]},
        "older-script": {},
    })

    result = model_choice.choices(db)

    # The best score of the tools is 60. A plan, a large build and a review need 85 percent of it (51). A build of
    # normal size needs 75 percent (45) and a small build 40 percent (24). The highest cost of a small build is 600,
    # so Claude Code does not run its max effort (cost 900) for it. No other model costs more than its highest cost.
    chosen = {tool: {kind: e and (e["model"], e["effort"]) for kind, e in kinds.items()}
              for tool, kinds in result["chosen"].items()}
    assert chosen == {
        "claude": {"plan": ("opus", "max"), "small_build": ("opus", "high"), "build": ("opus", "max"),
                   "large_build": ("opus", "max"), "review": ("opus", "max")},
        "codex": {"plan": ("sun-9.1", "max"), "small_build": ("sun-9.1", "max"), "build": ("sun-9.1", "max"),
                  "large_build": ("sun-9.1", "max"), "review": ("sun-9.1", "max")},
        # The models of these two tools are good enough for a small build only.
        "agy": {"plan": None, "small_build": ("star-2", "high"), "build": None, "large_build": None, "review": None},
        "opencode": {"plan": None, "small_build": ("moon-3-flash", "high"), "build": None, "large_build": None,
                     "review": None},
    }
    assert result["unscored"] == [("agy", "star-2", "low"), ("codex", "sun-9.1", "ultra"), ("opencode", "free-model", "")]

    # With a highest cost of 250 for a plan, Codex still has a good model below it. Each good model of Claude Code
    # costs more, so Claude Code runs the cheapest good one.
    model_choice.save_setting(db, "plan_cost", 250)
    plans = {tool: kinds["plan"]["effort"] for tool, kinds in model_choice.choices(db)["chosen"].items() if kinds["plan"]}
    assert plans == {"claude": "high", "codex": "max"}

    model_choice.save_setting(db, "review", 100)
    assert model_choice.choices(db)["chosen"]["codex"]["review"] is None
    assert model_choice.choices(db)["chosen"]["claude"]["review"]["effort"] == "max"


def test_a_tool_whose_plan_gives_each_model_an_allowance_runs_no_model_above_the_highest_cost():
    db = database()
    model_choice.record_read(db, rows=[
        # (model, effort, name, released, score, cost)
        ("sun-9-1", "max", "Sun 9.1 (Max)", "2026-02-01", 60, 2000),
        ("star-2", "high", "Star 2 (High)", "2026-02-01", 50, 1000),
        ("moon-3-flash", "high", "Moon 3 Flash (High)", "2026-01-10", 30, 400),
    ])
    models = {"codex": {"models": [["sun-9.1", "max"]]},
              "opencode": {"models": [["star-2", "high"], ["moon-3-flash", "high"]]}}

    # With no allowances, OpenCode runs Star 2 for a build of normal size: its cost of 1000 is below the 3000 of a build.
    model_choice.record_tool_models(db, models)
    assert model_choice.choices(db)["chosen"]["opencode"]["build"]["model"] == "star-2"

    # The plan of OpenCode gives Star 2 an allowance of 25 dollars for a month, and Moon 3 Flash 200 dollars.
    models["opencode"]["allowances"] = {"star-2": 25, "moon-3-flash": 200}
    model_choice.record_tool_models(db, models)
    chosen = model_choice.choices(db)["chosen"]["opencode"]

    # Star 2 now counts as 1000 x 100 / 25 = 4000, which is above each highest cost. Another tool would run it as
    # its cheapest good model. OpenCode does not, so it gets no build of normal size.
    assert {kind: entry and entry["model"] for kind, entry in chosen.items()} == {
        "plan": None, "small_build": "moon-3-flash", "build": None, "large_build": None, "review": None}
    assert chosen["small_build"]["cost"] == 400 * 100 / 200


def test_with_no_data_no_model_is_chosen_and_removing_the_key_removes_the_data():
    db = database()
    model_choice.record_tool_models(db, {"codex": {"models": [["sun-9.1", "max"]]}})
    assert model_choice.choices(db) == {"chosen": {}, "unscored": [("codex", "sun-9.1", "max")], "own": {},
                                        "reported": [("codex", "sun-9.1", "max")]}
    assert model_choice.settings(db) == {
        "key": "", "lowest": {"plan": 85, "small_build": 40, "build": 75, "large_build": 85, "review": 85},
        "highest_cost": {"plan": 4000, "small_build": 600, "build": 3000, "large_build": 4000, "review": 4000},
        "read_at": 0, "read_result": ""}

    model_choice.save_key(db, "the-key")
    model_choice.record_read(db, rows=[("sun-9-1", "max", "Sun 9.1 (Max)", "2026-02-01", 58, 200)])
    assert model_choice.settings(db)["read_result"] == "1 models read"
    model_choice.record_read(db, error="Artificial Analysis refused the key")
    assert model_choice.settings(db)["read_result"] == "Failed: Artificial Analysis refused the key"
    assert model_choice.choices(db)["chosen"]["codex"]["plan"]["score"] == 58  # the data of the last good read

    model_choice.save_key(db, "")
    assert model_choice.choices(db)["chosen"] == {}
    assert model_choice.settings(db)["read_at"] == 0
