"""Read-only drilldowns for an authorized project."""
from contextlib import closing
from datetime import datetime, timedelta
from urllib.parse import urlencode

from gemba.measures.analytics import finding_pareto, pareto
from gemba.measures.chart_frame import bars, exact, plot_y
from gemba.measures.feeds import FINDING_SEVERITIES


def live_ranking(project,query,report):
    metric="cyclomatic" if query.get("metric")=="cyclomatic" else "cognitive"
    files=report.get("files")
    if files is None or not report.get("revision"): return None
    key="cognitive_complexity" if metric=="cognitive" else "complexity"
    total=report["metrics"].get(key)
    known=sum(r[metric] for r in files if r[metric] is not None)
    # A matching total alone cannot convert an unmeasured file into a measured zero.
    expected=[r["path"] for r in files] if total is not None and known==total else None
    ranking=rank_rows(project,query,"live",metric,files,expected,report["analysis_at"])
    ranking.update(revision=report.get("revision"),scan=report["analysis_id"],file_count=len(files),
                   project_points=total,measured_points=known)
    return ranking


def rank_rows(project,query,dataset,metric,files,expected,day):
    folder=query.get("folder","")[:500]
    search=query.get("q","")[:160]
    # Only offer folders in the authorized result; arbitrary input is never a filesystem path.
    folders = set()
    for r in files:
        parts = r["path"].split("/")
        folders.update("/".join(parts[:i]) for i in range(1, len(parts)))
    folder = folder if folder in folders else ""
    result = pareto(files, metric=metric, expected_paths=expected, folder=folder or None)
    ranked = result["rows"]
    scale = max((r["value"] for r in ranked), default=0)
    shown = [r for r in ranked if search.casefold() in r["name"].casefold()]
    page_size = 15
    raw_page = query.get("rank_page", "1")
    page = int(raw_page) if raw_page.isascii() and raw_page.isdecimal() and len(raw_page) <= 8 else 1
    pages = max(1, (len(shown) + page_size - 1) // page_size)
    page = min(pages, max(1, page))
    # Show all lists every matching entry in the table; the chart keeps the largest page_size bars.
    show_all = query.get("show") == "all" and pages > 1
    rows = shown if show_all else shown[(page-1)*page_size:page*page_size]
    after = [] if show_all else shown[page*page_size:]
    def link(**changes):
        fields = dict(area="QA", project=project, dataset=dataset, metric=metric, folder=folder, q=search)
        return "/measures?" + urlencode(fields | changes) + "#complexity"
    for row in rows:
        row["drill"] = link(folder=row["name"][:-1], q="") if row["name"].endswith("/") else None
    return dict(result, rows=rows, dataset=dataset, day=day, folder=folder, search=search, scale=scale,
                chart=_pareto_chart(result, rows[:page_size], y_title=f"{metric.capitalize()} complexity (points)",
                                    x_title="Folder or file, largest first", unit="points"), clear=link(q=""),
                matches=len(shown), pages=pages, page=page, parent=link(folder="", q=""),
                remaining=len(after), remaining_points=sum(r["value"] for r in after),
                show_all=show_all, all=link(show="all") if pages > 1 and not show_all else None, paged=link(),
                prev=link(rank_page=page-1) if page > 1 and not show_all else None,
                next=link(rank_page=page+1) if page < pages and not show_all else None)


# The wide left margin leaves room for the first bar's angled name.
PARETO = {"width": 680, "height": 280, "left": 96, "right": 586, "top": 44, "bottom": 170}
# The right axis. The dashed 80% line falls between its ticks, so its label never sits on a tick label.
CUMULATIVE = [0, 50, 100]


def _pareto_chart(result, rows, *, y_title, x_title, unit):
    """Vertical bars of the unit from zero, largest first, for one page of a ranking. With complete measurements a
    right axis carries the cumulative share of the whole scope, one point centred on each bar. None when no entry on
    the page has a bar to draw."""
    if not any(row["value"] for row in rows):
        return None
    ranked, total = result["rows"], result["scope_total"]
    shares = [f" · {row['share']:.1%} of all {unit} · {row['cumulative_share']:.1%} cumulative" if total is not None
              else " · share unknown, partial coverage" for row in rows]
    chart = bars([(row["value"], None, f"{row['name']} · {exact(row['value'])} {unit}{share}") for row, share in zip(rows, shares)],
                 y_title=y_title, x_title=x_title, names=[], box=PARETO)
    chart["legend"] = unit.capitalize()
    for bar, row in zip(chart["bars"], rows):
        short_name = row["name"].rstrip("/").rsplit("/", 1)[-1] + ("/" if row["name"].endswith("/") else "")
        bar["name"] = f"{short_name if len(short_name) <= 12 else short_name[:11] + '…'} ({exact(row['value'])})"
    if total is None:
        takeaway = (f"{ranked[0]['name']} has the most measured {unit} ({exact(ranked[0]['value'])}); "
                    f"shares are unknown because coverage is partial.")
        return dict(chart, cumulative=[], takeaway=takeaway)
    holding = next(i for i, row in enumerate(ranked, 1) if row["cumulative_share"] >= 0.8 - 1e-9)
    takeaway = (f"{holding} of {len(ranked)} entries hold 80% of the {exact(total)} {unit}; "
                f"{ranked[0]['name']} is largest at {ranked[0]['share']:.1%}.")
    return dict(chart, takeaway=takeaway, right_title=f"Cumulative share of all {exact(total)} {unit} (%)",
                right_ticks=[{"y": plot_y(t, CUMULATIVE, PARETO), "label": f"{t}%"} for t in CUMULATIVE],
                refs=[{"y": plot_y(80, CUMULATIVE, PARETO), "label": "80%", "dashed": True}],
                cumulative=[(bar["x"], plot_y(100*row["cumulative_share"], CUMULATIVE, PARETO))
                            for bar, row in zip(chart["bars"], rows)])


def findings_view(sonar):
    """The scanner of record's open findings at its latest analysis: counts by severity, the reopened ones, and a
    Pareto by rule of the findings first seen in the 30 days that end at the analysis (C-39). None until the feed has
    read the whole list of open findings."""
    findings = sonar.get("findings")
    if findings is None:
        return None
    analysis = datetime.fromisoformat(sonar["analysis_at"])
    new = [f for f in findings if timedelta(0) <= analysis - datetime.fromisoformat(f["first_seen"]) <= timedelta(days=30)]
    # The feed read every open finding, so the window's count is complete; each stable ID counts once.
    result = finding_pareto(new, complete=True)
    severities = [(s, sum(f["severity"] == s for f in findings)) for s in FINDING_SEVERITIES + (None,)]
    return dict(result, analysis_at=sonar["analysis_at"], branch=sonar["branch"], open=len(findings), new=len(new),
                severities=[(s or "Unknown", n) for s, n in severities if n],
                reopened=sorted(f["id"] for f in findings if f["status"] == "REOPENED"),
                chart=_pareto_chart(result, result["rows"][:15], y_title="New findings", x_title="Rule, largest first",
                                    unit="findings"))


def waiting_work(ledger, project, now):
    """Every request with an open queue visit: Ready, held, or moved on from Ready without a claim (parked,
    deferred, declined, back in triage), so held and cancelled visits stay visible. A visit starts at the first
    Ready, so a hold or a re-entry keeps its age; holds and re-entries are counted apart."""
    queue = []
    with closing(ledger._connect()) as db:
        for w in db.execute("SELECT id,title,owner,state FROM work WHERE project=? AND state NOT IN ('active','done')",
                            (project,)).fetchall():
            entries = [r[0] for r in db.execute("""SELECT created_at FROM events WHERE project=? AND work_id=?
                AND command='transition' AND json_extract(payload,'$.state')='ready' ORDER BY created_at""",
                                                (project, w["id"]))]
            if not entries and w["state"] != "ready":
                continue  # Held with no Ready: it is not waiting in the queue.
            ready = entries[0] if entries else None
            holds = db.execute("SELECT count(*) FROM events WHERE project=? AND work_id=? AND command='block' AND created_at>?",
                               (project, w["id"], ready or "")).fetchone()[0]
            age = (now - datetime.fromisoformat(ready)).total_seconds()/60 if ready else None
            queue.append(dict(w) | {"ready": ready, "age": age if age is not None and age >= 0 else None,
                                    "holds": holds, "reentries": max(0, len(entries)-1)})
    return sorted(queue, key=lambda w: (w["ready"] is None, w["ready"] or "", w["id"]))
