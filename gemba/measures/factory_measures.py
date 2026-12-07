"""The measures of the factory process, for the pages "Factory flow" and "Quality". Each function takes rows that a route file
reads from the board's database and returns numbers, charts or lines. No function here reads the database.

The rows (`rows` is a dict of these lists; each time is an ISO text):
- items: the requests of the project: id, state, created_at.
- moves: the state changes of these items, the oldest first: work_id, after (the new state), reason, at.
- sessions: the agent sessions: work_id, purpose, state, reason, started_at, updated_at.
- requests: the requests of the agents to the owner: work_id, state, created_at.
- alerts: the alerts of the factory itself: text, opened_at, closed_at.
- tokens: the tokens of all tools on each day: day, tokens.

The last part measures the result of each process improvement (improvement.py) for the Improvements page and the
autopilot.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
from math import exp, log
from statistics import mean, median

from gemba.work import improvement
from gemba.agents.autopilot import NOT_MERGED_YET, STALLED
from gemba.measures.measures import xmr_limits, xmr_signals
from gemba.pages.quality_page import chart, point

DAY = timedelta(days=1)
WINDOW = 30  # the days that the charts show
LIMITS_MINIMUM = 8  # a chart with fewer points has no limits
STUCK = timedelta(hours=6)  # a working session without a state change for this long is stuck
CYCLE_REVIEWS = 3  # an open item that went back to the builder this many times goes round in a cycle
SHORTEST = 0.01  # skewed_chart counts a shorter time as this time
READY_LIMIT = timedelta(days=2)  # a ready item that waits longer than this needs a look
ENDS = ("done", "duplicate", "declined", "deferred", "parked")
WASTE = ("duplicate", "declined")
APPROVED = "Approved"
CHANGES = "Changes requested"
GOAL_NOT_REACHED = "the goal of the item is not reached"  # the reason when the autopilot sends a merged item back
OPEN_SESSIONS = ("working", "needs_you", "finished")


def time_of(text):
    return datetime.fromisoformat(text)


def hours(span):
    return span.total_seconds() / 3600


def duration(hours_):
    """'45 min', '5 h' or '3 days'."""
    if hours_ < 1:
        return f"{hours_ * 60:.0f} min"
    return f"{hours_:.0f} h" if hours_ < 48 else f"{hours_ / 24:.0f} days"


def day_label(moment):
    return f"{moment:%b} {moment.day}"


def plural(number, one, many):
    return f"{number} {one if number == 1 else many}"


def first_entries(moves, state):
    """{item: the time it first moved to `state`}."""
    first = {}
    for move in moves:
        if move["after"] == state:
            first.setdefault(move["work_id"], time_of(move["at"]))
    return first


def deliveries(moves, start=None, end=None):
    """(item, time) of the delivery of each item, in the order of delivery, between start and end. The delivery is the
    first move to done. A move to done that the autopilot took back because the pull request was not merged
    (NOT_MERGED_YET) was not a delivery."""
    done = {}
    for move in moves:
        if move["after"] == "done":
            done.setdefault(move["work_id"], time_of(move["at"]))
        elif (move["reason"] or "").startswith(NOT_MERGED_YET):
            done.pop(move["work_id"], None)
    return sorted(((item, at) for item, at in done.items() if (start is None or at >= start) and (end is None or at < end)),
                  key=lambda pair: pair[1])


def per_day(times, now, days=WINDOW):
    """(day, count) for each of the last `days` days, today last, with 0 on a day without any."""
    first = (now - (days - 1) * DAY).date()
    counts = {first + i * DAY: 0 for i in range(days)}
    for moment in times:
        if moment.date() in counts:
            counts[moment.date()] += 1
    return [(day_label(day), n) for day, n in counts.items()]


def phases(values):
    """The phases of a measure over its whole history, the oldest first: (first position, limits), where limits are
    the center, upper, lower and moving-range limits of xmr_limits, or None. A phase takes its limits from its first
    20 points and keeps them until 8 or more points in a row fall on one side of its center (run_start). The next
    phase starts at the first point of this run."""
    result, first = [], 0
    while True:
        part = values[first:]
        ranges = [abs(b - a) for a, b in zip(part, part[1:])]
        reason, *limits = xmr_limits(part, ranges, minimum=LIMITS_MINIMUM)
        result.append((first, None if reason else limits))
        if reason:
            return result
        signals = xmr_signals(part, ranges, *limits)
        shift = run_start(signals)
        if shift is None:
            return result
        first += shift


def run_start(signals):
    """The first point of the first run of 8 or more points on one side of the center, from xmr_signals. A run that
    starts before point LIMITS_MINIMUM does not count: the phase before it would be too short to have limits."""
    in_run = False
    for i, found in enumerate(signals):
        eight = any(text.startswith("8 in a row") for text in found)
        if eight and not in_run and i - 7 >= LIMITS_MINIMUM:
            return i - 7
        in_run = eight
    return None


def phase_points(points, limits, changed):
    """The (label, value, note) points of one phase as chart points. A point outside the limits is unusual. The first
    point of a phase after a change is marked "change"."""
    values = [value for _, value, _ in points]
    ranges = [abs(b - a) for a, b in zip(values, values[1:])]
    signals = xmr_signals(values, ranges, *limits) if limits else [[] for _ in points]
    marked = []
    for (label, value, note), found in zip(points, signals):
        found = [text for text in found if not text.endswith("moving-range limit")]
        marked.append(point(label, value, "; ".join(filter(None, [note, *found])), bool(found)))
    if changed:
        marked[0] |= {"mark": "change", "note": "; ".join(filter(None, [points[0][2], "the normal range changed"]))}
    return marked


def control_chart(title, unit, points, shown=None):
    """An XmR control chart of (label, value, note) points: the whole history of a measure, the oldest first. The
    chart shows the newest `shown` points (all of them with None), each with the limits of its phase (phases()).
    A history with fewer than LIMITS_MINIMUM points, or without spread, gives a plain run chart."""
    split = phases([value for _, value, _ in points])
    ends = [first for first, _ in split[1:]] + [len(points)]
    marked, ranges = [], []
    for number, ((first, limits), end) in enumerate(zip(split, ends)):
        marked += phase_points(points[first:end], limits, number > 0)
        if limits:
            ranges.append({"first": first, "last": end - 1, "lower": limits[2], "centre": limits[0],
                           "upper": limits[1], "outside": 0})
    start = len(points) - (len(points) if shown is None else min(shown, len(points)))
    window = marked[start:]
    first, limits = split[-1]
    return {"title": title, "unit": unit, "points": window, "ranges": shown_ranges(ranges, start, window),
            "since": f"Normal range since {points[first][0]}" if limits else None}


def shown_ranges(ranges, start, window):
    """The ranges of the phases that reach into the window, with positions that count from the `start` of the
    window and the number of unusual points in the window."""
    shown = []
    for each in ranges:
        if each["last"] >= start:
            first, last = max(each["first"], start) - start, each["last"] - start
            outside = sum(p["mark"] == "unusual" for p in window[first:last + 1])
            shown.append(each | {"first": first, "last": last, "outside": outside})
    return shown


def skewed_chart(title, unit, points, shown=None):
    """control_chart for times. A few times are very long, so the limits come from the logarithm of each time and go
    back to times after. Without this, the few long times put most of the short times outside the limits. The scale
    starts at the time SHORTEST (log 0), so that no value is below 0 and the lower limit can floor at 0."""
    chart = control_chart(title, unit, [(label, log(max(value, SHORTEST) / SHORTEST), note) for label, value, note in points],
                          shown)
    for each, (_, value, _) in zip(chart["points"], points[len(points) - len(chart["points"]):]):
        each["value"] = round(value, 2)
    for each in chart["ranges"]:
        each |= {name: round(SHORTEST * exp(each[name]), 2) for name in ("lower", "centre", "upper")}
    return chart


def item_chart(title, unit, rows, start, skewed=False):
    """A control chart of one point for each item, from (time, value, item) rows. It shows the points from `start`."""
    make = skewed_chart if skewed else control_chart
    return make(title, unit, [(day_label(at), value, f"GF-{item}") for at, value, item in rows],
                sum(at >= start for at, _, _ in rows))


def lead_times(moves, start=None, end=None):
    """(time of delivery, days from the first move to ready to done, item) of each delivered item."""
    ready = first_entries(moves, "ready")
    return [(at, hours(at - ready[item]) / 24, item) for item, at in deliveries(moves, start, end)
            if item in ready and ready[item] <= at]


def build_ends(sessions, moves):
    """{item: the times that end a build of it}: each approved review and the first move to done."""
    ends = {}
    for s in sessions:
        if s["purpose"] == "review" and s["reason"] == APPROVED:
            ends.setdefault(s["work_id"], []).append(time_of(s["updated_at"]))
    for item, at in deliveries(moves):
        ends.setdefault(item, []).append(at)
    return ends


def build_times(sessions, moves, start=None):
    """(end, hours, item) of each build that ended after `start`: from the start of the build to the first end after
    it (build_ends), in the order of the ends. A build without an end yet is left out. No start: every build."""
    ends = build_ends(sessions, moves)
    result = []
    for s in sessions:
        began = time_of(s["started_at"])
        later = [at for at in ends.get(s["work_id"], []) if at > began]
        if s["purpose"] == "build" and later and (start is None or min(later) >= start):
            result.append((min(later), hours(min(later) - began), s["work_id"]))
    return sorted(result)


def every_day(times, now):
    """(day, count) for each day from the day of the first time to today: per_day over the whole history."""
    return per_day(times, now, (now.date() - min(times).date()).days + 1 if times else 1)


def flow_charts(rows, now):
    """The four control charts of the factory process. Each takes its limits from the whole history and shows the
    last WINDOW days. A chart needs two points."""
    start = now - WINDOW * DAY
    delivered = [at for _, at in deliveries(rows["moves"])]
    asked = [time_of(r["created_at"]) for r in rows["requests"]]
    charts = [
        control_chart("Items delivered per day", "items", [(day, n, "") for day, n in every_day(delivered, now)], WINDOW),
        item_chart("Lead time of each item: ready to done", "days", lead_times(rows["moves"]), start, skewed=True),
        item_chart("Build time of each build: start to approval", "hours",
                   build_times(rows["sessions"], rows["moves"]), start, skewed=True),
        control_chart("Requests to you per day", "requests", [(day, n, "") for day, n in every_day(asked, now)], WINDOW),
    ]
    return [c for c in charts if len(c["points"]) > 1]


def big_number(label, value, before, words, better):
    """A big number with its change against the time before. `words` turns a value into text. `better` is "more"
    when a rise is good and "less" when a fall is good. A value that is not known is None."""
    if value is None:
        return {"label": label, "value": "None yet", "change": "", "tone": "plain"}
    if before is None or round(value, 2) == round(before, 2):
        change = "" if before is None else "Same as the time before"
        return {"label": label, "value": words(value), "change": change, "tone": "plain"}
    rose = value > before
    return {"label": label, "value": words(value), "change": f"{'Up' if rose else 'Down'} from {words(before)}",
            "tone": "good" if rose == (better == "more") else "bad"}


def share(part, whole):
    return part / whole if whole else None


def tokens_per_item(tokens, start, end, delivered):
    """The tokens of the days from start to end for each delivered item; None when the token data does not cover
    the days or nothing was delivered."""
    days = [r["day"] for r in tokens]
    if not delivered or not days or min(days) > start.date().isoformat():
        return None
    return sum(r["tokens"] for r in tokens if start.date().isoformat() <= r["day"] < end.date().isoformat()) / delivered


def week_numbers(rows, start, end):
    """The numbers of one week: delivered, median lead time, owner requests and tokens for each delivered item."""
    delivered = len(deliveries(rows["moves"], start, end))
    lead = [days for _, days, _ in lead_times(rows["moves"], start, end)]
    asked = sum(start <= time_of(r["created_at"]) < end for r in rows["requests"])
    return {"delivered": delivered, "lead": median(lead) if lead else None,
            "asked": share(asked, delivered), "tokens": tokens_per_item(rows["tokens"], start, end, delivered)}


def flow_numbers(rows, now):
    """The big numbers of the last 7 days against the 7 days before."""
    this, last = week_numbers(rows, now - 7 * DAY, now), week_numbers(rows, now - 14 * DAY, now - 7 * DAY)
    numbers = [
        big_number("Items delivered in 7 days", this["delivered"], last["delivered"], str, "more"),
        big_number("Median lead time: ready to done", this["lead"], last["lead"], lambda d: duration(d * 24), "less"),
        big_number("Requests to you for each delivered item", this["asked"], last["asked"], lambda n: f"{n:.1f}", "less"),
    ]
    if this["tokens"] is not None:
        numbers.append(big_number("Tokens for each delivered item", this["tokens"], last["tokens"],
                                  lambda n: f"{n / 1e6:.1f} M" if n >= 1e6 else f"{n / 1000:,.0f}k", "less"))
    return numbers


def line(ok, text, href=None):
    return {"ok": ok, "text": text, "href": href}


def stuck_line(sessions, now):
    """Red when an agent session stopped before it finished, or works without a state change for STUCK."""
    stuck = sorted({s["work_id"] for s in sessions if s["state"] in OPEN_SESSIONS and (
        s["reason"] == STALLED or s["state"] == "working" and now - time_of(s["updated_at"]) > STUCK)})
    if not stuck:
        return line(True, "No agent is stuck.")
    names = ", ".join(f"GF-{item}" for item in stuck[:3])
    return line(False, f"Stuck: {names}. The agent stopped, or had no progress for {duration(hours(STUCK))}.",
                f"/work/{stuck[0]}")


def cycle_line(items, sessions):
    """Red when an open item went back from review to the builder CYCLE_REVIEWS times or more."""
    active = {i["id"] for i in items if i["state"] == "active"}
    returns = Counter(s["work_id"] for s in sessions
                      if s["purpose"] == "review" and s["reason"].startswith(CHANGES) and s["work_id"] in active)
    looping = sorted(item for item, n in returns.items() if n >= CYCLE_REVIEWS)
    if not looping:
        return line(True, "No item goes round between build and review.")
    return line(False, f"GF-{looping[0]} went back to the builder {returns[looping[0]]} times.", f"/work/{looping[0]}")


def delivery_line(moves, now):
    """Red when the time since the last delivery is more than 3 times the usual gap, and more than 12 hours."""
    times = [at for _, at in deliveries(moves)]
    if not times:
        return line(False, "No item was delivered yet.")
    quiet = hours(now - times[-1])
    gaps = [hours(b - a) for a, b in zip(times, times[1:])]
    if not gaps:
        return line(True, f"The last delivery was {duration(quiet)} ago.")
    usual = median(gaps)
    return line(quiet <= max(3 * usual, 12),
                f"The last delivery was {duration(quiet)} ago. The usual gap is {duration(usual)}.")


def requests_line(requests, now):
    waiting = sorted(time_of(r["created_at"]) for r in requests if r["state"] == "open")
    if not waiting:
        return line(True, "No request waits for you.", "/?view=actions")
    return line(False, f"{plural(len(waiting), 'request waits', 'requests wait')} for you. The oldest is "
                       f"{duration(hours(now - waiting[0]))} old.", "/?view=actions")


def alerts_line(alerts):
    open_ = [a for a in alerts if not a["closed_at"]]
    if not open_:
        return line(True, "No factory alert is open.", "/alerts")
    return line(False, f"{plural(len(open_), 'factory alert is', 'factory alerts are')} open.", "/alerts")


def ready_line(items, moves, now):
    """The ready item that waits the longest. Red when it waits longer than READY_LIMIT."""
    entered = {move["work_id"]: time_of(move["at"]) for move in moves if move["after"] == "ready"}  # the last entry
    waiting = sorted((entered.get(i["id"], time_of(i["created_at"])), i["id"]) for i in items if i["state"] == "ready")
    if not waiting:
        return line(True, "No item waits to start.")
    since, item = waiting[0]
    return line(now - since <= READY_LIMIT, f"The oldest ready item, GF-{item}, waits for {duration(hours(now - since))}.",
                f"/work/{item}")


def health(rows, now):
    """The status sentence, its tone and the health lines of the factory."""
    lines = [stuck_line(rows["sessions"], now), cycle_line(rows["items"], rows["sessions"]),
             delivery_line(rows["moves"], now), requests_line(rows["requests"], now), alerts_line(rows["alerts"]),
             ready_line(rows["items"], rows["moves"], now)]
    red = sum(not each["ok"] for each in lines)
    week = len(deliveries(rows["moves"], now - 7 * DAY))
    if red:
        return f"Needs a look: {plural(red, 'check is', 'checks are')} red.", "bad", lines
    return f"The factory moves: {plural(week, 'item', 'items')} delivered in 7 days, and nothing is stuck.", "good", lines


def percent(part, whole):
    return f"{part / whole:.0%}" if whole else ""


def waste_line(items, now):
    """The share of the items of the last WINDOW days that are now a duplicate or declined."""
    arrived = [i for i in items if time_of(i["created_at"]) >= now - WINDOW * DAY]
    if not arrived:
        return f"No new item in the last {WINDOW} days."
    waste = sum(i["state"] in WASTE for i in arrived)
    return (f"In the last {WINDOW} days, {percent(waste, len(arrived))} of the "
            f"{plural(len(arrived), 'new item', 'new items')} were duplicates or declined.")


def in_out(items, moves, now, weeks=6):
    """A table of the last `weeks` weeks, the newest first: the items that arrived and the items that left, by how
    they left. "Waste" is the share of the arrivals that are now a duplicate or declined."""
    def week_of(moment):
        return moment.date() - timedelta(days=moment.weekday())

    newest = week_of(now)
    counts = {newest - timedelta(weeks=i): Counter() for i in range(weeks)}
    for item in items:
        week = week_of(time_of(item["created_at"]))
        if week in counts:
            counts[week]["arrived"] += 1
            counts[week]["waste"] += item["state"] in WASTE
    for end in ENDS:
        for at in first_entries(moves, end).values():
            if week_of(at) in counts:
                counts[week_of(at)][end] += 1
    return {"title": "Work in and out", "line": waste_line(items, now),
            "head": ["Week of", "In", "Done", "Duplicate", "Declined", "Deferred", "Parked", "Waste"],
            "rows": [[day_label(week), str(c["arrived"]), *(str(c[end]) for end in ENDS), percent(c["waste"], c["arrived"])]
                     for week, c in counts.items()]}


def first_starts(sessions, purpose):
    """{item: the start of its first session of this purpose}."""
    first = {}
    for s in sorted(sessions, key=lambda s: s["started_at"]):
        if s["purpose"] == purpose:
            first.setdefault(s["work_id"], time_of(s["started_at"]))
    return first


def stages(rows, now):
    """Bars of the mean time that the items delivered in the last WINDOW days spent in each stage."""
    moves, sessions = rows["moves"], rows["sessions"]
    arrived = {i["id"]: time_of(i["created_at"]) for i in rows["items"]}
    ready, build, review = first_entries(moves, "ready"), first_starts(sessions, "build"), first_starts(sessions, "review")
    done = dict(deliveries(moves, now - WINDOW * DAY))
    bars = []
    for name, begins, ends in (("Triage and plan", arrived, ready), ("Waiting ready", ready, build),
                               ("Build", build, review), ("Review and merge", review, done)):
        spans = [hours(ends[i] - begins[i]) for i in done if i in begins and i in ends and ends[i] >= begins[i]]
        if spans:
            bars.append({"name": name, "value": round(mean(spans), 1), "href": None, "tone": "plain",
                         "text": f"{duration(mean(spans))} · {plural(len(spans), 'item', 'items')}"})
    return {"title": "Where the time goes", "full": None, "bars": bars,
            "empty": f"No item was delivered in the last {WINDOW} days."}


def first_reviews(sessions):
    """(start, approved, item) of the first review of each item that approved or asked for changes, oldest first. The
    start, because an answer of the owner later changes the updated_at of a review that asked for changes."""
    first = {}
    for s in sorted(sessions, key=lambda s: s["started_at"]):
        if s["purpose"] == "review" and (s["reason"] == APPROVED or s["reason"].startswith(CHANGES)):
            first.setdefault(s["work_id"], (time_of(s["started_at"]), s["reason"] == APPROVED, s["work_id"]))
    return sorted(first.values())


def rework(sessions, moves, start, end=None):
    """(time of delivery, the reviews that asked for changes, item) of each item delivered between start and end."""
    changes = Counter(s["work_id"] for s in sessions if s["purpose"] == "review" and s["reason"].startswith(CHANGES))
    return [(at, changes[item], item) for item, at in deliveries(moves, start, end)]


def change_failure(moves, start, end):
    """(failures, deliveries) between start and end. A failure is a done item that moved away from done again, or an
    item that merged but did not reach its goal. Such a merge counts as a delivery too. When the autopilot moves a
    done item back because its pull request is not merged (NOT_MERGED_YET), the item was never delivered: no failure."""
    state = {}
    failed = missed_merges = 0
    for move in moves:
        before, state[move["work_id"]] = state.get(move["work_id"]), move["after"]
        if not start <= time_of(move["at"]) < end:
            continue
        missed = GOAL_NOT_REACHED in (move["reason"] or "")  # to On hold before 2026-12-02, to New requests after
        missed_merges += missed
        failed += (before == "done" and not (move["reason"] or "").startswith(NOT_MERGED_YET)) or missed
    return failed, len(deliveries(moves, start, end)) + missed_merges


def quality_numbers(rows, now):
    """The first-time pass rate and the rework of 7 days, and the change failure of 30 days, against the time before."""
    def pass_rate(start, end):
        passed = [ok for at, ok, _ in first_reviews(rows["sessions"]) if start <= at < end]
        return share(sum(passed), len(passed))

    def rework_rate(start, end):
        counts = [n for _, n, _ in rework(rows["sessions"], rows["moves"], start, end)]
        return mean(counts) if counts else None

    def failure(start, end):
        return share(*change_failure(rows["moves"], start, end))

    week, fortnight, month, two_months = (now - n * DAY for n in (7, 14, WINDOW, 2 * WINDOW))
    return [
        big_number("Builds approved on the first review", pass_rate(week, now), pass_rate(fortnight, week),
                   lambda n: f"{n:.0%}", "more"),
        big_number("Change requests for each delivered item", rework_rate(week, now), rework_rate(fortnight, week),
                   lambda n: f"{n:.1f}", "less"),
        big_number(f"Deliveries that failed, {WINDOW} days", failure(month, now), failure(two_months, month),
                   lambda n: f"{n:.0%}", "less"),
    ]


def quality_charts(rows, now):
    """The control charts of first-time review passes for each day and of the rework of each delivered item. Each
    takes its limits from the whole history and shows the last WINDOW days. A chart needs two points."""
    start = now - WINDOW * DAY
    days = {}
    for at, approved, _ in first_reviews(rows["sessions"]):
        days.setdefault(at.date(), []).append(approved)
    charts = [
        control_chart("Builds approved on the first review, each day", "%",
                      [(day_label(day), 100 * sum(ok) / len(ok), f"{sum(ok)} of {len(ok)}") for day, ok in days.items()],
                      sum(day >= start.date() for day in days)),
        item_chart("Change requests for each delivered item", "requests",
                   rework(rows["sessions"], rows["moves"], None), start),
    ]
    for each in charts[0]["ranges"]:
        each["upper"] = min(each["upper"], 100)  # A share is never above 100%.
    return [c for c in charts if len(c["points"]) > 1]


# ---- the result of a process improvement ----

VERDICT_POINTS = 20  # the points after a change that its result needs
UNITS = {"lead_time": "days", "rework": "change requests", "tokens": "tokens", "requests": "requests"}
SKEWED = ("lead_time", "tokens")  # a few very large values: the limits are on the log scale, as in skewed_chart


def measure_points(measure, rows, now):
    """(time, value, note) of each point of a measure of improvement.MEASURES, the oldest first. Each delivered item is
    one point. For tokens, each complete day with a delivery is one point: the tokens of the day for each item that
    was delivered on that day."""
    if measure == "lead_time":
        return [(at, days, f"GF-{item}") for at, days, item in lead_times(rows["moves"])]
    if measure == "rework":
        return [(at, n, f"GF-{item}") for at, n, item in rework(rows["sessions"], rows["moves"], None)]
    delivered = deliveries(rows["moves"])
    if measure == "requests":
        asked = Counter(r["work_id"] for r in rows["requests"])
        return [(at, asked[item], f"GF-{item}") for item, at in delivered]
    # shortcut: a day counts at its start, so the day of a change counts before the change; use hours when the
    # token counts have them.
    items = Counter(at.date().isoformat() for _, at in delivered)
    return [(datetime.fromisoformat(r["day"]).replace(tzinfo=timezone.utc), r["tokens"] / items[r["day"]],
             plural(items[r["day"]], "item", "items")) for r in rows["tokens"]
            if items[r["day"]] and r["day"] < now.date().isoformat()]


def scaled(measure, value):
    """The value on the scale of the limits: the log scale of skewed_chart for a SKEWED measure."""
    return log(max(value, SHORTEST) / SHORTEST) if measure in SKEWED else value


def measure_result(measure, title, points, changed):
    """(result, chart) of one measure around a change that was delivered at `changed`. The normal range is the range
    of the last phase before the change (phases). The first VERDICT_POINTS points after the change are compared with
    it. The result is Better when they go below the range (a point below the lower limit, or 8 in a row below the
    center) and never above it, Worse in the opposite case, and No clear change in the other cases."""
    before = [p for p in points if p[0] < changed]
    after = [p for p in points if p[0] >= changed][:VERDICT_POINTS]
    first, limits = phases([scaled(measure, value) for _, value, _ in before])[-1]
    if limits is None:
        return "Not enough history", None
    later = [scaled(measure, value) for _, value, _ in after]
    signals = " ".join(" ".join(found) for found in xmr_signals(later, [abs(b - a) for a, b in zip(later, later[1:])],
                                                                *limits))
    higher, lower = "above" in signals, "below" in signals
    if len(after) < VERDICT_POINTS:
        result = f"Measuring ({len(after)} of {VERDICT_POINTS})"
    elif lower != higher:
        result = "Better" if lower else "Worse"
    else:
        result = "No clear change"
    return result, before_after_chart(measure, title, before[first:][-VERDICT_POINTS:], after, limits)


def before_after_chart(measure, title, before, after, limits):
    """A chart of the points before and after a change, with the normal range from before the change. The first point
    after the change is marked "change"."""
    def marked(points):
        return phase_points([(day_label(at), scaled(measure, value), note) for at, value, note in points], limits, False)

    shown = marked(before) + marked(after)
    for each, (_, value, _) in zip(shown, before + after):
        each["value"] = round(value, 2)
    if after:
        first = shown[len(before)]
        first |= {"mark": "change", "note": "; ".join(filter(None, ["the change was delivered", first["note"]]))}
    center, upper, lower = (round(SHORTEST * exp(x), 2) if measure in SKEWED else x for x in limits[:3])
    return chart(title, UNITS[measure], shown, (lower, center, upper))


def verdict(measure, changed, rows, now):
    """The result of an improvement and its charts. `measure` is the key that the improvement names (None: no measure),
    and `changed` is the delivery of its change (None: not delivered yet). Lead time is the guard: a change that makes
    lead time worse is Worse, whatever its own measure does. An improvement without a measure has the guard only."""
    if changed is None:
        return {"result": "Not delivered yet", "charts": []}
    measure = measure or "lead_time"
    result, own = measure_result(measure, improvement.MEASURES[measure], measure_points(measure, rows, now), changed)
    charts = [own]
    if measure != "lead_time":
        guard, guard_chart = measure_result("lead_time", "Lead time (the guard)",
                                            measure_points("lead_time", rows, now), changed)
        charts.append(guard_chart)
        if guard == "Worse":
            result = "Worse"
    return {"result": result, "charts": [c for c in charts if c]}


def verdicts(work, rows, now):
    """{item: verdict} of each improvement in `work`, the items of one project."""
    delivered = dict(deliveries(rows["moves"]))
    return {w["id"]: verdict(improvement.measure_of(w["detail"]), delivered.get(w["id"]), rows, now)
            for w in work if improvement.is_improvement(w)}
