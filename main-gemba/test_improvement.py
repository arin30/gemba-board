from gemba_main.improvement import measure_of, rows


def test_the_measure_is_the_known_key_on_its_own_line_of_the_detail():
    assert measure_of("Case: Reruns cost time.\n\nMeasure: rework") == "rework"
    assert measure_of("Measure: Reruns per week") is None  # not a key of a known measure
    assert measure_of("Metric: Reruns per week") is None  # a proposal from before the measure field
    assert measure_of(None) is None


def test_rows_lists_only_the_improvements_with_their_measure_and_state():
    work = [
        dict(id=3, kind="request", state="parked", title="Improvement: Run lint once", detail="Measure: tokens"),
        dict(id=2, kind="request", state="done", title="Improvement: Shorter plans", detail="Metric: plan length"),
        dict(id=1, kind="request", state="ready", title="Fix the proxy", detail="Measure: tokens"),
    ]

    assert rows(work) == [
        dict(id=3, title="Run lint once", state="parked", measure="Tokens for each delivered item"),
        dict(id=2, title="Shorter plans", state="done", measure="No measure named"),
    ]
