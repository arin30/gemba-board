"""The control charts of the code scan: new findings for each 1,000 lines, and complexity for each 1,000 lines."""
import math
from statistics import mean, median

from gemba.measures.chart_frame import exact, frame, index_labels, nice_ticks, plot_x, plot_y
from gemba.pages.settings_overview import when

# A u chart's trial limits need this many comparable analyses.
U_CHART_MIN = 20


def _u_limits(center, size):
    """A u chart's 3-sigma limits for one analysis of `size` thousand lines; the lower limit stops at zero."""
    sigma = math.sqrt(center / size)
    return max(0, center - 3 * sigma), center + 3 * sigma


def _trimmed_center(counts, sizes, rates):
    """The analyses inside the first limits and the center of them alone. An analysis outside the first limits is left
    out once, so one special cause does not hide itself."""
    center = sum(counts) / sum(sizes)
    kept = [i for i, (size, rate) in enumerate(zip(sizes, rates))
            if not center or _u_limits(center, size)[0] <= rate <= _u_limits(center, size)[1]]
    kept = kept or list(range(len(counts)))
    return kept, sum(counts[i] for i in kept) / sum(sizes[i] for i in kept)


def _u_chart_doubt(counts, sizes, kept, center):
    """Why the analyses in `kept` cannot have u-chart limits around `center`, or None when they can."""
    k = len(counts)
    if k < U_CHART_MIN:
        return f"{k} of the {U_CHART_MIN} analyses trial limits need"
    if len(kept) < U_CHART_MIN:
        return f"only {len(kept)} of {k} analyses fall inside the first limits, fewer than the {U_CHART_MIN} the checks need"
    if center == 0:
        return "no analysis has a new finding yet"
    z = [(counts[i] - center * sizes[i]) / math.sqrt(center * sizes[i]) for i in kept]
    df = len(z) - 1
    chi = sum(v * v for v in z)
    # The Wilson-Hilferty approximation of the chi-square distribution's 0.5% and 99.5% points.
    low, high = (df * (1 - 2 / (9 * df) + side * 2.576 * math.sqrt(2 / (9 * df))) ** 3 for side in (-1, 1))
    mean_z = sum(z) / len(z)
    spread = sum((v - mean_z) ** 2 for v in z)
    lag1 = sum((a - mean_z) * (b - mean_z) for a, b in zip(z, z[1:])) / spread if spread else 0
    bound = 2 / math.sqrt(len(z))
    if not low <= chi <= high:
        return (f"the counts vary {'more' if chi > high else 'less'} than a u chart assumes (Pearson chi-square "
                f"{chi:.1f} on {df} degrees of freedom, outside {low:.1f} to {high:.1f})")
    if abs(lag1) > bound:
        return f"consecutive analyses are correlated (lag-1 autocorrelation {lag1:.2f}, beyond ±{bound:.2f})"
    return None


def _step_lines(xs, limits, ticks):
    """The lower and upper limit lines. Each analysis has its own line count and so its own limits: each limit is a
    step centred on its analysis."""
    half = (xs[1] - xs[0]) / 2
    lines = []
    for name, side in (("Lower", 0), ("Upper", 1)):
        values = [pair[side] for pair in limits]
        if any(values):
            steps = " ".join(f"{max(xs[0], x - half)},{plot_y(v, ticks)} {min(xs[-1], x + half)},{plot_y(v, ticks)}"
                             for x, v in zip(xs, values))
            lines.append(dict(points=steps, y=plot_y(values[-1], ticks), label=f"{name} {values[-1]:.2f}"))
    return lines


def _u_chart_takeaway(reason, outside, labels, counts, sizes, rates, limits, center):
    k = len(labels)
    if reason:
        return (f"Run chart without control limits: {reason}. The latest analysis, {labels[-1]}, has {rates[-1]:.2f} "
                f"new findings per 1,000 lines; the rate across all {k} is {sum(counts) / sum(sizes):.2f}.")
    if outside:
        i = outside[-1]
        side, limit = ("above", limits[i][1]) if rates[i] > limits[i][1] else ("below", limits[i][0])
        return (f"Analyses outside their limits: {len(outside)} of {k}. The most recent, {labels[i]}, has "
                f"{counts[i]} new findings, {rates[i]:.2f} per 1,000 lines, {side} its {limit:.2f} limit; QA reviews "
                f"what that revision changed.")
    return (f"All {k} analyses are inside their trial limits around {center:.2f} new findings per 1,000 lines; "
            f"the latest, {labels[-1]}, has {rates[-1]:.2f}.")


def new_findings_chart(rows):
    """Distinct new Sonar findings per 1,000 lines of code (ncloc) at each analysis, from rows of
    [analysis time, new findings, ncloc or None]. None until two analyses have a line count.

    Trial u-chart limits come from these analyses. An analysis outside the first limits is left out of the center and
    the checks once, so one special cause does not hide itself. The limits are drawn only when there are at least
    U_CHART_MIN analyses, the rate is above zero, the counts vary as Poisson counts would (Pearson chi-square inside
    its 99% range) and consecutive analyses are not correlated (lag-1 autocorrelation within 2/sqrt(n)). Otherwise it
    is a run chart of the rates and the takeaway names the check that failed."""
    points = [(when(at), new, ncloc / 1000) for at, new, ncloc in rows if ncloc]
    if len(points) < 2:
        return None
    labels = [label for label, _, _ in points]
    counts = [new for _, new, _ in points]
    sizes = [size for _, _, size in points]
    rates = [c / n for c, n in zip(counts, sizes)]
    k = len(points)
    kept, center = _trimmed_center(counts, sizes, rates)
    reason = _u_chart_doubt(counts, sizes, kept, center)
    limits = [] if reason else [_u_limits(center, size) for size in sizes]
    ticks = nice_ticks(0, max(rates + [upper for _, upper in limits]))
    xs = [plot_x(i / (k - 1)) for i in range(k)]
    outside = [i for i in range(k) if limits and not limits[i][0] <= rates[i] <= limits[i][1]]
    bounds = limits or [(None, None)] * k
    marks = []
    table = []
    for i, (lower, upper) in enumerate(bounds):
        tip = f"{labels[i]} · {counts[i]} new in {exact(round(sizes[i] * 1000))} lines · {rates[i]:.2f} per 1,000 lines"
        if limits:
            tip += f" · limits {lower:.2f} to {upper:.2f}"
        marks.append(dict(x=xs[i], y=plot_y(rates[i], ticks), outside=i in outside, tip=tip))
        table.append(dict(at=labels[i], new=counts[i], lines=round(sizes[i] * 1000), rate=rates[i], lower=lower, upper=upper))
    takeaway = _u_chart_takeaway(reason, outside, labels, counts, sizes, rates, limits, center)
    unknown = len(rows) - k
    if unknown == 1:
        takeaway += " 1 analysis has no line count, so it is left out."
    elif unknown:
        takeaway += f" {unknown} analyses have no line count, so they are left out."
    return {**frame(ticks, y_title="New findings per 1,000 lines", x_title="Sonar analysis, in order (spacing is not to scale)",
                    x_labels=index_labels(labels), refs=[(f"Center {center:.2f}", center, False)] if limits else []),
            "first": labels[0], "last": labels[-1], "count": k, "limits": bool(limits), "marks": marks,
            "points": " ".join(f"{m['x']},{m['y']}" for m in marks), "limit_lines": _step_lines(xs, limits, ticks),
            "rows": table, "latest": {"x": marks[-1]["x"], "y": marks[-1]["y"], "label": f"{rates[-1]:.2f}"},
            "takeaway": takeaway}


# Cyclomatic and cognitive complexity get control charts, and a rise out of control files work for the agents
# (notices.route_complexity_signals).
COMPLEXITY = {"complexity": "Cyclomatic complexity", "cognitive_complexity": "Cognitive complexity"}
XMR_TEMPORARY = 10  # Temporary limits need this many points.
XMR_BASELINE = 20  # The limits are fixed from this many points.
# A documented change restarts the limits: (first day of the new period, the change). Add an entry in a reviewed pull
# request, for example after a refactor meant to lower complexity for good. The newest entry starts the period.
LIMITS_RESTART = []
# The signals that mean complexity rose. Only these file work; a fall is good news to record.
RISES = ("above the upper limit", "8 in a row above the center", "a rise beyond the moving-range limit")


def complexity_points(rows, metric):
    """(day, points per 1,000 lines) for each day the code changed, oldest first. rows are (day or analysis time,
    cyclomatic, cognitive, ncloc) in time order, so the last row of a day wins. A total grows with the code, so only the
    rate can be in control. A day with the same value and line count as the day before is the same code: it is left
    out, because it would only add moving ranges of zero."""
    column = 1 if metric == "complexity" else 2
    by_day = {}
    for row in rows:
        if row[column] is not None and row[3]:
            by_day[str(row[0])[:10]] = (row[column], row[3])
    points, previous = [], None
    for day in sorted(by_day):
        if by_day[day] != previous:
            value, ncloc = by_day[day]
            points.append((day, value / ncloc * 1000))
        previous = by_day[day]
    return points


def xmr_limits(values, ranges, minimum=XMR_TEMPORARY):
    """(why there are no limits or None, center, upper, lower, moving-range limit) from the baseline points: the first
    XMR_BASELINE points. Below `minimum` points there are no limits. The lower limit is never below 0."""
    if len(values) < minimum:
        return f"{len(values)} of the {minimum} points that temporary limits need", None, None, None, None
    baseline = values[:XMR_BASELINE]
    spread = median(ranges[:len(baseline) - 1])
    if spread == 0:
        return "most points did not move from the point before, so the spread is unknown", None, None, None, None
    center = mean(baseline)
    return None, center, center + 3.145 * spread, max(0, center - 3.145 * spread), 3.865 * spread


def _rising_run(signals):
    """(the rise signals of the newest point, the position of the first point of the unbroken run of rising points
    that ends there). The position is None when the newest point does not rise."""
    rises = [[s for s in point_signals if s in RISES] for point_signals in signals]
    if not rises[-1]:
        return [], None
    first = len(rises) - 1
    while first and rises[first - 1]:
        first -= 1
    return rises[-1], first


def xmr_signals(values, ranges, center, upper, lower, mr_upper):
    """The signals of each point: beyond a limit, the 8th or later in a row on one side of the center, or a move
    beyond the moving-range limit."""
    signals = []
    run, side = 0, 0
    for i, value in enumerate(values):
        here = (value > center) - (value < center)
        run = run + 1 if here and here == side else int(here != 0)
        side = here
        checks = [(value > upper, "above the upper limit"),
                  (value < lower, "below the lower limit"),
                  (run >= 8, f"8 in a row {'above' if here > 0 else 'below'} the center"),
                  (i > 0 and ranges[i - 1] > mr_upper,
                   f"a {'rise' if value > values[i - 1] else 'fall'} beyond the moving-range limit")]
        signals.append([text for found, text in checks if found])
    return signals


def _xmr_takeaway(reason, latest, signal, signals, limits, name, center, upper, lower):
    """The takeaway: a run chart without limits, a rise to fix, a fall to record, or the latest point inside."""
    if reason:
        return f"Run chart without control limits: {reason}. {latest}."
    if signal:
        return (f"{latest}: {' and '.join(signal['signals'])} ({limits}, {lower:.1f} to {upper:.1f}). "
                f"The agents get an item to bring {name.lower()} back inside the limits.")
    if signals[-1]:
        return (f"{latest}: {' and '.join(signals[-1])} ({limits}, {lower:.1f} to {upper:.1f}). {name} fell: "
                f"record the change that lowered it, then restart the limits from it.")
    earlier = sum(1 for s in signals if s)
    takeaway = f"{latest}, inside the {limits} of {lower:.1f} to {upper:.1f} around {center:.1f}."
    if earlier:
        takeaway += f" {earlier} earlier {'point signals' if earlier == 1 else 'points signal'}; the table names them."
    return takeaway


def complexity_chart(points, metric):
    """An XmR control chart of one complexity metric per 1,000 lines from complexity_points(); None below two points.

    The limits are Wheeler's robust XmR limits: the center is the mean of the baseline, the natural process limits are
    the center ± 3.145 times the median moving range and the moving-range limit is 3.865 times it. The median keeps one
    large jump from widening the limits. The baseline is the first XMR_BASELINE points since the newest LIMITS_RESTART
    day; until there are that many, the limits are temporary, and below XMR_TEMPORARY points it is a run chart. A point
    signals when it is beyond a limit, is the 8th or later in a row on one side of the center, or moved more than the
    moving-range limit from the point before. "signal" is the newest point's rise signals, with the first day of the
    unbroken run of rising points that ends there, or None."""
    start = max((day for day, _ in LIMITS_RESTART), default="")
    points = [(day, value) for day, value in points if day >= start]
    if len(points) < 2:
        return None
    name = COMPLEXITY[metric]
    days = [day for day, _ in points]
    values = [value for _, value in points]
    ranges = [abs(b - a) for a, b in zip(values, values[1:])]
    k = len(values)
    reason, center, upper, lower, mr_upper = xmr_limits(values, ranges)
    signals = [[] for _ in values] if reason else xmr_signals(values, ranges, center, upper, lower, mr_upper)
    rises, first = _rising_run(signals)
    signal = None
    if rises:
        signal = dict(metric=metric, name=name, start=days[first], day=days[-1], value=values[-1], signals=rises,
                      center=center, upper=upper, lower=lower, fixed=k >= XMR_BASELINE)
    limits = "fixed limits" if k >= XMR_BASELINE else f"temporary limits from {k} of {XMR_BASELINE} points"
    latest = f"The latest point, {days[-1]}, is {values[-1]:.1f} points per 1,000 lines"
    takeaway = _xmr_takeaway(reason, latest, signal, signals, limits, name, center, upper, lower)
    if start:
        takeaway += f" The limits restarted on {start}: {dict(LIMITS_RESTART)[start]}."
    bounds = [] if reason else [lower, upper]
    ticks = nice_ticks(min(values + bounds), max(values + bounds))
    refs = [] if reason else [(f"Upper {upper:.1f}", upper, True), (f"Center {center:.1f}", center, False),
                              (f"Lower {lower:.1f}", lower, True)]
    marks = []
    rows = []
    for i, (day, value) in enumerate(points):
        marks.append(dict(x=plot_x(i / (k - 1)), y=plot_y(value, ticks), outside=bool(signals[i]),
                          tip=f"{day} · {value:.1f} points per 1,000 lines" + "".join(f" · {s}" for s in signals[i])))
        rows.append(dict(day=day, value=value, moving_range=ranges[i - 1] if i else None, signals=signals[i]))
    return {**frame(ticks, y_title=f"{name} per 1,000 lines", x_title="Day the code changed, in order (spacing is not to scale)",
                    x_labels=index_labels(days), refs=refs),
            "metric": metric, "name": name, "first": days[0], "last": days[-1], "count": k, "limits": not reason,
            "center": center, "upper": upper, "lower": lower,
            "limits_text": limits, "mr_upper": mr_upper, "marks": marks, "points": " ".join(f"{m['x']},{m['y']}" for m in marks),
            "rows": rows, "signal": signal, "latest": {"x": marks[-1]["x"], "y": marks[-1]["y"], "label": f"{values[-1]:.1f}"},
            "takeaway": takeaway}
