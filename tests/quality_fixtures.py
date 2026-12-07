"""Made-up QA evidence for the tests of more than one shelf. tests/conftest.py puts this folder on the import path."""
import hmac
import json

from gemba.work.ledger import LedgerConflict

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
