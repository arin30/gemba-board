"""Each chart family carries its own title, axis titles, ticks, reference lines, tooltips and takeaway."""

from gemba.pages import quality_page
from gemba.measures.measures import complexity_chart, complexity_points, new_findings_chart
from gemba.measures.operator_measures import findings_view
from gemba.pages.settings_overview import READER_ZONE, zone
from gemba.pages.board import TEMPLATES

templates = TEMPLATES.env


def test_new_findings_u_chart_draws_trial_limits_after_its_checks_and_names_the_analysis_above_them():
    # C-40, U-54: distinct new Sonar findings per 1,000 lines of code, one row per analysis: [time, new, ncloc].
    steady = [9, 11, 15, 10, 6, 7, 10, 13, 12, 5, 11, 10, 8, 9, 14, 12, 10, 6, 11, 10]
    rows = [[f"2026-10-{i:02}T12:00:00+00:00", n, 10000] for i, n in enumerate(steady + [30], 1)]

    chart = new_findings_chart(rows)

    # The spike is left out of the center, so it cannot widen the limits that judge it.
    assert chart["limits"] and [r["label"] for r in chart["refs"]] == ["Center 0.99"]
    assert [line["label"] for line in chart["limit_lines"]] == ["Lower 0.05", "Upper 1.94"]
    assert [m["outside"] for m in chart["marks"]] == [False] * 20 + [True]
    assert chart["takeaway"] == ("Analyses outside their limits: 1 of 21. The most recent, 2026 Oct 21, 12:00 PM UTC, has "
                                 "30 new findings, 3.00 per 1,000 lines, above its 1.94 limit; QA reviews what that revision changed.")


def test_new_findings_rates_stay_a_run_chart_when_too_few_overdispersed_or_correlated():
    # C-40: no limits unless 20 analyses, Poisson-like dispersion and independent neighbours; the takeaway says which failed.
    def chart(counts):
        return new_findings_chart([[f"2026-10-{i:02}T12:00:00+00:00", n, 10000] for i, n in enumerate(counts, 1)])

    too_few = chart([9, 11, 15, 10, 6, 7, 10, 13, 12, 5, 11, 10])
    overdispersed = chart([3, 16, 4, 17, 5, 15, 4, 18, 3, 16, 5, 17, 4, 15, 3, 16, 4, 18, 5, 17])
    drifting = chart([4, 6, 5, 7, 6, 8, 7, 9, 10, 9, 11, 12, 11, 13, 12, 14, 13, 15, 14, 16])

    assert not too_few["limits"] and too_few["takeaway"].startswith("Run chart without control limits: 12 of the 20 analyses trial limits need.")
    assert not overdispersed["limits"] and "the counts vary more than a u chart assumes (Pearson chi-square 77.8 on 19 degrees" in overdispersed["takeaway"]
    assert not drifting["limits"] and "consecutive analyses are correlated (lag-1 autocorrelation 0.75, beyond ±0.45)" in drifting["takeaway"]
    assert too_few["refs"] == overdispersed["limit_lines"] == [] and not any(m["outside"] for m in drifting["marks"])


def test_complexity_points_are_per_thousand_lines_once_for_each_day_the_code_changed():
    # Rows are (day or analysis time, cyclomatic, cognitive, ncloc): two archived days, then two analyses on one day.
    rows = [("2026-10-01", 2300, 2000, 10000), ("2026-10-02", 2300, 2000, 10000),
            ["2026-11-08T09:00:00+00:00", 2400, 2000, 10000], ["2026-11-08T15:00:00+00:00", 2420, 2100, 11000]]

    # 2026-10-02 is the same code as 2026-10-01, and the later analysis of 2026-11-08 wins.
    assert complexity_points(rows, "complexity") == [("2026-10-01", 230.0), ("2026-11-08", 220.0)]
    assert complexity_points(rows, "cognitive_complexity") == [("2026-10-01", 200.0), ("2026-11-08", 2100 / 11)]


def test_complexity_xmr_chart_draws_robust_limits_and_names_a_rise():
    # 12 days that alternate 232 and 228 points per 1,000 lines, then a jump to 250.
    points = [(f"2026-10-{i:02}", 228 + 4 * (i % 2)) for i in range(1, 13)] + [("2026-10-13", 250)]

    chart = complexity_chart(points, "complexity")

    # Center = mean of all 13 points; the median moving range is 4, so the limits are 3.145 x 4 from the center.
    assert chart["limits"] and [r["label"] for r in chart["refs"]] == ["Upper 244.1", "Center 231.5", "Lower 219.0"]
    assert [m["outside"] for m in chart["marks"]] == [False] * 12 + [True]
    assert chart["signal"]["signals"] == ["above the upper limit", "a rise beyond the moving-range limit"]
    assert chart["signal"]["start"] == "2026-10-13" and not chart["signal"]["fixed"]
    assert chart["takeaway"] == ("The latest point, 2026-10-13, is 250.0 points per 1,000 lines: above the upper limit and "
                                 "a rise beyond the moving-range limit (temporary limits from 13 of 20 points, 219.0 to "
                                 "244.1). The agents get an item to bring cyclomatic complexity back inside the limits.")


def test_complexity_chart_files_nothing_for_a_fall_or_too_few_points():
    steady = [(f"2026-10-{i:02}", 228 + 4 * (i % 2)) for i in range(1, 13)]

    fall = complexity_chart(steady + [("2026-10-13", 210)], "cognitive_complexity")
    too_few = complexity_chart(steady[:5], "complexity")

    assert fall["signal"] is None and "Cognitive complexity fell: record the change that lowered it" in fall["takeaway"]
    assert not too_few["limits"] and too_few["refs"] == [] and too_few["signal"] is None
    assert too_few["takeaway"].startswith("Run chart without control limits: 5 of the 10 points that temporary limits need.")


def test_open_code_problems_chart_has_each_scan_in_the_reader_zone():
    sonar = {"open_issues": [["2026-11-01T09:00:00+00:00", 15], ["2026-11-02T09:00:00+00:00", None], ["2026-11-03T09:30:00+00:00", 12]]}

    token = READER_ZONE.set(zone("America/New_York"))
    try:
        charts = quality_page.charts(sonar, None)
    finally:
        READER_ZONE.reset(token)

    # The scan without a count gives no point: the chart never shows an unknown value as zero.
    assert [chart["title"] for chart in charts] == ["Open code problems"]
    assert [(point["when"], point["value"]) for point in charts[0]["points"]] == [("2026 Nov 1, 4:00 AM EST", 15), ("2026 Nov 3, 4:30 AM EST", 12)]


def test_rule_families_count_each_finding_first_seen_in_the_30_days_before_the_analysis():
    # C-39, D-N10, U-55: four open findings; three are new in the window, one is older and reopened.
    sonar = {"branch": "dev", "analysis_at": "2026-11-06T09:30:00+00:00", "findings": [
        dict(id="AY-1", rule="python:S1192", severity="MAJOR", status="OPEN", first_seen="2026-11-01T00:00:00+00:00"),
        dict(id="AY-2", rule="python:S1192", severity="MINOR", status="OPEN", first_seen="2026-10-20T00:00:00+00:00"),
        dict(id="AY-3", rule="python:S3776", severity="CRITICAL", status="CONFIRMED", first_seen="2026-11-05T00:00:00+00:00"),
        dict(id="AY-4", rule="python:S3776", severity="MAJOR", status="REOPENED", first_seen="2026-09-01T00:00:00+00:00")]}

    view = findings_view(sonar)

    assert [(row["name"], row["value"]) for row in view["rows"]] == [("python:S1192", 2), ("python:S3776", 1)]
    assert view["severities"] == [("CRITICAL", 1), ("MAJOR", 2), ("MINOR", 1)] and view["reopened"] == ["AY-4"]
