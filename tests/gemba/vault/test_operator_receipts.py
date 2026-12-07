import json,time
from pathlib import Path
import pytest
from gemba.work.ledger import Ledger
from gemba.vault.operator_receipts import OperatorReceipts
from gemba.work.protection import Policy, Vault, Held
from fixture_keys import FixtureKeys

def test_independent_prepare_and_finish_retry_after_lost_receipt(tmp_path):
    ledger=Ledger(tmp_path/"work.sqlite")
    crypto=FixtureKeys(); policy=Policy("test-custody","A"*40,("B"*40,"C"*40))
    vault=Vault(tmp_path/"vault",policy,crypto)
    def down(_):raise OSError("unavailable")
    protector=OperatorReceipts(tmp_path,ledger,policy,crypto,down,{"P"},time.time()+360)
    with pytest.raises(Held):protector.prepare("P","owner","one","/work",{"title":"Preserve this","kind":"todo"})
    assert not ledger.list_work("P")
    protector.send=vault.store
    intent=protector.prepare("P","owner","one","/work",{"title":"Preserve this","kind":"todo"})
    assert intent["state"]=="PROTECTED"
    original=ledger.capture("P","owner","one","Preserve this",kind="todo")
    protector.send=down
    with pytest.raises(Held):protector.finish("P","owner","one")
    protector.send=vault.store
    assert protector.finish("P","owner","one")["state"]=="PROTECTED"
    ledger.resolve_action("P","owner","two",original["action_id"],1,"Received")
    assert protector.finish("P","owner","one")["state"]=="PROTECTED"
    assert len(ledger.list_work("P"))==1
    with pytest.raises(Held):protector.prepare("Q","owner","bad","/work",{})
    with pytest.raises(Held):protector.prepare("P","owner","bad","/work",{"password":"fixture"})

def test_vault_stream_excludes_unregistered_project(tmp_path):
    from gemba.work.protection import Journal
    j=Journal(tmp_path/"spool")
    j.commit("A","input","work","operator-intent",{"v":1})
    transfer=tmp_path/"bundle.tar";j.export("A","input",transfer)
    vault=Vault(tmp_path/"vault",Policy("vault","A"*40,("B"*40,"C"*40)),FixtureKeys())
    with transfer.open("rb") as stream,pytest.raises(Held):vault.store(stream,allowed_projects={"B"})
    with transfer.open("rb") as stream:assert vault.store(stream,allowed_projects={"A"})

def test_unsafe_direct_inputs_never_enter_custody(tmp_path):
    ledger = Ledger(tmp_path / "work.sqlite")
    protector = OperatorReceipts(tmp_path, ledger, Policy("vault", "A"*40, ("B"*40,"C"*40)),
                                 FixtureKeys(), lambda _: pytest.fail("Unapproved input was transmitted"),
                                 {"P"}, time.time()+360)
    unsafe = [
        ("/unknown", {"title": "innocent"}),
        ("/work", {"csrf_token": "private"}),
        ("/work", {"form": {"password": "private"}}),
        ("/work", {"token": "private"}),
        ("/work", {"title": {"credentials": "private"}}),
        ("/work", {"detail": ["private"]}),
        ("/work/2/actions/7/acknowledge", {"title": "foreign field"}),
    ]
    for path, fields in unsafe:
        with pytest.raises(Held):
            protector.prepare("P","owner","unsafe",path,fields)
    assert not list(protector.journal.root.rglob("record.json"))


def test_unbound_legacy_operator_records_stay_in_place(tmp_path):
    from gemba.vault.operator_receipts import _encoded, _sha
    ledger=Ledger(tmp_path/"work.sqlite")
    sink=OperatorReceipts(tmp_path,ledger,Policy("vault","A"*40,("B"*40,"C"*40)),
                          FixtureKeys(),lambda _:pytest.fail("Unbound record was sent"),{"P"},time.time()+300)
    legacy="operator-"+_sha(_encoded(["P","owner","one"]))
    record=sink.journal.commit("P",legacy+"-intent",legacy,"operator-intent",{},{"record.json":b'{"original":true}'})
    with pytest.raises(Held,match="retained unbound"):
        sink.prepare("P","owner","one","/work",{"kind":"todo","title":"new"})
    assert sink.journal.status("P",legacy+"-intent")==record
    with sink.journal._db() as db:
        assert db.execute("SELECT count(*) FROM recovery_events").fetchone()[0]==1


@pytest.fixture
def commissioning(tmp_path,monkeypatch):
    """Real signed activation and monotonic witness, with only the transport and system files replaced."""
    from base64 import b64encode
    from contextlib import closing
    from types import SimpleNamespace
    import subprocess
    from gemba.vault import authority_enrollment, operator_receipts as receipts, root_files
    from gemba.work import fence
    root=(tmp_path/"board").resolve()
    root.mkdir()
    ledger=Ledger(root/"work.sqlite")
    private=tmp_path/"board.key"; public=tmp_path/"board.pub"
    subprocess.run(["openssl","genrsa","-out",str(private),"2048"],check=True,capture_output=True)
    subprocess.run(["openssl","rsa","-in",str(private),"-pubout","-out",str(public)],check=True,capture_output=True)
    private.chmod(0o600)
    activation=tmp_path/"activation.json"
    enrollment=authority_enrollment.Enrollment(ledger.installation,7,private,public,
                                               {g:public for g in authority_enrollment.GATES},"b"*64,activation)
    witness_db=tmp_path/"independent.fixture"
    with closing(ledger._connect()) as db:
        identity=fence.provision(witness_db,ledger.installation,7,fence.seed(db))
    hosts=tmp_path/"known_hosts";hosts.write_text("fixture host");hosts.chmod(0o600)
    witness_config=identity|{"transport":"ssh","host":"test-independent","known_hosts":str(hosts),"identity_file":str(private)}
    monkeypatch.setattr(authority_enrollment,"external_enrollment",lambda:enrollment)
    monkeypatch.setattr(authority_enrollment,"machine_fingerprint",lambda:"fixture-machine")
    monkeypatch.setattr(fence.Witness,"request",
        lambda client,op,**args:fence.serve(witness_db, client.identity|{"op":op}|args)["head"])
    authorization=authority_enrollment.activation_binding(ledger,enrollment,fence.Witness(witness_config))|{
        "issued":int(time.time())-1,"expires":int(time.time())+300}
    signature=subprocess.run(["openssl","dgst","-sha256","-sign",str(private)],input=fence.canonical(authorization),
                             check=True,capture_output=True).stdout
    activation.write_text(json.dumps({"payload":authorization,"signature":b64encode(signature).decode()}))
    activation.chmod(0o600)
    fence.attach(ledger,witness_config)
    crypto=FixtureKeys(); approver="A"*40
    reg={"kind":"approved-operator-custody/v2","board":ledger.installation,"epoch":7,"generation":1,
         "witness":identity["witness"],"primary":"P","g1_evidence":"e"*64,
         "verified_restore":True,"second_custodian_verified":True,"expires":int(time.time())+300,
         "vault":"independent-example","receipt_signer":"B"*40,"recipients":["C"*40,"D"*40],
         "projects":["P"],"ssh_endpoint":"sink@fixture.example","host_keys_sha256":"1"*64,"sender_key_sha256":"2"*64}
    path=Path("/etc/gemba-v2/operator-fixture.json");approval=Path("/etc/gemba-v2/custody.asc")
    cfg={"signed_enrollment":str(approval),"verification_keyring":str(tmp_path),"recovery_approver":approver,
         "ssh_host_keys":"/etc/gemba-v2/hosts","ssh_identity":"/etc/gemba-v2/key"}
    files={path:json.dumps(cfg).encode(),approval:crypto.sign(reg,approver)}
    monkeypatch.setattr(receipts,"_trusted",lambda p,_:files[Path(p)])
    monkeypatch.setattr(receipts,"GPG",lambda _:crypto)
    active={"root":root,"receipts":str(path)}
    def check_active(config):
        if (str(active["root"])!=config["data_root"] or config["primary"]!="P"
                or config["receipts"]!=active["receipts"]):
            raise Held("The active board is not commissioned for protected work")
    monkeypatch.setattr(root_files,"check_runtime",check_active)
    return SimpleNamespace(root=root,ledger=ledger,crypto=crypto,reg=reg,files=files,
        path=path,approval=approval,approver=approver,active=active,activation=activation)


def test_custody_rejects_foreign_clone_rewind_and_unbound_approval(commissioning,tmp_path):
    from shutil import copy2
    c=commissioning
    def open_sink(root,ledger):return OperatorReceipts.from_config(root,ledger,c.path)
    sink=open_sink(c.root,c.ledger)
    other=tmp_path/"other";other.mkdir()
    with pytest.raises(Held):open_sink(other,Ledger(other/"work.sqlite"))
    clone=tmp_path/"clone";clone.mkdir()
    for f in c.root.glob("work.sqlite*"):copy2(f,clone/f.name)
    c.active["root"]=clone
    with pytest.raises(Held):
        open_sink(clone,Ledger(clone/"work.sqlite"))
    c.active["root"]=c.root
    for field,value in (("kind","approved-operator-custody"),("generation",2),("epoch",8),("witness","wrong"),
                        ("projects","P"),("g1_evidence","unspecified")):
        c.files[c.approval]=c.crypto.sign(c.reg|{field:value},c.approver)
        with pytest.raises(Held):open_sink(c.root,c.ledger)
    c.files[c.approval]=c.crypto.sign(c.reg,c.approver)
    sink.check_authority()
    old=tmp_path/"snapshot-before-write";copy2(c.ledger.path,old)
    c.ledger.capture("P","owner","first","initial")
    copy2(old,c.ledger.path)
    with pytest.raises(Held):
        sink.prepare("P","owner","new","/work",{"title":"should hold"})


def test_cached_receipts_and_pending_work_recheck_custody(commissioning,tmp_path):
    c=commissioning; sink=OperatorReceipts.from_config(c.root,c.ledger,c.path)
    vault=Vault(tmp_path/"vault",sink.policy,c.crypto); sink.send=vault.store
    expected=sink.prepare("P","owner","one","/work",{"kind":"todo","title":"preserve"})
    c.ledger.capture("P","owner","one","preserve",kind="todo")
    assert sink.finish("P","owner","one")["state"]=="PROTECTED"
    sink.send=lambda _:pytest.fail("Should read the acknowledged receipt")
    assert sink.prepare("P","owner","one","/work",{"kind":"todo","title":"preserve"})==expected
    c.files[c.approval]=c.crypto.sign(c.reg|{"projects":["Other"]},c.approver)
    with pytest.raises(Held):sink.finish("P","owner","one")
    c.files[c.approval]=c.crypto.sign(c.reg,c.approver)
    c.active["receipts"]=""
    with pytest.raises(Held):sink.finish("P","owner","one")
    c.active["receipts"]=str(c.path)
    def revoke_after_remote(store):
        out=vault.store(store);c.active["receipts"]="";return out
    sink.send=revoke_after_remote
    with pytest.raises(Held):sink.prepare("P","owner","two","/work",{"kind":"todo","title":"late"})
    assert len(c.ledger.list_work("P"))==1


def test_distinct_boards_namespace_operator_events(tmp_path):
    sinks=[]
    for name in ("one","two"):
        root=tmp_path/name;root.mkdir()
        ledger=Ledger(root/"work.sqlite")
        sinks.append(OperatorReceipts(root,ledger,Policy("test","A"*40,("B"*40,"C"*40)),
                                      FixtureKeys(),lambda _:None,{"P"},time.time()+120))
    assert sinks[0]._identity("P","owner","command")!=sinks[1]._identity("P","owner","command")
    assert sinks[0]._identity("P","owner","command")==sinks[0]._identity("P","owner","command")

def test_existing_work_without_its_original_receipt_cannot_be_silently_adopted(tmp_path):
    ledger=Ledger(tmp_path/"work.sqlite")
    stored=ledger.capture("P","owner","old","previously saved",kind="todo")
    sink=OperatorReceipts(tmp_path,ledger,Policy("v","A"*40,("B"*40,"C"*40)),FixtureKeys(),
                          lambda _:pytest.fail("An unbound command was transmitted"),{"P"},time.time()+120)
    with pytest.raises(Held,match="original protected intent"):
        sink.prepare("P","owner","old","/work",{"kind":"todo","title":"previously saved"})
    assert ledger.get_work("P",stored["id"])["title"]=="previously saved"
    with sink.journal._db() as db:assert db.execute("SELECT count(*) FROM recovery_events").fetchone()[0]==0

@pytest.mark.parametrize("change",[{"vault":"new-vault"},{"receipt_signer":"F"*40},{"recipients":["7"*40,"8"*40]}])
def test_commissioned_policy_rotation_holds_original_receipts(commissioning,tmp_path,change):
    c=commissioning;old=OperatorReceipts.from_config(c.root,c.ledger,c.path)
    old.send=Vault(tmp_path/"custodian-A",old.policy,c.crypto).store
    fields={"kind":"todo","title":"preserve"}
    original=old.prepare("P","owner","op","/work",fields)
    c.ledger.capture("P","owner","op",fields["title"],kind="todo")
    finished=old.finish("P","owner","op")
    c.files[c.approval]=c.crypto.sign(c.reg|change,c.approver)
    replacement=OperatorReceipts.from_config(c.root,c.ledger,c.path)
    replacement.send=lambda _:pytest.fail("Custody rotation requires explicit reconciliation")
    with pytest.raises(Held):replacement.prepare("P","owner","op","/work",fields)
    with pytest.raises(Held):replacement.finish("P","owner","op")
    assert old.journal.status("P",original["event"])==original
    assert old.journal.status("P",finished["event"])==finished

def test_triage_and_issue_receipts_keep_the_plan_and_intake_fields():
    from gemba.work.ledger import PLAN_FIELDS
    from gemba.vault.operator_receipts import operator_fields

    triage=operator_fields("/work/7/triage")
    issue=operator_fields("/work/7/issue")

    assert {"plan_"+field for field in PLAN_FIELDS}|{"duplicate_of"}<=triage
    assert issue=={"shepherd","size","criteria","requirements"}

def test_every_board_form_has_a_receipt_contract(tmp_path):
    """A write route missing from the list fails with 400 on a board that has operator receipts.
    Sign-in, a person's own session or display choices, and the owner's access changes record no ledger command
    (access.sqlite keeps the access history), so they need none. A new project is an access change too: the
    owner's password confirms it, and the ledger of the new project keeps its one command."""
    from gemba.vault.operator_receipts import operator_fields
    from gemba.pages.web import create_app
    app=create_app(root=tmp_path,project="P",origin="https://board.example.test")
    samples=dict(work_id="7",child="8",action_id="3",kind="todo",number="5",signal_id="SIG-"+"0"*24,operation="plan")
    sign_in={"setup","login","logout","switch_project","save_personal_settings","grant_access","revoke_access","reset_access_password","change_role","add_project",
             "passkey_challenge","passkey_login","add_passkey","remove_passkey"}

    for route in app.routes:
        if "POST" in getattr(route,"methods",()) and route.name not in sign_in:
            operator_fields(route.path.format(**samples))  # raises Held when the route has no contract
