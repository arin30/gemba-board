import pytest
from gemba.measures.outcomes import score, compare

def test_splits_and_abandoned_labor():
    members=[dict(unit=str(i),scope="accepted deliverable",accepted_at="2026-11-01T00:00:00Z",matures_at="2026-11-02T00:00:00Z") for i in range(20)]
    inp=dict(as_of="2026-11-03T00:00:00Z",coverage=True)
    def entries(pieces):
        return [dict(receipt=f"{m['unit']}-{i}",review=10/pieces,hands_on=15/pieces,tokens=20/pieces,
                     allocation={m["unit"]:1}) for m in members for i in range(pieces)]
    old=score(members,entries(1),**inp)
    assert old==score(members,entries(2),**inp)
    assert old["hands_on_per_unit"]==15 and old["review_per_unit"]==10
    new=score(members+[dict(unit="abandoned",scope="issue",accepted_at=None)],
              entries(1)+[dict(receipt="k",review=1,hands_on=5,tokens=12,allocation={"abandoned":1})],**inp)
    assert new["eligible"]==21 and new["accepted"]==20 and new["hands_on_per_unit"]==15.25
    assert compare(old,{**old,"review_per_unit":8},same_population=True,guardrails_passed=True)["state"]=="confirm on fresh cohort"
    assert compare(old,{**old,"hands_on_per_unit":16,"review_per_unit":7},same_population=True,guardrails_passed=True)["state"]=="revise"
    assert compare(old,{**old,"mature":19},same_population=True,guardrails_passed=True)["state"]=="insufficient evidence"
    with pytest.raises(ValueError):
        score(members,entries(1)+entries(1),**inp)

def test_a_cohort_confirms_only_with_a_20_percent_review_cut_and_every_guardrail_held():
    members=[dict(unit=str(i),scope="accepted deliverable",accepted_at="2026-11-01T00:00:00Z",matures_at="2026-11-02T00:00:00Z") for i in range(20)]
    labor=[dict(receipt=m["unit"],review=10,hands_on=15,tokens=20,allocation={m["unit"]:1}) for m in members]
    old=score(members,labor,as_of="2026-11-03T00:00:00Z",coverage=True)
    assert old["accept_rate"]==1 and old["reopen_rate"]==0
    def state(**candidate):
        return compare(old,{**old,**candidate},same_population=True,guardrails_passed=True)["state"]

    assert state(review_per_unit=8)=="confirm on fresh cohort"
    assert state(review_per_unit=8.01)=="revise"   # a 19.9% cut is short of 20%
    assert state(review_per_unit=7,accept_rate=0.95)=="revise"
    assert state(review_per_unit=7,reopen_rate=0.05)=="revise"
    assert compare(old,{**old,"review_per_unit":7},same_population=True,guardrails_passed=False)["state"]=="revise"

def test_a_merged_effort_keeps_each_original_acceptance():
    members=[dict(unit="first",scope="retry budget",accepted_at="2026-11-01T00:00:00Z",matures_at="2026-11-02T00:00:00Z"),
             dict(unit="second",scope="retry metrics",accepted_at=None)]
    merged=[dict(receipt="merged",review=4,hands_on=10,tokens=30,allocation={"first":0.5,"second":0.5})]
    result=score(members,merged,as_of="2026-11-03T00:00:00Z",coverage=True)
    assert (result["eligible"],result["accepted"],result["accept_rate"])==(2,1,0.5)
    assert result["hands_on_per_unit"]==10

def test_a_cohort_with_no_accepted_original_gives_no_decision():
    # PRD 349: a zero accepted denominator prevents a relative-benefit decision.
    members=[dict(unit=str(i),scope="accepted deliverable",accepted_at=None) for i in range(20)]
    labor=[dict(receipt=m["unit"],review=10,hands_on=15,tokens=20,allocation={m["unit"]:1}) for m in members]
    none_accepted=score(members,labor,as_of="2026-11-03T00:00:00Z",coverage=True)
    assert none_accepted["accepted"]==0 and none_accepted["review_per_unit"] is None and none_accepted["hands_on_per_unit"] is None

    accepted=[dict(m,accepted_at="2026-11-01T00:00:00Z",matures_at="2026-11-02T00:00:00Z") for m in members]
    baseline=score(accepted,labor,as_of="2026-11-03T00:00:00Z",coverage=True)
    assert compare(baseline,none_accepted,same_population=True,guardrails_passed=True)=={
        "state":"insufficient evidence","review_reduction":None}
    assert compare(none_accepted,baseline,same_population=True,guardrails_passed=True)=={
        "state":"insufficient evidence","review_reduction":None}
