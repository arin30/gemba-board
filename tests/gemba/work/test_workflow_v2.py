from base64 import b64encode
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from gemba.work.ledger import PLAN_FIELDS, Ledger, LedgerConflict, LedgerNotFound
from gemba.work.workflow_v2 import NTFY_PING_CONTRACT, Workflow
from gemba.measures.quality import Quality
from test_quality import SOURCE,SUITE,TestSigning


FUTURE="2099-01-01T00:00:00Z"


class WorkflowCase(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger=Ledger(Path(self.tmp.name)/"board",rehearsal=True)
        self.signer=TestSigning()
        self.wf=Workflow(self.ledger,upstream_crypto=self.signer,upstream_signer="trusted")
        self.wf.register_project("P","admin","enroll",revision=1,steward="steward",repos=["repo/test"],hosts=["host"])
        for role in ("Eng","QA"):
            self.wf.set_capacity("P","admin","cap"+role,role,1)
        for actor,role in (("maker","Eng"),("checker","QA")):
            self.wf.enroll_agent("P","admin","enroll"+actor,actor,role=role,provider="fixture",account="account",
                                 session="session/"+actor,sponsor=actor)
        # The protection subsystem has separate tests for signatures/custody; these rows model its sealed receipts.
        with closing(self.ledger._connect()) as db,db:
            db.execute("""CREATE TABLE recovery_events(project TEXT,event TEXT,work TEXT,state TEXT,
                         quarantined INTEGER,signed_receipt BLOB,manifest BLOB,PRIMARY KEY(project,event))""")

    def proof(self,event,work,kind,revision,**fields):
        manifest=json.dumps({"kind":kind,"metadata":dict(fields,revision=revision)})
        with closing(self.ledger._connect()) as db,db:
            db.execute("INSERT INTO recovery_events VALUES (?,?,?,'PROTECTED',0,X'EE',?)",("P",event,str(work),manifest))

    def work(self,name):
        return self.ledger.capture("P","planner","capture-"+name,name)["id"]

    def ready(self,work,owner):
        self.ledger.transition("P","steward","ready"+str(work),work,1,"ready",owner=owner,reason="approved",
                               acceptance="accepted downstream",plan=dict.fromkeys(PLAN_FIELDS,"Fixture plan"))

    def test_a_child_table_from_before_reopen_marks_still_takes_children(self):
        with closing(self.ledger._connect()) as db,db:
            db.execute("DROP TABLE wf_children")
            db.execute("""CREATE TABLE wf_children (project TEXT NOT NULL, parent INTEGER NOT NULL, child INTEGER NOT NULL,
                          required INTEGER NOT NULL, outcome TEXT NOT NULL, state TEXT NOT NULL, revision TEXT, evidence TEXT,
                          disposition TEXT, PRIMARY KEY(project,parent,child))""")
        workflow=Workflow(self.ledger)
        parent=self.work("parent"); child=self.work("child")
        added=workflow.add_child("P","steward","add",parent,child,required=True,outcome="child outcome")
        self.assertEqual(added["child"],child)

    def test_floor_shows_each_department_and_its_size_without_writing(self):
        with closing(self.ledger._connect()) as db:
            events=db.execute("SELECT count(*) FROM events").fetchone()[0]

        floor=self.wf.floor("P")

        self.assertEqual([(d["role"],d["active"],d["slots"]) for d in floor],[("Eng",0,1),("QA",0,1)])
        with closing(self.ledger._connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0],events)

    def test_floor_of_a_project_without_departments_is_empty(self):
        # The floor page then says that no department is set up, in place of an empty table (ui/src/Floor.tsx).
        self.assertEqual(self.wf.floor("project-without-departments"),[])

    def test_required_child_revision_separate_external_receipt_and_optional_disposition(self):
        combo="c"*40
        parent=self.work("parent")
        child=self.work("required")
        opt=self.work("optional")
        self.wf.plan_delivery("P","steward","plan",parent,kind="software",verifier_role="QA",repo="repo/test",target="dev")
        self.wf.add_child("P","steward","add",parent,child,required=True,outcome="child outcome")
        self.wf.add_child("P","steward","optional",parent,opt,required=False,outcome="support docs")
        with self.assertRaises(LedgerConflict):
            self.wf.add_child("P","steward","cycle",child,parent,required=True,outcome="cycle")
        self.ready(parent,"maker")
        q=dict(verifier="checker",verifier_sponsor="checker",author="maker",author_sponsor="maker",accepted=True)
        self.proof("accepted-child",child,"independent_qa",combo,outcome="child outcome",**q)
        self.proof("accepted-parent",parent,"independent_qa",combo,outcome="accepted downstream",**q)
        with self.assertRaisesRegex(LedgerConflict,"cannot be waived"):
            self.wf.dispose_child("P","steward","no-waivers",parent,child,revision=combo,reason="skip it",
                                  scope="this release",expires_at=FUTURE)
        self.wf.accept_child("P","checker","verify",parent,child,revision=combo,evidence="accepted-child")
        with self.assertRaises(LedgerConflict):
            self.wf.close_parent("P","steward","try1",parent,revision=combo,acceptance_event="accepted-parent")
        self.wf.dispose_child("P","steward","drop",parent,opt,revision=combo,reason="optional feature retracted",
                              scope="support docs for this release")
        with self.assertRaises(LedgerConflict):
            self.wf.close_parent("P","steward","try2",parent,revision=combo,acceptance_event="accepted-parent")
        receipt={"kind":"gemba_upstream_delivery_v1","project":"P","work":parent,"repo":"repo/test","target":"dev",
                 "revision":combo,"manifest":{},"upstream_receipt":"native receipt","conditional":True}
        signed=b64encode(self.signer.sign(receipt,"trusted")).decode()
        self.proof("delivery",parent,"external_delivery",combo,delivered=True,upstream_receipt="native receipt",
                   repo="repo/test",target="dev",upstream_approved=True,atomic_policy_receipt=signed)
        with self.assertRaisesRegex(LedgerConflict,"not the ones the QA gate last passed"):
            self.wf.close_parent("P","steward","no-gate",parent,revision=combo,acceptance_event="accepted-parent",
                                 delivery_event="delivery")
        # The parent's QA gate passes for the released revision: source provenance, diff, CI run and a qualified verifier.
        quality=Quality(self.ledger)
        quality.enroll("P","owner","qa","repo/test","dev",1,dict(required=["unit"],feeds=["ingest"],verifiers=["qa-bot"],
                       approvers=[],human_approvals=0,delivery="source",staging_days=0))
        quality.qualify_verifier("P","ingest","qualify","repo/test","qa-bot","qa-bot-1",cases=SUITE)
        for kind,name,data in (("head","target",SOURCE),("diff","target",dict(patch="")),
                               ("check","unit",dict(attempt=1,run_id="R1",verdict="success")),
                               ("verification","qa-bot",dict(sponsor="verifier",scope_reviewed=True,behavior_verified=True,
                                    weakening_resolved=True,qualified=True,evidence="reproduced",version="qa-bot-1"))):
            quality.observe("P","ingest","qa-"+kind,"repo/test","dev",kind=kind,name=name,head=combo,revision=1,
                            at="2026-11-07T10:00:00+00:00",data=data)
        self.assertTrue(quality.gate("P","ingest","gate",parent,"repo/test","dev",head=combo,resolver="steward",
                                     next_check=FUTURE)["eligible"])
        result=self.wf.close_parent("P","steward","release",parent,revision=combo,acceptance_event="accepted-parent",delivery_event="delivery")
        self.assertEqual(result["delivery"],"delivery")
        self.assertEqual(self.ledger.get_work("P",parent)["state"],"done")
        failed=dict(repo="repo/test",target="dev",project="P",work=parent,revision=combo,
                    reason="review withdrawn after landing",source_id="upstream/123",delivery_event="delivery")
        signed=b64encode(self.signer.sign(dict(kind="gemba_upstream_invalidation_v1",**failed),"trusted")).decode()
        self.proof("revocation",parent,"upstream_invalidation",combo,reason=failed["reason"],
                   source_id=failed["source_id"],signed_source_receipt=signed)
        args=dict(revision=combo,event="revocation",owner="checker",next_check=FUTURE)
        aid=self.wf.invalidate_delivery("P","steward","withdrawn",parent,**args)["action_id"]
        self.assertEqual(self.wf.invalidate_delivery("P","steward","same-upstream",parent,**args)["action_id"],aid)
        self.assertEqual(self.ledger.get_work("P",parent)["state"],"done")
        with self.assertRaises(LedgerConflict):
            self.wf.resolve_invalidation("P","checker","not-confirmed",aid,event="delivery")
        recovery=dict(kind="gemba_upstream_recovery_v1",repo="repo/test",target="dev",project="P",work=parent,
                      revision=combo,invalidation=failed["source_id"],upstream_receipt="upstream/124")
        signed=b64encode(self.signer.sign(recovery,"trusted")).decode()
        self.proof("repair",parent,"upstream_recovery",combo,signed_source_receipt=signed,upstream_receipt="upstream/124")
        self.assertEqual(self.wf.resolve_invalidation("P","checker","recovered",aid,event="repair")["state"],"done")

    def test_parent_closure_refuses_a_child_accepted_on_another_revision(self):
        parent=self.work("parent")
        child=self.work("child")
        self.wf.plan_delivery("P","steward","plan",parent,kind="service",verifier_role="QA",external=False)
        self.wf.add_child("P","steward","add",parent,child,required=True,outcome="child outcome")
        self.ready(parent,"maker")
        q=dict(verifier="checker",verifier_sponsor="checker",author="maker",author_sponsor="maker",accepted=True)
        self.proof("accepted-child",child,"independent_qa","old",outcome="child outcome",**q)
        self.proof("accepted-parent",parent,"independent_qa","combo",outcome="accepted downstream",**q)
        self.wf.accept_child("P","checker","verify",parent,child,revision="old",evidence="accepted-child")

        with self.assertRaisesRegex(LedgerConflict,"Child outcome, integrated revision or disposition is incomplete"):
            self.wf.close_parent("P","steward","close",parent,revision="combo",acceptance_event="accepted-parent")

    def test_parent_closure_refuses_a_receipt_where_the_verifier_checked_their_own_work(self):
        parent=self.work("parent")
        self.wf.plan_delivery("P","steward","plan",parent,kind="service",verifier_role="QA",external=False)
        self.ready(parent,"maker")
        self.proof("self-checked",parent,"independent_qa","combo",outcome="accepted downstream",accepted=True,
                   verifier="checker",verifier_sponsor="checker",author="checker",author_sponsor="checker")

        with self.assertRaisesRegex(LedgerConflict,"The independent receipt does not accept the integrated parent outcome"):
            self.wf.close_parent("P","steward","close",parent,revision="combo",acceptance_event="self-checked")

    def test_parent_closure_refuses_a_delivery_receipt_for_another_upstream_destination(self):
        parent=self.work("parent")
        self.wf.plan_delivery("P","steward","plan",parent,kind="software",verifier_role="QA",repo="repo/test",target="dev")
        self.ready(parent,"maker")
        self.proof("accepted-parent",parent,"independent_qa","combo",outcome="accepted downstream",accepted=True,
                   verifier="checker",verifier_sponsor="checker",author="maker",author_sponsor="maker")
        self.proof("delivery",parent,"external_delivery","combo",delivered=True,upstream_receipt="native receipt",
                   repo="repo/other",target="dev",upstream_approved=True,atomic_policy_receipt="unused")

        with self.assertRaisesRegex(LedgerConflict,"Receipt belongs to another upstream destination"):
            self.wf.close_parent("P","steward","close",parent,revision="combo",acceptance_event="accepted-parent",
                                 delivery_event="delivery")

    def test_parent_closure_holds_an_upstream_delivery_that_is_unapproved_or_not_signed_for_these_bytes(self):
        parent=self.work("parent")
        self.wf.plan_delivery("P","steward","plan",parent,kind="software",verifier_role="QA",repo="repo/test",target="dev")
        self.ready(parent,"maker")
        self.proof("accepted-parent",parent,"independent_qa","combo",outcome="accepted downstream",accepted=True,
                   verifier="checker",verifier_sponsor="checker",author="maker",author_sponsor="maker")
        other_revision={"kind":"gemba_upstream_delivery_v1","project":"P","work":parent,"repo":"repo/test","target":"dev",
                        "revision":"older","manifest":{},"upstream_receipt":"native receipt","conditional":True}
        signed_for_other_revision=b64encode(self.signer.sign(other_revision,"trusted")).decode()
        delivered=dict(delivered=True,upstream_receipt="native receipt",repo="repo/test",target="dev")
        self.proof("unapproved",parent,"external_delivery","combo",upstream_approved=False,
                   atomic_policy_receipt=signed_for_other_revision,**delivered)
        self.proof("garbled",parent,"external_delivery","combo",upstream_approved=True,
                   atomic_policy_receipt="not base64!",**delivered)
        self.proof("other-bytes",parent,"external_delivery","combo",upstream_approved=True,
                   atomic_policy_receipt=signed_for_other_revision,**delivered)

        for event,refusal in (("unapproved","A configured trusted upstream release signature is required"),
                              ("garbled","Invalid upstream release signature"),
                              ("other-bytes","Signed external receipt does not bind the approved destination and bytes")):
            with self.subTest(event),self.assertRaisesRegex(LedgerConflict,refusal):
                self.wf.close_parent("P","steward","close-"+event,parent,revision="combo",
                                     acceptance_event="accepted-parent",delivery_event=event)
        self.assertNotEqual(self.ledger.get_work("P",parent)["state"],"done")

    def test_a_policy_waiver_closes_until_it_expires_and_a_reopened_child_holds_the_parent(self):
        parent=self.work("parent")
        waived=self.work("waived")
        checked=self.work("checked")
        self.wf.plan_delivery("P","steward","plan",parent,kind="service",verifier_role="QA",external=False,waivers=True)
        self.wf.add_child("P","steward","add-waived",parent,waived,required=True,outcome="waived outcome")
        self.wf.add_child("P","steward","add-checked",parent,checked,required=True,outcome="checked outcome")
        self.ready(parent,"maker")
        q=dict(verifier="checker",verifier_sponsor="checker",author="maker",author_sponsor="maker",accepted=True)
        self.proof("accepted-checked",checked,"independent_qa","combo",outcome="checked outcome",**q)
        self.proof("accepted-parent",parent,"independent_qa","combo",outcome="accepted downstream",**q)
        self.wf.accept_child("P","checker","verify",parent,checked,revision="combo",evidence="accepted-checked")
        with self.assertRaisesRegex(LedgerConflict,"cannot be waived"):
            self.wf.dispose_child("P","steward","already-expired",parent,waived,revision="combo",reason="covered elsewhere",
                                  scope="this release only",expires_at="2020-01-01T00:00:00Z")
        waiver=self.wf.dispose_child("P","steward","waive",parent,waived,revision="combo",reason="covered elsewhere",
                                     scope="this release only",expires_at="2090-01-01T00:00:00Z")
        self.assertEqual(waiver["state"],"waived")
        recorded=waiver["disposition"]
        self.assertEqual((recorded["issuer"],recorded["scope"],recorded["reason"],recorded["revision"],recorded["expires_at"]),
                         ("steward","this release only","covered elsewhere","combo","2090-01-01T00:00:00.000000+00:00"))
        self.assertTrue(recorded["issued_at"])
        with patch("gemba.work.ledger._timestamp",return_value="2091-01-01T00:00:00.000000+00:00"):
            with self.assertRaisesRegex(LedgerConflict,"disposition is incomplete"):
                self.wf.close_parent("P","steward","after-expiry",parent,revision="combo",acceptance_event="accepted-parent")
        with self.assertRaises(LedgerConflict):
            self.wf.reopen_child("P","checker","not-steward",parent,checked,reason="later check failed")
        self.assertEqual(self.wf.reopen_child("P","steward","reopen",parent,checked,reason="later check failed")["state"],"pending")
        with self.assertRaisesRegex(LedgerConflict,"disposition is incomplete"):
            self.wf.close_parent("P","steward","while-reopened",parent,revision="combo",acceptance_event="accepted-parent")
        with self.assertRaisesRegex(LedgerConflict,"evidence recorded after the reopen"):
            self.wf.accept_child("P","checker","replay",parent,checked,revision="combo",evidence="accepted-checked")
        self.proof("accepted-again",checked,"independent_qa","combo",outcome="checked outcome",**q)
        self.wf.accept_child("P","checker","verify-again",parent,checked,revision="combo",evidence="accepted-again")
        self.wf.close_parent("P","steward","close",parent,revision="combo",acceptance_event="accepted-parent")
        self.assertEqual(self.ledger.get_work("P",parent)["state"],"done")
        with self.assertRaises(LedgerConflict):
            self.wf.reopen_child("P","steward","after-delivery",parent,checked,reason="too late")

    def test_notifications_hold_suppress_ack_independently_and_foreign_scope(self):
        work=self.work("block")
        info=self.ledger.block("P","steward","block",work,1,"resolver","check logs","receipt",FUTURE)
        aid=info["action_id"]
        yes=lambda *x: True
        no=lambda *x: False
        base=dict(recipient="resolver",channel="private")
        held=self.wf.reserve_notice("P","operator","notify",aid,authorize=yes,**base)
        self.assertEqual(held["status"],"held")
        self.assertFalse(held["eligible_to_send"])
        suppressed=self.wf.reserve_notice("P","operator","denied",aid,authorize=no,conditional=True,**base)
        self.assertEqual(suppressed["status"],"suppressed")
        chosen=self.wf.reserve_notice("P","operator","conditional",aid,authorize=yes,conditional=True,**base)
        self.assertEqual(chosen["status"],"reserved")
        self.assertFalse(chosen["eligible_to_send"])
        self.wf.reserve_notice("P","operator","back",aid,recipient="backup",channel="alternate",authorize=yes,backup_for="resolver")
        ack=self.wf.acknowledge("P","backup","ack",aid,authorize=yes)
        self.assertEqual(ack["owner"],"resolver")
        self.assertEqual(self.ledger.list_actions("P","resolver")[0]["state"],"open")
        self.assertFalse(self.wf.notice_status("other"))
        with self.assertRaises(LedgerNotFound):
            self.wf.acknowledge("P","backup","revoked",aid,authorize=no)


    def test_a_second_backup_is_held_while_the_first_backup_notice_is_open(self):
        work=self.work("backup")
        aid=self.ledger.block("P","steward","block",work,1,"resolver","check logs","receipt",FUTURE)["action_id"]
        yes=lambda *x: True
        owner=self.wf.reserve_notice("P","operator","owner",aid,recipient="resolver",channel="private",authorize=yes)
        self.assertEqual(owner["status"],"held")

        first=self.wf.reserve_notice("P","operator","first",aid,recipient="backup",channel="ntfy",authorize=yes,
                                     conditional=True,backup_for="resolver")
        second=self.wf.reserve_notice("P","operator","second",aid,recipient="backup-2",channel="ntfy",authorize=yes,
                                      conditional=True,backup_for="resolver")
        self.assertEqual((first["status"],second["status"]),("reserved","held"))

        class Ntfy:
            contract,channel=NTFY_PING_CONTRACT,"ntfy"
            def ping(self): return "sent","m1"
        pinged=self.wf.ping_notice("P",aid,"backup",run="r1",authorize=yes,destination=Ntfy())
        third=self.wf.reserve_notice("P","operator","third",aid,recipient="backup-3",channel="ntfy",authorize=yes,
                                     conditional=True,backup_for="resolver")
        self.assertEqual((pinged["status"],third["status"]),("sent","held"))

    def test_required_child_waiver_needs_a_waiver_policy_and_an_expiry(self):
        strict,lenient=self.work("strict"),self.work("lenient")
        strict_child,waived_child=self.work("strict-child"),self.work("waived-child")
        self.wf.plan_delivery("P","steward","plan-strict",strict,kind="service",verifier_role="QA",external=False)
        self.wf.plan_delivery("P","steward","plan-lenient",lenient,kind="service",verifier_role="QA",external=False,waivers=True)
        self.wf.add_child("P","steward","add-strict",strict,strict_child,required=True,outcome="strict outcome")
        self.wf.add_child("P","steward","add-lenient",lenient,waived_child,required=True,outcome="waived outcome")
        with self.assertRaises(LedgerConflict):
            self.wf.dispose_child("P","steward","waive-strict",strict,strict_child,revision="r1",reason="out of scope",scope="this release",expires_at=FUTURE)
        with self.assertRaises(LedgerConflict):
            self.wf.dispose_child("P","steward","no-expiry",lenient,waived_child,revision="r1",reason="out of scope",scope="this release")
        waived=self.wf.dispose_child("P","steward","waive",lenient,waived_child,revision="r1",reason="out of scope",scope="this release",expires_at=FUTURE)
        self.assertEqual(waived["state"],"waived")
        self.ready(lenient,"maker")
        self.proof("accepted-lenient",lenient,"independent_qa","r1",outcome="accepted downstream",
                   verifier="checker",verifier_sponsor="checker",author="maker",author_sponsor="maker",accepted=True)
        closed=self.wf.close_parent("P","steward","close",lenient,revision="r1",acceptance_event="accepted-lenient")
        self.assertEqual(closed["revision"],"r1")
