"""The answers of the Measures pages "Usage" (page_api.UsageMeasures). measures_routes.py reads the data that the reader may see and gives it to these functions. They choose the words and
the numbers of each page. They read no database."""
from datetime import date

from gemba.pages.settings_overview import utc

DAY = 86400
WINDOWS = {300: "5 hours", 10080: "7 days", 43200: "month"}


def count(value):
    return f"{value:,}"


def short(value):
    """A large count in few characters: 1.2M, 340k, 512."""
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 10_000:
        return f"{value / 1000:.0f}k"
    return count(round(value))


def against(new, old, before):
    """The change of a count in words, for example "12% more than the 7 days before". "" when `old` is unknown."""
    if not old:
        return ""
    if new == old:
        return f"Same as {before}"
    return f"{round(abs(new - old) / old * 100)}% {'more' if new > old else 'less'} than {before}"


def day_name(day):
    """An ISO day as the board shows a day: '2026 Nov 6'."""
    return date.fromisoformat(day).strftime("%Y %b %-d")


def point(moment, value, note=""):
    return {"when": moment, "value": value, "mark": "usual", "note": note, "href": None}


def series(title, unit, points, empty):
    return {"title": title, "unit": unit, "points": points, "empty": empty}


def bar(name, value, text, href=None, tone="plain"):
    return {"name": name, "value": value, "text": text, "href": href, "tone": tone}


def number(label, value, change="", tone="plain"):
    return {"label": label, "value": value, "change": change, "tone": tone}


def daily(title, unit, days, empty):
    """A chart of one value for each day. `days` is (ISO day, value) in time order; a day with no value has no point."""
    return series(title, unit, [point(day_name(day), value) for day, value in days if value is not None], empty)


def last_weeks(days):
    """The sum of the newest 7 days and of the 7 days before them. `days` is (ISO day, value) in time order."""
    newest = date.fromisoformat(days[-1][0])
    age = [((newest - date.fromisoformat(day)).days, value) for day, value in days if value is not None]
    return sum(v for a, v in age if a < 7), sum(v for a, v in age if 7 <= a < 14)


# ---- Usage ----

def plan_bar(reading, titles):
    name = f"{titles.get(reading['tool'], reading['tool'])} · {WINDOWS.get(reading['window_minutes'], str(reading['window_minutes']) + ' minutes')}"
    if not reading["current"]:
        return bar(name, 0, "The plan window started again. No reading since then.")
    state, tone = ("At the limit · ", "danger") if reading["limited"] else ("Near the limit · ", "warning") if reading["warning"] else ("", "plain")
    return bar(name, reading["used_percent"], f"{state}{reading['used_percent']:g}% · starts again {utc(reading['resets_at'])}", tone=tone)


def usage_headline(plans, counted_week, titles):
    """The one sentence at the top: the plan that is at its limit, or near it, or that all is well. `counted_week` is
    the tokens that the autopilot counted for the last 7 days, or None before the first count."""
    readings = [r for r in (plans or {}).get("readings", []) if r["current"]]
    name = lambda r: f"{titles.get(r['tool'], r['tool'])} ({WINDOWS.get(r['window_minutes'], 'plan')})"
    limited, warned = [r for r in readings if r["limited"]], [r for r in readings if r["warning"]]
    if limited:
        return (f"{name(limited[0])} is at its plan limit. It starts no new work until {utc(limited[0]['resets_at'])}.", "bad")
    if warned:
        return f"{name(warned[0])} used {warned[0]['used_percent']:g}% of its plan. The limit is {plans['ceiling']:g}%.", "warning"
    if readings:
        return "All AI plans are below the warning level.", "good"
    if counted_week is not None:
        return f"The agent tools used {short(counted_week)} tokens in the last 7 days.", "plain"
    return "No usage reading yet.", "plain"


def tokens_of_tools(counted, days):
    """(ISO day, the tokens of all tools) for each of `days`, from the count of the autopilot (autopilot.tokens). A day
    before the first counted day is unknown, because the tools keep their records for a limited time."""
    by_day = {}
    for row in counted:
        by_day[row["day"]] = by_day.get(row["day"], 0) + row["tokens"]
    return [(day, None if day < min(by_day) else by_day.get(day, 0)) for day in days]


def counted_tokens(counted, days):
    """(tokens of each day, tokens of each tool in the last 7 days, the grey line) from the count of the autopilot."""
    tokens = tokens_of_tools(counted, days)
    by_tool = {}
    for row in counted:
        if row["day"] >= days[-7]:
            by_tool[row["tool"]] = by_tool.get(row["tool"], 0) + row["tokens"]
    detail = (f"Tokens counted {utc(max(row['observed'] for row in counted))} · input that was not read from the "
              "cache, and output · Antigravity keeps no record of its tokens")
    return tokens, by_tool, detail


def usage_bars(*, plans, by_tool, runs, titles):
    bars = []
    if plans and plans["readings"]:
        bars.append({"title": "Plans used now, by agent tool", "full": 100, "empty": "",
                     "bars": [plan_bar(r, titles) for r in plans["readings"]]})
    if by_tool:
        bars.append({"title": "Tokens by tool, last 7 days", "full": None, "empty": "",
                     "bars": [bar(titles.get(tool, tool), used, f"{short(used)} tokens")
                              for tool, used in sorted(by_tool.items(), key=lambda item: -item[1])]})
    bars.append({"title": "Agent runs by tool, last 14 days", "full": None,
                 "empty": "The agent runs of each tool appear here after the first agent run.",
                 "bars": [bar(titles.get(tool, tool), runs_, f"{runs_} {'run' if runs_ == 1 else 'runs'}") for tool, runs_ in runs]})
    return bars


def token_chart(tokens, first_count):
    """The tokens of each day. The newest day is the UTC day of now: it is not complete, so its point says so and the
    chart moves with the other numbers of the page."""
    known = [value for _, value in tokens if value is not None]
    scale, unit = (1_000_000, "million tokens") if max(known, default=0) >= 1_000_000 else (1, "tokens")
    chart = daily("Tokens per day", unit, [(day, None if value is None else round(value / scale, 2)) for day, value in tokens],
                  first_count)
    if tokens[-1][1] is not None:
        chart["points"][-1]["note"] = "today so far, not complete"
    return chart


def usage(*, days, plans, counted, runs, titles):
    """`days` is the last 14 UTC days as ISO days, the oldest first. `plans` is autopilot.usage() or None for a reader
    without the grant, `counted` is autopilot.tokens() for these days, `runs` is (tool, agent runs) of these days.
    `titles` is the name of each tool for people (autopilot.tool_titles()).

    The autopilot counts the tokens of its tools from their own records."""
    if counted:
        tokens, by_tool, detail = counted_tokens(counted, days)
    else:
        tokens, by_tool, detail = [(day, None) for day in days], {}, "The autopilot has no count of tokens yet."
    known = [value for _, value in tokens if value is not None]
    this_week, last_week = last_weeks(tokens)
    headline, tone = usage_headline(plans, this_week if counted else None, titles)
    return {
        "headline": headline, "tone": tone,
        "detail": detail,
        "numbers": [
            number("Tokens, last 7 days", short(this_week), against(this_week, last_week, "the 7 days before")),
            number("Tokens, last 14 days", short(sum(known))),
        ],
        "charts": [token_chart(tokens, "The tokens of each day appear here after the first count.")],
        "bars": usage_bars(plans=plans, by_tool=by_tool, runs=runs, titles=titles),
    }
