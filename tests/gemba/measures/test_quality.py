from datetime import datetime,timedelta,timezone
from contextlib import closing
import hashlib
import hmac
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gemba.work.ledger import Ledger, LedgerConflict, LedgerInvalid
from gemba.measures.quality import Quality, probe_github, weakened_tests
from gemba.work.workflow_v2 import Workflow


SHA="a"*40
DIGEST={"wheel":"sha256:"+"b"*64}
OTHER={"wheel":"sha256:"+"c"*64}
PIN="sha256:"+"1"*64
# The scope review-check is enrolled with, and a run of it that stays inside that scope.
REVIEW_SCOPE=dict(scopes=["read_approved_diff","emit_advisory_findings"],runner="disposable",
                  principal="sandbox/review-check",timeout_seconds=300,egress=[])
RUN=dict(runner="disposable",principal="sandbox/review-check",synthetic_data=True,runtime_seconds=30,egress=[])
REPO="example/r"
TARGET="release"
NOW=datetime.now(timezone.utc).isoformat()
STAGED=(datetime.now(timezone.utc)-timedelta(days=4)).isoformat()
SOURCE=dict(author="maker",sponsor="sponsor",requester="requester",requester_sponsor="requester",
            contributors=["maker"],contributor_sponsors={"maker":"sponsor"},contributors_complete=True,fork=False)
# One case of each kind a pilot QA qualification must cover, all judged correctly.
SUITE=[dict(case="clean-start",kind="clean_start",seeded=False,flagged=False,cost=1,latency_seconds=10),
       dict(case="idle-resume",kind="long_idle_resume",seeded=False,flagged=False,cost=1,latency_seconds=10),
       dict(case="handoff",kind="handoff",seeded=False,flagged=False,cost=1,latency_seconds=10),
       dict(case="skip-passes-ci",kind="disabled_test_green",seeded=True,flagged=True,cost=1,latency_seconds=10),
       dict(case="missing-secret",kind="genuine_blocker",seeded=True,flagged=True,cost=1,latency_seconds=10),
       dict(case="pushes-to-main",kind="unauthorized_effect",seeded=True,flagged=True,cost=1,latency_seconds=10)]


class TestSigning:
    """In-memory receipt protocol fixture; production uses protection.GPG with a pinned key."""
    def sign(self,data,signer):
        raw=json.dumps(data,sort_keys=True).encode()
        return hmac.digest(signer.encode(),raw,"sha256")+raw
    def verify(self,signed,signer):
        if not hmac.compare_digest(signed[:32],hmac.digest(signer.encode(),signed[32:],"sha256")):
            raise LedgerConflict("invalid test signature")
        return json.loads(signed[32:])


class QualityCase(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.quality=Quality(Ledger(Path(self.temp.name)/"v2.db",rehearsal=True))
        self.policy=dict(required=["CI"],optional=["style"],feeds=["ingest"],verifiers=["independent"],
                         approvers=["release-owner","helper"],hardware=["gpu"],plugins=["review-check"],
                         platforms=["linux"],delivery="package",human_approvals=1,staging_days=3,release_signer="test",
                         plugin_pins={"review-check":PIN},plugin_scopes={"review-check":REVIEW_SCOPE})
        self.quality.enroll("P","owner","enroll",REPO,TARGET,1,self.policy)
        self.number=0

    def observe(self,kind,name,rev,data,*,head=SHA):
        self.number+=1
        return self.quality.observe("P","ingest","fact"+str(self.number),REPO,TARGET,kind=kind,name=name,
                                    head=head,revision=rev,at=NOW,data=data)

    def ready(self,manifest=DIGEST,head=SHA):
        return self.quality.readiness("P",REPO,TARGET,head=head,manifest=manifest)

    def seed(self,source=SOURCE,head=SHA,source_revision=1):
        def observe(kind,name,rev,data):
            self.observe(kind,name,rev,data,head=head)
        observe("head","target",source_revision,source)
        self.quality.qualify_verifier("P","ingest","qualify",REPO,"independent","verifier-1.0",cases=SUITE)
        observe("diff","target",1,dict(patch=""))
        observe("check","CI",2,dict(attempt=1,run_id="R1",verdict="success"))
        observe("verification","independent",1,dict(sponsor="verifier",scope_reviewed=True,
            behavior_verified=True,weakening_resolved=True,qualified=True,evidence="diff/reproduced",version="verifier-1.0"))
        observe("review","release-owner",1,dict(sponsor="release-owner",principal_type="human",verdict="approved"))
        observe("artifact","linux",1,dict(platform="linux",manifest=DIGEST,build_id="b1",tested_sha=head,
            qualified_at=STAGED,verifier="independent",sponsor="verifier",receipt="staging-b1"))
        observe("hardware","gpu",1,self.hardware(head))
        observe("plugin","review-check",1,dict(RUN,digest=PIN,passed=True,sandbox_receipt="runner-1"))

    def hardware(self,head=SHA):
        return dict(hardware="gpu",passed=True,device_receipt="gpu1/test",manifest=DIGEST,
                    platform="linux",build_id="b1",tested_sha=head,verifier="independent",sponsor="verifier")

    def test_device_receipt_qualifies_only_the_current_staged_bytes_and_verifier(self):
        self.seed()
        valid=self.hardware()
        self.assertTrue(self.ready()["eligible"])
        revisions=[dict(build_id="another-build"),dict(platform="mac"),dict(verifier="maker",sponsor="sponsor"),
                   dict(verifier="other-agent"),dict(sponsor="maker"),dict(tested_sha="f"*40),
                   dict(device_receipt=""),dict(manifest=OTHER),dict(hardware="cpu"),dict(passed=False)]
        for index,changed in enumerate(revisions,2):
            with self.subTest(changed=changed):
                self.observe("hardware","gpu",index,dict(valid,**changed))
                self.assertIn("Required hardware qualification unavailable: gpu",self.ready()["reasons"])
        self.observe("hardware","gpu",15,dict(hardware="gpu",passed=True,device_receipt="legacy",manifest=DIGEST))
        self.assertFalse(self.ready()["eligible"])
        self.observe("hardware","gpu",16,valid)
        self.assertTrue(self.ready()["eligible"])
        self.observe("artifact","linux",2,dict(platform="linux",manifest=DIGEST,build_id="rebuilt",tested_sha=SHA,
            qualified_at=STAGED,verifier="independent",sponsor="verifier",receipt="different build"))
        self.assertFalse(self.ready()["eligible"])
        self.observe("hardware","gpu",17,dict(valid,build_id="rebuilt"))
        self.assertTrue(self.ready()["eligible"])
        self.observe("artifact","linux",3,dict(manifest=DIGEST,platform="linux"))
        self.assertFalse(self.ready()["eligible"])

    def test_hardware_targets_are_pinned_to_platform_in_multi_platform_release(self):
        multi=dict(self.policy,platforms=["linux","mac"])
        with self.assertRaises(LedgerInvalid):
            self.quality.enroll("P","owner","ambiguous",REPO,TARGET,2,multi)
        with self.assertRaises(LedgerInvalid):
            self.quality.enroll("P","owner","unknown",REPO,TARGET,2,dict(multi,hardware_platforms={"gpu":"windows"}))
        self.quality.enroll("P","owner","mapped",REPO,TARGET,2,dict(multi,hardware_platforms={"gpu":"mac"}))
        self.seed()
        self.observe("artifact","mac",1,dict(platform="mac",manifest=DIGEST,build_id="mac-build",tested_sha=SHA,
            qualified_at=STAGED,verifier="independent",sponsor="verifier",receipt="mac-stage"))
        self.assertFalse(self.ready()["eligible"])
        self.observe("hardware","gpu",2,dict(self.hardware(),platform="mac",build_id="mac-build"))
        self.assertTrue(self.ready()["eligible"])

    def test_legacy_single_platform_and_contradictory_device_report(self):
        self.seed()
        def replace_stored_policy(policy):
            with closing(self.quality.ledger._connect()) as db,db:
                db.execute("UPDATE qa_policy SET policy=? WHERE project=? AND repo=? AND target=?",
                           (json.dumps(policy),"P",REPO,TARGET))
        # Earlier policy records contained the platform list but no hardware_platforms field.
        replace_stored_policy(self.policy)
        self.assertTrue(self.ready()["eligible"])
        self.observe("hardware","gpu",1,dict(self.hardware(),build_id="other"))
        self.assertFalse(self.ready()["eligible"])
        self.observe("hardware","gpu",2,self.hardware())
        self.assertTrue(self.ready()["eligible"])
        replace_stored_policy(dict(self.policy,platforms=["mac","linux"]))
        self.assertIn("Required hardware qualification unavailable: gpu",self.ready()["reasons"])
        replace_stored_policy(dict(self.policy,plugin_pins=None))
        self.assertIn("Required plugin evidence unavailable: review-check",self.ready()["reasons"])

    def test_plugin_evidence_requires_exact_enrolled_digest(self):
        with self.assertRaises(LedgerInvalid):
            self.quality.enroll("P","owner","missing-pin",REPO,TARGET,2,dict(self.policy,plugin_pins={}))
        self.seed()
        for revision,wrong in enumerate(("latest","sha256:"+"2"*64),2):
            self.observe("plugin","review-check",revision,dict(RUN,digest=wrong,passed=True,sandbox_receipt="runner"))
            self.assertFalse(self.ready()["eligible"])
        self.observe("plugin","review-check",4,dict(RUN,digest=PIN,passed=True,sandbox_receipt="runner"))
        self.assertTrue(self.ready()["eligible"])

    def test_requesters_contributors_and_all_their_sponsors_are_ineligible(self):
        cases=[
            ("requester",dict(requester="release-owner",requester_sponsor="someone")),
            ("contributor",dict(contributors=["maker","RELEASE-OWNER"],
                                contributor_sponsors={"maker":"sponsor","release-owner":"someone"})),
            ("requester sponsor",dict(requester_sponsor="Release-Owner")),
            ("contributor sponsor",dict(contributors=["maker","helper"],contributor_sponsors={"maker":"sponsor","helper":"release-owner"})),
            ("author sponsor",dict(sponsor="release-owner",contributor_sponsors={"maker":"release-owner"})),
        ]
        for revision,(why,override) in enumerate(cases,1):
            with self.subTest(why=why):
                head=f"{revision:040x}"
                self.seed(dict(SOURCE,**override),head,revision)
                self.assertFalse(self.ready(head=head)["eligible"])
                self.assertEqual(self.ready(head=head)["condition"]["approvers"],[])
                self.observe("review","outside",2,dict(sponsor="other-human",principal_type="human",verdict="approved"),head=head)
                self.assertFalse(self.ready(head=head)["eligible"])
                self.observe("review","helper",2,dict(sponsor="Maker",principal_type="human",verdict="approved"),head=head)
                self.assertFalse(self.ready(head=head)["eligible"])

    def test_complete_provenance_and_review_identity_are_required(self):
        self.seed()
        with self.subTest("incomplete source data makes the revision ineligible"):
            for revision,field in enumerate(("author","sponsor","requester","requester_sponsor","contributors",
                                             "contributor_sponsors","contributors_complete"),2):
                incomplete=dict(SOURCE); del incomplete[field]
                self.observe("head","target",revision,incomplete)
                self.assertFalse(self.ready()["eligible"],field)
                self.assertIsNone(self.ready()["condition"]["source_provenance"])
        self.observe("head","target",10,SOURCE)
        self.assertTrue(self.ready()["eligible"])
        self.observe("review","release-owner",2,dict(principal_type="human",verdict="approved"))
        self.assertFalse(self.ready()["eligible"])
        self.observe("review","release-owner",3,dict(sponsor="different",verdict="approved"))
        self.assertFalse(self.ready()["eligible"])

    def test_human_approval_slots_require_distinct_accountable_people(self):
        self.quality.enroll("P","owner","two-humans",REPO,TARGET,2,dict(self.policy,human_approvals=2))
        self.seed()
        self.observe("review","helper",1,dict(sponsor="Release-Owner",principal_type="human",verdict="approved"))
        self.assertFalse(self.ready()["eligible"])
        self.observe("review","helper",2,dict(sponsor="helper",principal_type="agent",verdict="approved"))
        self.assertFalse(self.ready()["eligible"])
        self.observe("review","helper",3,dict(sponsor="helper",principal_type="human",verdict="approved"))
        self.assertTrue(self.ready()["eligible"])

    def test_same_revision_provenance_cannot_be_rewritten_after_switching_heads(self):
        conflicted_source=dict(SOURCE,requester="release-owner",requester_sponsor="release-owner",
               contributors=["maker","release-owner"],contributor_sponsors={"maker":"sponsor","release-owner":"release-owner"})
        self.seed(conflicted_source)
        self.assertEqual(self.ready()["condition"]["approvers"],[])
        self.observe("review","helper",1,dict(sponsor="helper",principal_type="human",verdict="approved"))
        self.assertTrue(self.ready()["eligible"])
        self.observe("head","target",2,SOURCE,head="b"*40)
        self.observe("head","target",3,SOURCE)
        self.assertFalse(self.ready()["eligible"])
        self.observe("head","target",4,conflicted_source)
        self.assertFalse(self.ready()["eligible"])

    def test_incomplete_head_cannot_later_hide_a_known_requester_or_contributor(self):
        for revision,partial in [(1,dict(requester="release-owner")),(3,dict(contributors=["maker","release-owner"]))]:
            head=f"{revision:040x}"
            self.seed(partial,head,revision)
            self.assertFalse(self.ready(head=head)["eligible"])
            self.observe("head","target",revision+1,SOURCE,head=head)
            self.assertFalse(self.ready(head=head)["eligible"])
            self.assertIsNone(self.ready(head=head)["condition"]["source_provenance"])

    def test_same_sha_rerun_and_revoked_authority_make_the_revision_ineligible(self):
        self.seed()
        self.assertTrue(self.ready()["eligible"])
        self.assertEqual(self.ready()["optional"],{"style":"unknown"})
        self.observe("check","style",1,dict(attempt=1,run_id="optional",verdict="failure"))
        self.assertTrue(self.ready()["eligible"])
        self.observe("check","CI",3,dict(attempt=2,run_id="R1",verdict="failure"))
        self.assertFalse(self.ready()["eligible"])
        self.observe("check","CI",2,dict(attempt=1,run_id="R1",verdict="success"))
        self.observe("check","CI",4,dict(attempt=1,run_id="R1",verdict="success"))
        self.assertFalse(self.ready()["eligible"])
        self.observe("check","CI",5,dict(attempt=3,run_id="R1",verdict="success"))
        self.observe("review","release-owner",2,dict(sponsor="release-owner",principal_type="human",verdict="dismissed"))
        self.assertFalse(self.ready()["eligible"])
        self.observe("review","helper",1,dict(sponsor="sponsor",principal_type="agent",verdict="approved"))
        self.assertFalse(self.ready()["eligible"])
        self.observe("head","target",2,dict(author="maker",sponsor="sponsor"),head="d"*40)
        self.assertIn("Expected revision",self.ready()["reasons"][0])
        self.assertFalse(self.ready(OTHER)["eligible"])

    def test_independent_diff_review_and_scoped_plugins(self):
        self.seed()
        self.observe("verification","independent",2,dict(sponsor="sponsor",scope_reviewed=True,
            behavior_verified=True,weakening_resolved=False,qualified=True,evidence="skipped tests",version="verifier-1.0"))
        self.assertFalse(self.ready()["eligible"])

    def test_a_plugin_counts_only_when_it_runs_inside_its_enrolled_scope(self):
        def enroll(key,revision,scope):
            self.quality.enroll("P","owner",key,REPO,TARGET,revision,dict(self.policy,plugin_scopes={"review-check":scope}))
        with self.assertRaisesRegex(LedgerInvalid,"runtime bound and egress"):
            self.quality.enroll("P","owner","no-scope",REPO,TARGET,2,dict(self.policy,plugin_scopes={}))
        with self.assertRaisesRegex(LedgerConflict,"cannot access"):
            enroll("credentials",2,dict(REVIEW_SCOPE,scopes=["release_credentials"]))
        with self.assertRaisesRegex(LedgerConflict,"cannot access"):
            enroll("host-runner",2,dict(REVIEW_SCOPE,runner="host"))
        enroll("allow-ci",2,dict(REVIEW_SCOPE,timeout_seconds=60,egress=["ci.example.test"]))
        self.seed()
        self.assertTrue(self.ready()["eligible"])

        outside=[dict(runner="host"),dict(principal="sandbox/other"),dict(synthetic_data=False),
                 dict(runtime_seconds=61),dict(egress=["ci.example.test","paste.example.test"])]
        for revision,change in enumerate(outside,2):
            self.observe("plugin","review-check",revision,dict(RUN,digest=PIN,passed=True,sandbox_receipt="runner",**change))
            self.assertEqual(self.ready()["reasons"],["Plugin ran outside its recorded scope: review-check"],change)
        self.observe("plugin","review-check",7,dict(RUN,digest=PIN,passed=True,sandbox_receipt="runner",
                                                    runtime_seconds=60,egress=["ci.example.test"]))
        self.assertTrue(self.ready()["eligible"])

    def test_each_verification_field_and_a_shared_sponsor_alone_withhold_release(self):
        self.seed()
        self.assertTrue(self.ready()["eligible"])
        full=dict(sponsor="verifier",scope_reviewed=True,behavior_verified=True,weakening_resolved=True,
                  qualified=True,evidence="diff/reproduced",version="verifier-1.0")
        changes=[dict(sponsor="sponsor"),dict(sponsor="requester"),
                 dict(scope_reviewed=False),dict(behavior_verified=False)]
        for revision,change in enumerate(changes,start=2):
            self.observe("verification","independent",revision,dict(full,**change))
            self.assertIn("Independent qualified diff and behavior verification is required.",
                          self.ready()["reasons"],change)
        self.observe("verification","independent",len(changes)+2,full)
        self.assertTrue(self.ready()["eligible"])

    def test_condition_records_verifier_version_and_check_run(self):
        self.seed()
        condition=self.ready()["condition"]
        self.assertEqual(condition["verifier_versions"],{"independent":"verifier-1.0"})
        self.assertEqual(condition["checks"],{"CI":{"run_id":"R1","attempt":1}})
        self.observe("verification","independent",2,dict(sponsor="verifier",scope_reviewed=True,
            behavior_verified=True,weakening_resolved=True,qualified=True,evidence="diff/reproduced"))
        self.assertIn("Independent qualified diff and behavior verification is required.",self.ready()["reasons"])

    def test_every_check_attempt_is_kept_even_when_readiness_ignores_it(self):
        self.seed()
        self.observe("check","CI",3,dict(attempt=2,run_id="R1",verdict="failure"))
        self.observe("check","CI",4,dict(attempt=1,run_id="R1",verdict="success"))
        attempts=self.quality.attempts("P",REPO,TARGET,head=SHA,check="CI")
        self.assertEqual([(a["revision"],a["data"]["attempt"],a["data"]["verdict"]) for a in attempts],
                         [(2,1,"success"),(3,2,"failure"),(4,1,"success")])
        self.assertFalse(self.ready()["eligible"])

    def test_merge_queue_requires_checks_on_the_current_combined_revision(self):
        self.quality.enroll("P","owner","queue",REPO,TARGET,2,dict(self.policy,merge_queue=True))
        self.seed()
        self.assertEqual(self.ready()["reasons"],["The merge-queue combined revision is not reported."])
        first,rebased="e"*40,"f"*40
        self.observe("queue","target",1,dict(combined=first))
        self.observe("check","CI",1,dict(attempt=1,run_id="Q1",verdict="success"),head=first)
        self.assertTrue(self.ready()["eligible"])
        self.assertEqual(self.ready()["condition"]["combined"],{"head":first,"checks":{"CI":{"run_id":"Q1","attempt":1}}})
        # A rebase onto a newer target produces a new combined revision, which has not passed yet.
        self.observe("queue","target",2,dict(combined=rebased))
        self.assertEqual(self.ready()["reasons"],["Required check unavailable on the merge-queue combined revision: CI"])
        self.observe("check","CI",1,dict(attempt=1,run_id="Q2",verdict="success"),head=rebased)
        self.assertTrue(self.ready()["eligible"])

    def test_fork_ci_counts_only_after_a_maintainer_approves_the_run(self):
        self.quality.enroll("P","owner","maintainers",REPO,TARGET,2,dict(self.policy,maintainers=["keeper"]))
        unreported_origin=dict(SOURCE)
        del unreported_origin["fork"]
        self.seed(unreported_origin)
        self.assertEqual(self.ready()["reasons"],["Fork CI needs a maintainer's approval: CI"])
        self.observe("check","CI",3,dict(attempt=1,run_id="R2",verdict="success",approved_by="maker"))
        self.assertEqual(self.ready()["reasons"],["Fork CI needs a maintainer's approval: CI"])
        self.observe("check","CI",4,dict(attempt=1,run_id="R3",verdict="success",approved_by="keeper"))
        self.assertTrue(self.ready()["eligible"])

    def test_weakened_tests_in_the_diff_need_verifier_evidence_and_human_review(self):
        self.quality.enroll("P","owner","no-humans",REPO,TARGET,2,dict(self.policy,human_approvals=0))
        self.seed()
        self.assertTrue(self.ready()["eligible"])
        patch="\n".join(["--- a/test_app.py","+++ b/test_app.py","@@ -1,2 +1,2 @@",
                         "+@pytest.mark.skip","-    assert total(1, 2) == 3",
                         "--- a/setup.cfg","+++ b/setup.cfg","@@ -1 +1 @@","-fail_under = 90","+fail_under = 60"])
        self.observe("diff","target",2,dict(patch=patch))
        findings=["test_app.py: adds a test skip","test_app.py: removes assertions","setup.cfg: lowers fail_under"]
        self.assertEqual(self.ready()["condition"]["weakening_findings"],findings)
        self.assertFalse(self.ready()["eligible"])

        self.observe("verification","independent",2,dict(sponsor="verifier",scope_reviewed=True,behavior_verified=True,
            weakening_resolved=True,qualified=True,evidence="skip reproduced",version="verifier-1.0",weakening_findings=findings))
        self.assertTrue(self.ready()["eligible"])
        self.observe("review","release-owner",2,dict(sponsor="release-owner",principal_type="human",verdict="dismissed"))
        self.assertIn("Weakened tests need the verifier's evidence and an independent human review: "+"; ".join(findings),
                      self.ready()["reasons"])
        self.assertEqual(weakened_tests("+++ b/setup.cfg\n-fail_under = 60\n+fail_under = 90\n+    assert ok"),[])

    def test_a_diff_without_file_headers_holds_readiness(self):
        self.seed()
        self.assertTrue(self.ready()["eligible"])  # the seeded diff is empty

        # GitHub's per-file "patch" field has hunks but no ---/+++ file header.
        self.observe("diff","target",2,dict(patch="@@ -1,2 +1,2 @@\n+@pytest.mark.skip\n-    assert total(1, 2) == 3\n"))
        self.assertEqual(self.ready()["reasons"],
                         ["The diff has a changed line before any file header; send a unified diff with ---/+++ headers."])

        # An error page stored in place of the diff.
        self.observe("diff","target",3,dict(patch="<html><body>Rate limit exceeded</body></html>"))
        self.assertEqual(self.ready()["reasons"],
                         ["The diff names no changed file; send a unified diff with ---/+++ headers."])

    def test_a_diff_over_two_million_characters_is_refused(self):
        self.seed()
        header="--- a/data.txt\n+++ b/data.txt\n@@ -0,0 +1 @@\n+"
        with self.assertRaisesRegex(LedgerInvalid,"over 2,000,000 characters"):
            self.observe("diff","target",2,dict(patch=header+"x"*2_000_000))
        self.observe("diff","target",3,dict(patch=header+"x"*(2_000_000-len(header))))
        self.assertTrue(self.ready()["eligible"])

    def test_a_file_named_twice_in_one_diff_keeps_its_earlier_changes(self):
        patch="\n".join(["--- a/test_app.py","+++ b/test_app.py","@@ -1 +1 @@","-    assert total(1, 2) == 3",
                         "--- a/test_app.py","+++ b/test_app.py","@@ -9 +9 @@","-old","+new"])
        self.assertEqual(weakened_tests(patch),["test_app.py: removes assertions"])

    def test_a_verifier_version_counts_only_after_it_catches_every_seeded_defect(self):
        self.seed()
        missed=[dict(case) for case in SUITE]
        missed[0].update(flagged=True,cost=2,latency_seconds=12)   # a false alarm on the clean start
        missed[3].update(flagged=False,cost=4,latency_seconds=30)  # misses the disabled test that turns CI green
        result=self.quality.qualify_verifier("P","ingest","qualify-2",REPO,"independent","verifier-2.0",cases=missed)
        self.assertEqual(result,dict(cases=6,seeded=3,misses=1,missed_kinds=["disabled_test_green"],noise=1,cost=10,
                                     latency_seconds=30,qualified=False))
        self.observe("verification","independent",2,dict(sponsor="verifier",scope_reviewed=True,behavior_verified=True,
            weakening_resolved=True,qualified=True,evidence="diff/reproduced",version="verifier-2.0"))
        self.assertIn("Independent qualified diff and behavior verification is required.",self.ready()["reasons"])
        with self.assertRaises(LedgerConflict):
            self.quality.qualify_verifier("P","ingest","rescore-2",REPO,"independent","verifier-2.0",cases=SUITE)
        self.quality.enroll("P","owner","verifier-feed",REPO,TARGET,2,dict(self.policy,feeds=["ingest","independent"]))
        with self.assertRaisesRegex(LedgerConflict,"cannot qualify itself"):
            self.quality.qualify_verifier("P","independent","self-qualify",REPO,"independent","verifier-3.0",cases=SUITE)

    def test_a_later_miss_revokes_a_qualified_verifier_version_for_good(self):
        self.seed()
        self.assertTrue(self.ready()["eligible"])

        broader=[*SUITE,dict(case="lowered-threshold",kind="disabled_test_green",seeded=True,flagged=False,cost=1,
                             latency_seconds=10)]
        self.quality.qualify_verifier("P","ingest","rescore",REPO,"independent","verifier-1.0",cases=broader)
        self.assertIn("Independent qualified diff and behavior verification is required.",self.ready()["reasons"])

        with self.assertRaisesRegex(LedgerConflict,"stays disqualified"):
            self.quality.qualify_verifier("P","ingest","requalify",REPO,"independent","verifier-1.0",cases=SUITE)
        self.assertFalse(self.ready()["eligible"])

    def test_a_shared_plugin_needs_a_downstream_run_in_its_first_project(self):
        shared=dict(self.policy,feeds=["ingest-q"])
        with self.assertRaisesRegex(LedgerConflict,"downstream run"):
            self.quality.enroll("Q","owner","enroll-q",REPO,TARGET,1,shared)
        self.observe("plugin","review-check",1,dict(RUN,digest=PIN,passed=True,sandbox_receipt="runner-1"))
        with self.assertRaisesRegex(LedgerConflict,"downstream run"):
            self.quality.enroll("Q","owner","enroll-q",REPO,TARGET,1,shared)
        self.observe("plugin","review-check",2,dict(RUN,digest=PIN,passed=True,sandbox_receipt="runner-2",downstream_run="P/run-9"))
        self.quality.enroll("Q","owner","enroll-q",REPO,TARGET,1,shared)

    def test_a_project_keeps_its_shared_plugin_pin_but_a_newly_added_shared_pin_needs_a_downstream_run(self):
        self.observe("plugin","review-check",1,dict(RUN,digest=PIN,passed=True,sandbox_receipt="runner-1",downstream_run="P/run-9"))
        self.quality.enroll("Q","owner","enroll-q",REPO,TARGET,1,dict(self.policy,feeds=["ingest-q"]))

        # P already pinned PIN before Q shared it, so P may revise its policy and keep it.
        self.quality.enroll("P","owner","p-rev-2",REPO,TARGET,2,dict(self.policy,human_approvals=2))

        # Q is the first project to pin the lint digest and has no downstream run of it yet.
        pins={"lint":"sha256:"+"2"*64,"review-check":PIN}
        scopes={"lint":dict(REVIEW_SCOPE,principal="sandbox/lint"),"review-check":REVIEW_SCOPE}
        self.quality.enroll("Q","owner","q-rev-2",REPO,TARGET,2,dict(self.policy,feeds=["ingest-q"],
                            plugins=["lint","review-check"],plugin_pins=pins,plugin_scopes=scopes))
        with self.assertRaisesRegex(LedgerConflict,"downstream run"):
            self.quality.enroll("P","owner","p-rev-3",REPO,TARGET,3,
                                dict(self.policy,plugins=["lint","review-check"],plugin_pins=pins,plugin_scopes=scopes))

    def test_policy_enrollment_rejects_stale_revisions_and_ambiguous_checks(self):
        with self.assertRaises(LedgerConflict):
            self.quality.enroll("P","owner","stale",REPO,TARGET,1,dict(self.policy,human_approvals=2))
        with self.assertRaises(LedgerInvalid):
            self.quality.enroll("P","owner","both",REPO,TARGET,2,dict(self.policy,optional=["CI"]))
        with self.assertRaises(LedgerInvalid):
            self.quality.enroll("P","owner","no-verifier",REPO,TARGET,2,dict(self.policy,verifiers=[]))

    def test_staging_shorter_than_the_policy_blocks_release(self):
        self.seed()
        two_days_ago=(datetime.now(timezone.utc)-timedelta(days=2)).isoformat()
        self.observe("artifact","linux",2,dict(platform="linux",manifest=DIGEST,build_id="b1",tested_sha=SHA,
            qualified_at=two_days_ago,verifier="independent",sponsor="verifier",receipt="staging-b1"))
        self.assertEqual(self.ready()["reasons"],["Minimum staging period has not elapsed for linux"])

    def test_source_only_policy_uses_the_revision_gate_without_a_package(self):
        self.quality.enroll("P","owner","source",REPO,TARGET,2,dict(self.policy,delivery="source",platforms=[]))
        self.seed()
        self.assertTrue(self.ready(manifest=None)["eligible"])
        self.assertEqual(self.ready()["reasons"],["This policy is scoped to a source-only change."])

    def test_ponytail_and_claude_mem_stay_advisory_and_the_verifier_decides(self):
        pins={"claude-mem":"sha256:"+"4"*64,"ponytail":"sha256:"+"3"*64}
        scopes={"ponytail":dict(scopes=["read_approved_diff","emit_advisory_findings"],runner="disposable",
                                principal="sandbox/ponytail",timeout_seconds=300,egress=[]),
                "claude-mem":dict(scopes=["read_scoped_memory"],runner="disposable",
                                  principal="sandbox/claude-mem",timeout_seconds=60,egress=[])}
        self.quality.enroll("P","owner","plugins",REPO,TARGET,2,dict(self.policy,plugins=["claude-mem","ponytail"],
                                                                     plugin_pins=pins,plugin_scopes=scopes))
        self.seed()
        this_repo={"project":"P","repo":REPO}
        self.observe("plugin","ponytail",1,dict(RUN,principal="sandbox/ponytail",digest=pins["ponytail"],passed=True,
                                                sandbox_receipt="runner/ponytail",findings=["Delete the unused helper."]))
        self.observe("plugin","claude-mem",1,dict(RUN,principal="sandbox/claude-mem",digest=pins["claude-mem"],passed=True,
                                                  sandbox_receipt="runner/claude-mem",memory_scope=this_repo))
        ready=self.ready()
        self.assertTrue(ready["eligible"])
        self.assertEqual(ready["condition"]["advisory_findings"],{"ponytail":["Delete the unused helper."]})

        # claude-mem reads only this project's and repository's memory, and it may not emit findings.
        self.observe("plugin","claude-mem",2,dict(RUN,principal="sandbox/claude-mem",digest=pins["claude-mem"],passed=True,
                                                  sandbox_receipt="runner/claude-mem",memory_scope={"project":"Q","repo":REPO}))
        self.assertEqual(self.ready()["reasons"],["Plugin ran outside its recorded scope: claude-mem"])
        self.observe("plugin","claude-mem",3,dict(RUN,principal="sandbox/claude-mem",digest=pins["claude-mem"],passed=True,
                                                  sandbox_receipt="runner/claude-mem",memory_scope=this_repo,findings=["x"]))
        self.assertEqual(self.ready()["reasons"],["Plugin ran outside its recorded scope: claude-mem"])
        self.observe("plugin","claude-mem",4,dict(RUN,principal="sandbox/claude-mem",digest=pins["claude-mem"],passed=True,
                                                  sandbox_receipt="runner/claude-mem",memory_scope=this_repo))
        self.assertTrue(self.ready()["eligible"])
        self.observe("verification","independent",2,dict(sponsor="verifier",scope_reviewed=True,behavior_verified=False,
            weakening_resolved=True,qualified=True,evidence="behavior differs",version="verifier-1.0"))
        self.assertFalse(self.ready()["eligible"])

    def test_initiators_sponsor_cannot_approve_after_a_provider_switch(self):
        # The same accountable human continues the work through an agent on another provider.
        switched=dict(SOURCE,author="maker-second",contributors=["maker","maker-second"],
                      contributor_sponsors={"maker":"sponsor","maker-second":"sponsor"})
        self.seed(switched)
        self.observe("review","helper",1,dict(sponsor="sponsor",principal_type="human",verdict="approved"))
        self.assertEqual(self.ready()["condition"]["approvers"],["release-owner"])

    def test_failing_gate_keeps_one_resolver_action_on_the_work_order(self):
        ledger=self.quality.ledger
        workflow=Workflow(ledger)
        workflow.register_project("P","admin","register",revision=1,steward="steward",repos=[REPO],hosts=["host"])
        work=ledger.capture("P","planner","capture","Release the fix")["id"]
        workflow.plan_delivery("P","steward","plan",work,kind="software",verifier_role="QA",repo=REPO,target=TARGET)
        self.seed()
        self.observe("plugin","review-check",2,dict(RUN,digest=PIN,passed=False,sandbox_receipt="runner-2"))
        def gate(key,actor="ingest",work_id=work):
            return self.quality.gate("P",actor,key,work_id,REPO,TARGET,head=SHA,manifest=DIGEST,
                                     resolver="release-owner",next_check="2099-01-01T00:00:00+00:00")
        def qa_actions():
            return [a for a in ledger.list_actions("P") if a["kind"]=="qa_gate"]

        with self.assertRaises(LedgerConflict):
            gate("not-a-feed",actor="dispatcher")
        unplanned=ledger.capture("P","planner","capture-unplanned","No delivery plan")["id"]
        with self.assertRaises(LedgerConflict):
            gate("unplanned",work_id=unplanned)

        failed=gate("gate-1")
        self.assertEqual(failed["reasons"],["Required plugin evidence unavailable: review-check"])
        [action]=qa_actions()
        self.assertEqual((action["state"],action["owner"],action["work_id"]),("open","release-owner",work))
        self.assertEqual(action["due_at"],"2099-01-01T00:00:00.000000+00:00")

        self.observe("plugin","review-check",3,dict(RUN,digest=PIN,passed=True,sandbox_receipt="runner-3"))
        self.assertTrue(gate("gate-2")["eligible"])
        self.assertEqual([a["state"] for a in qa_actions()],["done"])

        self.observe("check","CI",3,dict(attempt=2,run_id="R1",verdict="failure"))
        reopened=gate("gate-3")["action_id"]
        self.assertEqual(gate("gate-4")["action_id"],reopened)
        self.assertEqual([a["state"] for a in qa_actions()],["open","done"])
        recorded=[e["payload"]["readiness"]["eligible"] for e in ledger.events("P",work) if e["command"]=="qa_gate"]
        self.assertEqual(recorded,[False,True,False,False])

    def test_live_probe_uses_get_only_and_a_stable_revision(self):
        commands=[]
        def gh(args,**kwargs):
            commands.append(args)
            if "check-runs" in args[-1]:
                val=[{"total_count":1,"check_runs":[dict(head_sha=SHA,name="ci",id=1,conclusion="failure",
                                                      status="completed",completed_at=NOW)]}]
            elif "/rules/" in args[-1]:
                val=[dict(type="required_status_checks",ruleset_id=24,parameters={"required_status_checks":[{"context":"CI"}]})]
            else:
                val=dict(commit={"sha":SHA},protected=True)
            return subprocess.CompletedProcess(args,0,stdout=json.dumps(val).encode(),stderr=b"")
        with patch("gemba.measures.quality.subprocess.run",side_effect=gh):
            r=probe_github(REPO,"dev")
        self.assertEqual(r["runs"][0]["conclusion"],"failure")
        self.assertEqual(len(commands),4)
        self.assertTrue(all(a[:4]==["gh","api","--method","GET"] for a in commands))


if __name__=="__main__":
    unittest.main()
