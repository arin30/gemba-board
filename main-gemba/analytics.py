"""Pure, scope-aware measurements. Reading a chart cannot dispatch or mutate work."""
import math
from pathlib import PurePosixPath


def _path(name):
    if not isinstance(name,str) or not name or '\x00' in name or '\\' in name:
        raise ValueError("File path must be a normalized project-relative POSIX path.")
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or str(p) != name or name == ".":
        raise ValueError("File path must be a normalized project-relative POSIX path.")
    return p


def _count(value):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<0:
        raise ValueError("Measures must be finite non-negative numbers.")
    return value


def pareto(rows, *, metric, expected_paths, folder=None):
    """One pre-scoped scan and analyzer revision per input. Unknown inventory yields partial coverage."""
    if metric not in ("cyclomatic", "cognitive"):
        raise ValueError("Choose an independently measured complexity metric.")
    expected = None if expected_paths is None else {_path(p) for p in expected_paths}
    folder_path = _path(folder) if folder else None
    observations = {}
    scope = None
    for row in rows:
        identity = tuple(row.get(k) for k in ("project", "revision", "analyzer"))
        if scope is None:
            scope = identity
        elif scope != identity:
            raise ValueError("One ranking requires one project, revision and analyzer.")
        p = _path(row["path"])
        if p in observations:
            raise ValueError("Repeated file in the scan revision.")
        if expected is not None and p not in expected:
            raise ValueError("File outside the declared revision manifest.")
        value = row.get(metric)
        observations[p] = None if value is None else _count(value)
    inventory = set(observations) if expected is None else expected
    if folder_path:
        inventory = {p for p in inventory if p.is_relative_to(folder_path) and p != folder_path}
    missing = sorted(str(p) for p in inventory if observations.get(p) is None)
    complete = expected is not None and not missing
    depth = len(folder_path.parts) if folder_path else 0
    groups = {}
    for p in inventory:
        value = observations.get(p)
        if value is None:
            continue
        # Files directly in the selected folder rank as themselves; deeper files rank under their subfolder.
        name = str(p) if len(p.parts) == depth+1 else "/".join(p.parts[:depth+1])+"/"
        groups[name] = groups.get(name,0)+value
    total = sum(groups.values())
    cumulative, ranked = 0, []
    for name,value in sorted(groups.items(), key=lambda item:(-item[1], item[0])):
        cumulative += value
        ranked.append({"name":name,"value":value,"share":value/total if complete and total else None,
                       "cumulative_share":cumulative/total if complete and total else None})
    return {"metric":metric,"coverage":"Complete" if complete else "Partial",
            "expected":len(inventory) if expected is not None else None,
            "measured":len(inventory)-len(missing),"missing":missing,"scope_total":total if complete else None,
            "rows":ranked}


def finding_pareto(findings, *, complete):
    """Count distinct new findings in one comparable scope/window; preserve named tails."""
    identities = {}
    for item in findings:
        if not item.get("id") or not item.get("rule"):
            raise ValueError("Each finding needs a stable ID and rule.")
        if item["id"] in identities and identities[item["id"]] != item["rule"]:
            raise ValueError("Conflicting rules for the same distinct finding.")
        identities[item["id"]] = item["rule"]
    groups = {}
    for rule in identities.values():
        groups[rule] = groups.get(rule,0)+1
    total, cumulative = len(identities), 0
    ranked = []
    for rule, count in sorted(groups.items(),key=lambda x:(-x[1],x[0])):
        cumulative += count
        ranked.append({"name":rule,"value":count,"share":count/total if complete else None,
                       "cumulative_share":cumulative/total if complete else None})
    return {"coverage":"Complete" if complete else "Partial",
            "scope_total":total if complete else None,"rows":ranked}

