import pytest
from gemba.work.ledger import Ledger, LedgerConflict
from gemba.work.personal import revise

def test_edit_reopen_preserve_evidence_and_owner(tmp_path):
    l=Ledger(tmp_path/"test.sqlite")
    w=l.capture("P","owner","1","Old title",kind="todo")
    with pytest.raises(LedgerConflict):revise(l,"P","other","2",w["id"],1,title="Wrong",detail="")
    edited=revise(l,"P","owner","2",w["id"],1,title="Correct title",detail="New detail")
    assert edited==revise(l,"P","owner","2",w["id"],1,title="Correct title",detail="New detail")
    old=l.list_actions("P")[0]
    l.resolve_action("P","owner","3",old["id"],old["version"],"First completion")
    revived=revise(l,"P","owner","4",w["id"],3,title="Follow up",detail="Different check",reopen=True)
    assert revived["state"]=="todo" and revived["action_id"]!=old["id"]
    assert next(a for a in l.list_actions("P") if a["id"]==old["id"])["evidence"]=="First completion"
    assert len(l.events("P",w["id"]))==4
