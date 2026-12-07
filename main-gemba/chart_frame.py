"""Ticks, positions and reference lines of a chart, as the server computes them."""
import math

# The plot area of a line chart inside its 680 x 200 viewBox. The left margin holds the value
# ticks, the right margin the reference-line labels, the bottom margin the time ticks and axis title.
LINE = {"width": 680, "height": 200, "left": 60, "right": 586, "top": 28, "bottom": 160}


def nice_ticks(low, high, count=5, whole=False):
    """Round, evenly spaced values (a step of 1, 2 or 5 times a power of ten) from at or below low to at or above high.
    With whole, the step is at least 1, so a count never gets a tick such as 1.2."""
    if high <= low:
        high = low + 1
    raw = (high - low) / count
    power = 10 ** math.floor(math.log10(raw))
    step = next(s * power for s in (1, 2, 5, 10) if s * power >= raw)
    if whole:
        step = max(step, 1)
    first = math.floor(low / step) * step
    last = math.ceil(high / step - 1e-9) * step
    return [round(first + i * step, 10) for i in range(round((last - first) / step) + 1)]


def exact(value):
    """A value as recorded, with thousands separators, for tooltips and takeaways."""
    return f"{value:,.10g}"


def short(value):
    """A tick label narrow enough for the axis margin."""
    if abs(value) >= 1e6:
        return f"{value / 1e6:,.4g}M"
    if abs(value) >= 1e5:
        return f"{value / 1e3:,.4g}K"
    return exact(value)


def plot_y(value, ticks, box=LINE):
    low, high = ticks[0], ticks[-1]
    return round(box["bottom"] - (box["bottom"] - box["top"]) * (value - low) / (high - low), 2)


def plot_x(fraction, box=LINE):
    return round(box["left"] + (box["right"] - box["left"]) * fraction, 2)


def index_labels(labels):
    """(position, label) for the first, middle and last of evenly spaced points."""
    last = len(labels) - 1
    if last == 0:
        return [(0.5, labels[0])]
    return [(i / last, labels[i]) for i in sorted({0, last // 2, last})]


def frame(ticks, *, y_title, x_title, x_labels, refs=(), box=LINE):
    """What the axes() macro draws: value gridlines and ticks, time ticks, both axis titles and
    labelled reference lines. x_labels are (fraction of the width, label); refs are (label, value, dashed)."""
    return {"box": box, "y_title": y_title, "x_title": x_title,
            "y_ticks": [{"y": plot_y(t, ticks, box), "label": short(t)} for t in ticks],
            "x_ticks": [{"x": plot_x(f, box), "label": label,
                         "anchor": "start" if f == 0 else "end" if f == 1 else "middle"} for f, label in x_labels],
            "refs": [{"y": plot_y(value, ticks, box), "label": label, "dashed": dashed} for label, value, dashed in refs]}


# The plot area of a vertical bar chart: a deeper top margin keeps the tallest bar's value label clear of the
# value-axis title.
BARS = dict(LINE, height=220, top=44, bottom=180)


def bars(rows, *, y_title, x_title, names, refs=(), high=0, box=BARS):
    """Vertical bars of counts from zero for rows of (value, value label or None, tooltip), in order. A None value keeps its
    slot but draws no bar. names are (row index, label) for the bars named on the category axis. refs are labelled
    reference lines as in frame(); the value axis reaches at least high, so a line above every bar still shows."""
    ticks = nice_ticks(0, max([high] + [value for value, _, _ in rows if value is not None]), whole=True)
    slot = (box["right"] - box["left"]) / len(rows)
    width = round(min(24, slot * 0.6), 2)
    drawn = []
    for i, (value, label, tip) in enumerate(rows):
        if value is not None:
            x, top = round(box["left"] + slot * (i + 0.5), 2), plot_y(value, ticks, box)
            drawn.append({"x": x, "left": round(x - width / 2, 2), "width": width, "top": top,
                          "height": round(box["bottom"] - top, 2), "label": label, "tip": tip})
    return dict(frame(ticks, y_title=y_title, x_title=x_title, box=box, refs=refs,
                      x_labels=[((i + 0.5) / len(rows), label) for i, label in names]), bars=drawn)
