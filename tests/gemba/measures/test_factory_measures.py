"""The measures of the factory process (factory_measures.py): plain rows in, numbers, charts and lines out."""
from datetime import datetime, timedelta, timezone

from gemba.measures import factory_measures as fm
from gemba.agents.autopilot import STALLED

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def move(item, after, at, reason=""):
    return {"work_id": item, "after": after, "reason": reason, "at": at}


def session(item, purpose, reason="", state="closed", started="2026-11-30T08:00:00Z", updated="2026-11-30T10:00:00Z"):
    return {"work_id": item, "purpose": purpose, "state": state, "reason": reason, "started_at": started, "updated_at": updated}


def test_a_control_chart_takes_its_limits_from_the_first_20_points_and_marks_a_point_outside_them():
    points = [(f"Nov {d}", value, "") for d, value in enumerate([4, 8] * 10 + [30], start=1)]

    result = fm.control_chart("Items delivered per day", "items", points)

    assert result["ranges"][0]["outside"] == 1
    assert result["points"][-1]["mark"] == "unusual"
    assert result["points"][-1]["note"] == "above the upper limit"


def test_a_control_chart_with_seven_points_is_a_plain_run_chart():
    points = [(f"Nov {d}", value, "") for d, value in enumerate([5, 6, 5, 6, 5, 6, 30], start=1)]

    result = fm.control_chart("Items delivered per day", "items", points)

    assert result["ranges"] == []
    assert {p["mark"] for p in result["points"]} == {"usual"}


def test_a_control_chart_with_eight_points_has_limits():
    points = [(f"Nov {d}", value, "") for d, value in enumerate([4, 8] * 4, start=1)]

    result = fm.control_chart("Items delivered per day", "items", points)

    assert len(result["ranges"]) == 1


def test_a_slow_rise_steps_the_normal_range_up_after_eight_points_in_a_row_above_the_centre():
    values = [8, 4] * 10 + [7, 9, 8, 10, 9, 11, 10, 12]
    points = [(f"Nov {d}", value, "") for d, value in enumerate(values, start=1)]

    result = fm.control_chart("Lead time", "days", points)

    assert result["points"][20]["mark"] == "change"
    assert [(r["first"], r["last"], r["centre"]) for r in result["ranges"]] == [(0, 19, 6), (20, 27, 9.5)]
    assert result["since"] == "Normal range since Nov 21"


def test_eight_points_in_a_row_from_the_first_point_do_not_make_a_normal_range_of_one_point():
    values = [1, 2, 1, 2, 1, 2, 1, 2, 1, 9, 1, 9, 1, 9, 1, 9, 1, 9, 1, 9, 2, 1, 9, 1]
    points = [(f"Nov {d}", value, "") for d, value in enumerate(values, start=1)]

    result = fm.control_chart("Change requests", "requests", points)

    assert [(r["first"], r["last"]) for r in result["ranges"]] == [(0, 23)]


def test_a_step_inside_the_first_20_points_starts_a_new_normal_range_where_the_step_starts():
    values = [5, 6] * 5 + [20, 21] * 8
    points = [(f"Nov {d}", value, "") for d, value in enumerate(values, start=1)]

    result = fm.control_chart("Items delivered per day", "items", points)

    assert [(r["first"], r["last"]) for r in result["ranges"]] == [(0, 9), (10, 25)]


def test_a_chart_without_a_point_in_the_window_shows_no_point():
    points = [(f"Oct {d}", value, "") for d, value in enumerate([4, 8] * 5, start=1)]

    result = fm.control_chart("Lead time", "days", points, shown=0)

    assert result["points"] == []


def test_a_time_chart_takes_its_limits_on_a_log_scale_so_one_long_time_does_not_push_the_short_ones_out():
    values = [0.5, 0.7, 0.4, 0.9, 0.6, 0.5, 12, 0.8, 0.6, 0.7]
    points = [(f"Nov {d}", value, "") for d, value in enumerate(values, start=1)]

    result = fm.skewed_chart("Build time", "hours", points)

    assert [p["value"] for p in result["points"]] == values
    assert [p["when"] for p in result["points"] if p["mark"] == "unusual"] == ["Nov 7"]
    assert 0.5 < result["ranges"][0]["centre"] < 2


def test_a_chart_shows_only_the_newest_points_with_the_limits_of_the_whole_history():
    points = [(f"Nov {d}", value, "") for d, value in enumerate([4, 8] * 10 + [30], start=1)]

    result = fm.control_chart("Items delivered per day", "items", points, shown=5)

    assert [p["when"] for p in result["points"]] == ["Nov 17", "Nov 18", "Nov 19", "Nov 20", "Nov 21"]
    assert [(r["first"], r["last"], r["centre"], r["outside"]) for r in result["ranges"]] == [(0, 4, 6, 1)]
    assert result["since"] == "Normal range since Nov 1"


def test_items_delivered_per_day_counts_zero_on_a_day_without_a_delivery():
    times = [datetime(2026, 11, 29, 9, tzinfo=timezone.utc), datetime(2026, 12, 1, 9, tzinfo=timezone.utc),
             datetime(2026, 12, 1, 10, tzinfo=timezone.utc)]

    result = fm.per_day(times, NOW, days=3)

    assert result == [("Nov 29", 1), ("Nov 30", 0), ("Dec 1", 2)]


def test_the_lead_time_runs_from_the_first_move_to_ready_to_the_first_move_to_done():
    moves = [move(7, "ready", "2026-11-28T12:00:00Z"), move(7, "active", "2026-11-29T12:00:00Z"),
             move(7, "ready", "2026-11-29T18:00:00Z"), move(7, "done", "2026-11-30T12:00:00Z"),
             move(8, "done", "2026-11-30T13:00:00Z")]

    result = fm.lead_times(moves)

    assert result == [(datetime(2026, 11, 30, 12, tzinfo=timezone.utc), 2.0, 7)]


def test_a_build_ends_at_the_first_approved_review_after_its_start():
    sessions = [session(3, "build", started="2026-11-30T08:00:00Z"),
                session(3, "review", "Changes requested", updated="2026-11-30T09:00:00Z"),
                session(3, "review", "Approved", updated="2026-11-30T12:00:00Z")]
    moves = [move(3, "done", "2026-11-30T13:00:00Z")]

    result = fm.build_times(sessions, moves, start=datetime(2026, 10, 1, tzinfo=timezone.utc))

    assert result == [(datetime(2026, 11, 30, 12, tzinfo=timezone.utc), 4.0, 3)]


def test_a_build_without_an_approval_or_a_delivery_has_no_build_time():
    sessions = [session(3, "build"), session(3, "review", "Changes requested")]

    result = fm.build_times(sessions, [], start=datetime(2026, 10, 1, tzinfo=timezone.utc))

    assert result == []


def test_a_big_number_tells_its_change_and_whether_the_change_is_good():
    fewer = fm.big_number("Items delivered in 7 days", 4, 6, str, "more")
    faster = fm.big_number("Median lead time", 1.0, 2.0, str, "less")

    assert fewer == {"label": "Items delivered in 7 days", "value": "4", "change": "Down from 6", "tone": "bad"}
    assert faster["tone"] == "good"


def test_tokens_for_each_delivered_item_need_token_data_for_the_whole_week():
    tokens = [{"day": "2026-11-29", "tokens": 9000}, {"day": "2026-11-30", "tokens": 3000}]

    short = fm.tokens_per_item(tokens, datetime(2026, 11, 24, tzinfo=timezone.utc), NOW, 3)
    covered = fm.tokens_per_item(tokens, datetime(2026, 11, 29, tzinfo=timezone.utc), NOW, 3)

    assert short is None
    assert covered == 4000


def test_a_stalled_session_and_a_silent_working_session_are_stuck():
    sessions = [session(4, "build", STALLED, state="finished"),
                session(5, "build", "", state="working", updated="2026-12-01T01:00:00Z"),
                session(6, "build", "", state="working", updated="2026-12-01T11:00:00Z")]

    result = fm.stuck_line(sessions, NOW)

    assert result == {"ok": False, "text": "Stuck: GF-4, GF-5. The agent stopped, or had no progress for 6 h.",
                      "href": "/work/4"}


def test_an_active_item_that_went_back_to_the_builder_three_times_goes_round_in_a_cycle():
    items = [{"id": 9, "state": "active", "created_at": "2026-11-20T00:00:00Z"},
             {"id": 10, "state": "done", "created_at": "2026-11-20T00:00:00Z"}]
    sessions = [session(9, "review", "Changes requested") for _ in range(3)] + \
               [session(10, "review", "Changes requested") for _ in range(4)]

    result = fm.cycle_line(items, sessions)

    assert result == {"ok": False, "text": "GF-9 went back to the builder 3 times.", "href": "/work/9"}


def test_the_delivery_line_is_red_when_the_quiet_time_is_far_longer_than_the_usual_gap():
    moves = [move(1, "done", "2026-11-28T10:00:00Z"), move(2, "done", "2026-11-28T12:00:00Z"),
             move(3, "done", "2026-11-28T14:00:00Z")]

    result = fm.delivery_line(moves, NOW)

    assert result["ok"] is False
    assert result["text"] == "The last delivery was 3 days ago. The usual gap is 2 h."


def test_the_oldest_ready_item_counts_from_its_last_move_to_ready():
    items = [{"id": 2, "state": "ready", "created_at": "2026-11-01T00:00:00Z"}]
    moves = [move(2, "ready", "2026-11-10T00:00:00Z"), move(2, "active", "2026-11-11T00:00:00Z"),
             move(2, "ready", "2026-12-01T06:00:00Z")]

    result = fm.ready_line(items, moves, NOW)

    assert result == {"ok": True, "text": "The oldest ready item, GF-2, waits for 6 h.", "href": "/work/2"}


def test_work_in_and_out_counts_each_week_and_the_share_of_waste():
    items = [{"id": 1, "state": "done", "created_at": "2026-11-30T09:00:00Z"},
             {"id": 2, "state": "duplicate", "created_at": "2026-11-30T09:10:00Z"},
             {"id": 3, "state": "declined", "created_at": "2026-12-01T09:00:00Z"},
             {"id": 4, "state": "ready", "created_at": "2026-12-01T10:00:00Z"}]
    moves = [move(1, "done", "2026-12-01T08:00:00Z"), move(2, "duplicate", "2026-11-30T09:20:00Z"),
             move(3, "declined", "2026-12-01T09:30:00Z")]

    result = fm.in_out(items, moves, NOW, weeks=2)

    assert result["head"] == ["Week of", "In", "Done", "Duplicate", "Declined", "Deferred", "Parked", "Waste"]
    assert result["rows"] == [["Nov 30", "4", "1", "1", "1", "0", "0", "50%"],
                              ["Nov 23", "0", "0", "0", "0", "0", "0", ""]]
    assert result["line"] == "In the last 30 days, 50% of the 4 new items were duplicates or declined."


def test_where_the_time_goes_measures_each_stage_of_the_delivered_items():
    rows = {"items": [{"id": 1, "state": "done", "created_at": "2026-11-30T00:00:00Z"}],
            "moves": [move(1, "ready", "2026-11-30T02:00:00Z"), move(1, "done", "2026-11-30T12:00:00Z")],
            "sessions": [session(1, "build", started="2026-11-30T05:00:00Z"),
                         session(1, "review", "Approved", started="2026-11-30T09:00:00Z")]}

    result = fm.stages(rows, NOW)

    assert [(bar["name"], bar["value"]) for bar in result["bars"]] == [
        ("Triage and plan", 2.0), ("Waiting ready", 3.0), ("Build", 4.0), ("Review and merge", 3.0)]


def test_the_first_review_of_each_item_decides_the_first_time_pass():
    sessions = [session(1, "review", "Changes requested", started="2026-11-30T08:00:00Z"),
                session(1, "review", "Approved", started="2026-11-30T10:00:00Z"),
                session(2, "review", "Approved", started="2026-11-30T09:00:00Z"),
                session(3, "review", "", state="working")]

    result = fm.first_reviews(sessions)

    assert [(approved, item) for _, approved, item in result] == [(False, 1), (True, 2)]


def test_a_change_fails_when_it_leaves_done_or_merges_without_reaching_its_goal():
    moves = [move(1, "done", "2026-11-20T00:00:00Z"), move(1, "active", "2026-11-21T00:00:00Z"),
             move(2, "parked", "2026-11-22T00:00:00Z", "Merged as https://x/pull/2, but the goal of the item is not reached."),
             move(3, "done", "2026-11-23T00:00:00Z"), move(4, "parked", "2026-11-24T00:00:00Z", "Waits for GF-3")]

    result = fm.change_failure(moves, datetime(2026, 11, 1, tzinfo=timezone.utc), NOW)

    assert result == (2, 3)


def test_a_done_item_that_the_autopilot_moves_back_because_it_is_not_merged_yet_is_delivered_once_at_its_merge():
    moves = [move(1, "ready", "2026-11-20T10:00:00Z"), move(1, "done", "2026-11-20T11:00:00Z"),
             move(1, "active", "2026-11-20T12:00:00Z", "Not merged yet: https://x/pull/1"),
             move(1, "done", "2026-11-21T10:00:00Z", "Merged as https://x/pull/1")]

    failures = fm.change_failure(moves, datetime(2026, 11, 1, tzinfo=timezone.utc), NOW)
    delivered = fm.deliveries(moves)

    assert failures == (0, 1)
    assert [(item, at.day) for item, at in delivered] == [(1, 21)]


def test_the_health_status_names_the_number_of_red_checks():
    rows = {"items": [], "moves": [], "sessions": [], "tokens": [],
            "requests": [{"work_id": 1, "state": "open", "created_at": "2026-12-01T10:00:00Z"}],
            "alerts": [{"text": "Codex did not update", "opened_at": "2026-12-01T09:00:00Z", "closed_at": None}]}

    status, tone, lines = fm.health(rows, NOW)

    assert (status, tone) == ("Needs a look: 3 checks are red.", "bad")
    assert [each["ok"] for each in lines] == [True, True, False, False, False, True]


# ---- the result of a process improvement ----

CHANGED = datetime(2026, 11, 21, tzinfo=timezone.utc)  # the improvement was delivered at this time


def lead_time_moves(first_item, days, start):
    """The moves of items that move to ready one day after the other from `start`, each done `days[i]` days later."""
    moves = []
    for i, lead in enumerate(days):
        ready = start + timedelta(days=i)
        moves += [move(first_item + i, "ready", ready.isoformat()), move(first_item + i, "done", (ready + timedelta(days=lead)).isoformat())]
    return moves


def test_an_improvement_is_better_when_the_20_items_after_its_change_are_below_the_normal_range_from_before():
    before = lead_time_moves(1, [1, 2] * 10, datetime(2026, 10, 1, tzinfo=timezone.utc))
    after = lead_time_moves(100, [0.05] * 20, CHANGED)
    rows = {"moves": before + after, "sessions": [], "requests": [], "tokens": []}

    result = fm.verdict("lead_time", CHANGED, rows, NOW)

    assert result["result"] == "Better"
    lead_time = result["charts"][0]
    assert [p["mark"] for p in lead_time["points"]][19:21] == ["usual", "change"]
    # The range is in days, from the 20 points before the change.
    assert lead_time["ranges"][0]["lower"] < 1 < 2 < lead_time["ranges"][0]["upper"]


def test_an_improvement_that_makes_lead_time_worse_is_worse_whatever_its_own_measure_does():
    before = lead_time_moves(1, [1, 2] * 10, datetime(2026, 10, 1, tzinfo=timezone.utc))
    after = lead_time_moves(100, [30] * 20, CHANGED)
    # One request to the owner for every second item, before and after the change: no change.
    asked = [{"work_id": item, "state": "open", "created_at": "2026-11-01T00:00:00Z"} for item in [*range(1, 21, 2), *range(100, 120, 2)]]
    rows = {"moves": before + after, "sessions": [], "requests": asked, "tokens": []}

    result = fm.verdict("requests", CHANGED, rows, NOW)

    assert result["result"] == "Worse"
    assert [c["title"] for c in result["charts"]] == ["Requests to the owner for each item", "Lead time (the guard)"]


def test_an_improvement_is_measured_until_20_items_are_delivered_after_its_change():
    before = lead_time_moves(1, [1, 2] * 10, datetime(2026, 10, 1, tzinfo=timezone.utc))
    after = lead_time_moves(100, [30] * 5, CHANGED)
    rows = {"moves": before + after, "sessions": [], "requests": [], "tokens": []}

    assert fm.verdict("lead_time", CHANGED, rows, NOW)["result"] == "Measuring (5 of 20)"


def test_an_improvement_without_a_normal_range_before_its_change_has_not_enough_history():
    before = lead_time_moves(1, [1, 2, 1, 2, 1], datetime(2026, 10, 1, tzinfo=timezone.utc))
    rows = {"moves": before, "sessions": [], "requests": [], "tokens": []}

    assert fm.verdict("lead_time", CHANGED, rows, NOW) == {"result": "Not enough history", "charts": []}
    assert fm.verdict("lead_time", None, rows, NOW) == {"result": "Not delivered yet", "charts": []}


def test_the_tokens_of_a_complete_day_count_for_each_item_delivered_on_that_day():
    moves = [move(1, "done", "2026-11-29T10:00:00Z"), move(2, "done", "2026-11-29T11:00:00Z"), move(3, "done", "2026-12-01T09:00:00Z")]
    tokens = [{"day": "2026-11-29", "tokens": 9000}, {"day": "2026-11-30", "tokens": 5000}, {"day": "2026-12-01", "tokens": 4000}]

    points = fm.measure_points("tokens", {"moves": moves, "tokens": tokens}, NOW)

    # Nov 30 has no delivery, and Dec 1 (today) is not complete.
    assert points == [(datetime(2026, 11, 29, tzinfo=timezone.utc), 4500, "2 items")]
