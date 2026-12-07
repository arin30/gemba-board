"""U-95: the roadmap groups requests by state and draws each dated one from its start day to its target day."""
from datetime import date

from gemba.work.roadmap import forecast, roadmap

TODAY = date(2026, 11, 7)  # a Saturday


def test_requests_are_grouped_by_state_and_sorted_by_start_with_undated_ones_last():
    work = [
        dict(id=1, kind="request", state="ready", title="Later start"),
        dict(id=2, kind="request", state="ready", title="Earlier start"),
        dict(id=3, kind="request", state="ready", title="No dates yet"),
        dict(id=4, kind="request", state="needs_triage", title="Fresh"),
        dict(id=5, kind="todo", state="todo", title="A personal to-do"),
        dict(id=6, kind="request", state="declined", title="Declined"),
        dict(id=7, kind="request", state="done", title="Finished"),
    ]
    dates = {1: dict(start="2026-11-20", target="2026-11-30", version=1),
             2: dict(start="2026-11-09", target="2026-11-13", version=3)}

    chart = roadmap(work, dates, TODAY)
    with_completed = roadmap(work, dates, TODAY, done=True)

    assert [(g["name"], [r["id"] for r in g["rows"]]) for g in chart["groups"]] == [("New requests", [4]), ("Ready", [2, 1, 3])]
    ready = {r["id"]: r for r in chart["groups"][1]["rows"]}
    assert (ready[2]["start"], ready[2]["target"], ready[2]["version"]) == (date(2026, 11, 9), date(2026, 11, 13), 3)
    assert (ready[3]["start"], ready[3]["version"], "x" in ready[3]) == (None, 0, False)
    assert [g["name"] for g in with_completed["groups"]] == ["New requests", "Ready", "Completed"]


def test_each_row_says_what_an_agent_does_on_it_now_or_its_place_in_the_autopilots_queue():
    work = [dict(id=1, kind="request", state="active", title="Being built"),
            dict(id=2, kind="request", state="needs_triage", title="Asked a question"),
            dict(id=3, kind="request", state="ready", title="Next to build"),
            dict(id=4, kind="request", state="needs_triage", title="Next to plan"),
            dict(id=5, kind="request", state="parked", title="Set aside")]
    sessions = [dict(work_id=1, purpose="build", state="working"),
                dict(work_id=2, purpose="plan", state="needs_you")]
    queue = [("build", work[2]), ("plan", work[3])]

    chart = roadmap(work, {}, TODAY, sessions=sessions, queue=queue)

    agents = {r["id"]: r["agent"] for g in chart["groups"] for r in g["rows"]}
    assert agents == {1: "Agent building now", 2: "Agent waiting for you", 3: "Agent queue #1 · build",
                      4: "Agent queue #2 · plan", 5: None}


def test_each_zoom_draws_days_at_its_own_scale_from_a_monday():
    work = [dict(id=1, kind="request", state="active", title="Two weeks")]
    dates = {1: dict(start="2026-11-09", target="2026-11-22", version=1)}

    month = roadmap(work, dates, TODAY, zoom="month")
    quarter = roadmap(work, dates, TODAY, zoom="quarter")
    year = roadmap(work, dates, TODAY, zoom="year")

    # Month: 32 px a day from the Monday on or before two weeks ago; the bar covers its 14 days.
    bar = month["groups"][0]["rows"][0]
    assert (month["first"], month["day"]) == (date(2026, 10, 19), 32)
    assert (bar["x"], bar["width"], bar["dates"]) == (21 * 32, 14 * 32, "9 Nov 2026 to 22 Nov 2026")
    assert month["today_x"] == 19 * 32 + 16  # the middle of today's column
    assert [t["label"] for t in month["ticks"][:3]] == ["19", "20", "21"]  # every day
    assert [t["label"] for t in month["ticks"][17:20]] == ["5", "6", "8"]  # today's marker takes the place of the 7th
    assert [t["label"] for t in quarter["ticks"][:3]] == ["5", "12", "19"]  # every Monday
    assert quarter["groups"][0]["rows"][0]["width"] == 14 * 10
    assert [s["label"] for s in year["spans"]] == ["2026", "2027"] and year["ticks"][0]["label"] == "Aug"


def test_far_dates_stop_at_the_axis_edge_and_the_filter_ignores_case():
    work = [dict(id=1, kind="request", state="active", title="Launch plan"),
            dict(id=2, kind="request", state="active", title="Something else")]
    dates = {1: dict(start="2020-01-01", target="2099-12-31", version=1)}

    chart = roadmap(work, dates, TODAY, zoom="quarter", q="LAUNCH")

    row = chart["groups"][0]["rows"][0]
    assert [r["id"] for g in chart["groups"] for r in g["rows"]] == [1]  # the filter ignores case
    assert (chart["first"], chart["last"]) == (date(2025, 11, 3), date(2027, 11, 8))  # a year either side of today
    assert (row["x"], row["x"] + row["width"]) == (0, chart["width"])


def test_a_row_carries_the_first_planned_days_and_the_actual_days_beside_the_days_planned_now():
    work = [dict(id=1, kind="request", state="active", title="Plan moved, work started"),
            dict(id=2, kind="request", state="ready", title="Planned only")]
    dates = {1: dict(start="2026-11-12", target="2026-11-16", version=2),
             2: dict(start="2026-11-20", target="2026-11-22", version=1)}
    first_plans = {1: dict(start="2026-11-09", target="2026-11-13"), 2: dict(start="2026-11-20", target="2026-11-22")}

    chart = roadmap(work, dates, TODAY, first_plans=first_plans, started={1: date(2026, 11, 10)}, finished={})

    rows = {r["id"]: r for g in chart["groups"] for r in g["rows"]}
    assert (rows[1]["start"], rows[1]["target"]) == (date(2026, 11, 12), date(2026, 11, 16))
    assert (rows[1]["planned_start"], rows[1]["planned_target"]) == ("2026-11-09", "2026-11-13")
    assert (rows[1]["actual_start"], rows[1]["actual_end"]) == (date(2026, 11, 10), None)
    assert (rows[2]["planned_start"], rows[2]["actual_start"]) == ("2026-11-20", None)


def test_the_forecast_gives_each_request_its_days_from_the_number_of_agents_and_from_what_it_waits_for():
    today = date(2026, 12, 1)
    queue = [dict(id=1, days=2.0, waits=set()),
             dict(id=2, days=2.0, waits=set()),
             dict(id=3, days=1.0, waits={1}),   # starts when request 1 ends
             dict(id=4, days=1.0, waits={9})]   # request 9 is not in the queue, so request 4 goes after all the others

    one_agent = forecast(queue, 1, today)
    two_agents = forecast(queue, 2, today)

    assert one_agent == {1: (date(2026, 12, 1), date(2026, 12, 3)),
                         2: (date(2026, 12, 3), date(2026, 12, 5)),
                         3: (date(2026, 12, 5), date(2026, 12, 6)),
                         4: (date(2026, 12, 6), date(2026, 12, 7))}
    assert two_agents == {1: (date(2026, 12, 1), date(2026, 12, 3)),
                          2: (date(2026, 12, 1), date(2026, 12, 3)),
                          3: (date(2026, 12, 3), date(2026, 12, 4)),
                          4: (date(2026, 12, 4), date(2026, 12, 5))}
