"""Owner edits and reopens personal to-dos while keeping their immutable command events."""
from gemba.work.ledger import LedgerConflict, _expect, _row, _text

def is_personal(item,actor):
    return item["kind"]=="todo" and not item["ever_ready"] and item["source"]!="improvement" and item["owner"]==actor

def revise(ledger,project,actor,key,work_id,version,*,title,detail,reopen=False):
    _text(title,"title",limit=300)
    _text(detail,"detail",optional=True,limit=6000)
    payload=dict(work_id=work_id,version=version,title=title,detail=detail,reopen=reopen)
    def apply(db,now):
        item=_row(db,"work",project,work_id)
        _expect(item,version)
        if not is_personal(item,actor):
            raise LedgerConflict("Only the assigned owner can change this personal to-do")
        if reopen:
            if item["state"]!="done":raise LedgerConflict("Only completed to-dos can reopen")
            action_id=db.execute("""INSERT INTO actions(project,work_id,kind,owner,body,resume_when,state,version,created_at,updated_at)
                                  VALUES(?,?,'todo',?,?,'Record completion','open',1,?,?)""",
                                 (project,work_id,actor,title,now,now)).lastrowid
        else:
            if item["state"]!="todo":raise LedgerConflict("Reopen a completed to-do before editing")
            action=db.execute("SELECT id FROM actions WHERE project=? AND work_id=? AND kind='todo' AND state='open'",(project,work_id)).fetchone()
            if action is None:raise LedgerConflict("Reconcile the missing original action")
            action_id=action[0]
            db.execute("UPDATE actions SET body=?,updated_at=?,version=version+1 WHERE id=?",(title,now,action_id))
        db.execute("UPDATE work SET title=?,detail=?,state='todo',updated_at=?,version=version+1 WHERE project=? AND id=?",
                   (title,detail,now,project,work_id))
        return work_id,_row(db,"work",project,work_id)|{"action_id":action_id}
    return ledger._command(project,actor,key,"reopen_todo" if reopen else "edit_todo",payload,apply)
