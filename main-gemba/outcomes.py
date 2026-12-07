"""Score the pilot on original intake deliverables and comparable, mature outcomes."""
from math import isfinite
from datetime import datetime, timezone

def _amount(value):
    if type(value) not in (int,float) or not isfinite(value) or value<0:
        raise ValueError("Nonnegative measured amount required")
    return value

def _instant(value):
    t=datetime.fromisoformat(value)
    if t.tzinfo is None: raise ValueError("Timezone required")
    return t.astimezone(timezone.utc)

def score(members, effort, *, as_of, coverage):
    """One effort entry per observed work interval. Splits allocate that interval exactly once."""
    observed=_instant(as_of)
    by_id={m["unit"]:m for m in members}
    if len(by_id)!=len(members) or not all(isinstance(k,str) and k for k in by_id):
        raise ValueError("Each original unit requires one declared ID")
    totals={"review":0.0,"hands_on":0.0,"tokens":0.0}
    seen=set()
    for e in effort:
        rid=e["receipt"]
        if rid in seen:raise ValueError("Duplicate effort receipt")
        seen.add(rid)
        share=e["allocation"]
        if not share or set(share)-by_id.keys() or abs(sum(_amount(n) for n in share.values())-1)>1e-9:
            raise ValueError("Shared work must be allocated exactly once among eligible units")
        for col in totals:totals[col]+=_amount(e[col])
        if e["review"]>e["hands_on"]:raise ValueError("Review is a subset of total human time")
    accepted=[];mature=[];reopened=[]
    for m in members:
        if "scope" not in m or not m["scope"]:raise ValueError("Register the original outcome at intake")
        if m["accepted_at"]:
            accepted_time=_instant(m["accepted_at"])
            ready=_instant(m["matures_at"])
            if accepted_time>observed or ready<accepted_time:raise ValueError("Invalid outcome window")
            accepted.append(m)
            if ready<=observed:
                mature.append(m)
                if m.get("reopened_at") and accepted_time<=_instant(m["reopened_at"])<=ready:
                    reopened.append(m)
    n=len(accepted)
    return {"eligible":len(members),"accepted":n,"mature":len(mature),"reopened":len(reopened),
            "review_per_unit":totals["review"]/n if n else None,"hands_on_per_unit":totals["hands_on"]/n if n else None,
            "tokens_per_unit":totals["tokens"]/n if n else None,"accept_rate":n/len(members) if members else None,
            "reopen_rate":len(reopened)/len(mature) if mature else None,"covered":bool(coverage)}

def compare(base,candidate,*,same_population,guardrails_passed,minimum=20,target=.20,absolute=None):
    """A relative cut in review minutes per accepted unit; with `absolute`, at most that many minutes instead (PRD 349)."""
    if not same_population or not all(x["covered"] and x["eligible"]>=minimum and x["accepted"] and
            x["mature"]==x["accepted"] for x in (base,candidate)) or not (base["review_per_unit"] or absolute is not None):
        return {"state":"insufficient evidence","review_reduction":None}
    if absolute is None:
        gain=1-candidate["review_per_unit"]/base["review_per_unit"]
        met=gain>=target-1e-12
    else:
        gain,met=None,candidate["review_per_unit"]<=absolute
    ok=guardrails_passed and met and candidate["hands_on_per_unit"]<=base["hands_on_per_unit"] and (
        candidate["accept_rate"]>=base["accept_rate"] and candidate["reopen_rate"]<=base["reopen_rate"])
    return {"state":"confirm on fresh cohort" if ok else "revise","review_reduction":gain}
