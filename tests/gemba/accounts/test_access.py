from contextlib import closing
import sqlite3
from gemba.accounts.access import Access,password_hash
from concurrent.futures import ThreadPoolExecutor
import time

def test_scope_and_revocation(tmp_path):
    access=Access(tmp_path/"private.sqlite")
    pw="correct password for the test"
    access.enroll("reviewer",password_hash(pw),"Demo","viewer",int(time.time())+30)
    assert access.login("reviewer","wrong") is None
    token=access.login("reviewer",pw)
    assert access.session(token)["name"]=="reviewer"
    assert access.allows("reviewer","Demo","read") and access.allows("reviewer","Demo","history")
    for action in ("write","operate"):
        assert not access.allows("reviewer","Demo",action)
    assert not access.allows("reviewer","other","read")
    access.revoke("reviewer","Demo")
    assert access.session(token) is None and not access.allows("reviewer","Demo","read")


def test_a_viewer_invitation_needs_an_expiry_in_the_future(tmp_path):
    import pytest
    access=Access(tmp_path/"private.sqlite")
    stored=password_hash("correct password for the test")
    for until in (None, int(time.time())-1):
        with pytest.raises(ValueError,match="Invitations require a future expiration"):
            access.enroll("reviewer",stored,"Demo","viewer",until)
    assert not access.allows("reviewer","Demo","read")

def test_project_grants_cannot_change_a_shared_password_or_other_project_sessions(tmp_path):
    import pytest
    access = Access(tmp_path/"private.sqlite")
    until = int(time.time())+360
    stored = password_hash("original password")
    access.enroll("alice",stored,"A","owner")
    a = access.login("alice","original password")
    assert access.select_project(a,access.session(a)["csrf"],None,"A")
    attack_hash = password_hash("new password")
    with pytest.raises(ValueError,match="Account already exists"):
        access.enroll("alice",attack_hash,"B","viewer",until)
    assert not access.allows("alice","B","read")
    assert access.login("alice","new password") is None
    access.enroll("alice",None,"B","viewer",until)
    assert access.allows("alice","A","operate") and access.allows("alice","B","read")
    b = access.login("alice","original password")
    assert access.select_project(b,access.session(b)["csrf"],None,"B")
    access.enroll("alice",None,"B","member",until)
    assert access.session(a) and not access.session(b)
    access.revoke("alice","B")
    assert access.session(a)
    access.reset_password("alice",attack_hash)
    assert not access.session(a) and not access.login("alice","original password")
    assert access.login("alice","new password")


def test_concurrent_enrollments_cannot_reassign_the_winning_identity(tmp_path):
    access = Access(tmp_path/"private.sqlite")
    secrets = ["first password", "second password"]
    verifiers = [password_hash(pw) for pw in secrets]
    def try_enroll(i):
        try:
            access.enroll("alice",verifiers[i],str(i),"owner")
            return i
        except ValueError:
            return None
    with ThreadPoolExecutor(2) as pool:
        winner, = (i for i in pool.map(try_enroll,range(2)) if i is not None)
    assert access.login("alice",secrets[winner])
    assert not access.login("alice",secrets[1-winner])
    assert access.readable_projects("alice") == [str(winner)]


def test_failed_logins_throttle_a_peer_without_disabling_an_account(tmp_path,monkeypatch):
    from gemba.accounts import access as auth
    access = Access(tmp_path/"private.sqlite")
    stored = password_hash("original password")
    access.enroll("alice",stored,"A","owner")
    access.enroll("bob",stored,"A","owner")
    waits=[]
    monkeypatch.setattr(auth,"LOGIN_BURST",2)
    monkeypatch.setattr(auth.time,"sleep",waits.append)
    for _ in range(2):
        assert access.login("alice","wrong","source-a") is None
    assert access.login("alice","original password","source-b")
    assert access.login("bob","original password","source-a")
    assert not waits
    assert access.login("alice","original password","source-a")
    assert len(waits)==1 and 0 < waits[0] <= auth.LOGIN_SPACING_MS/1000
    assert not access.login("alice","wrong","source-a")
    assert len(waits)==1


def test_the_account_name_is_accepted_with_capital_letters_and_outer_spaces(tmp_path,monkeypatch,caplog):
    from gemba.accounts import access as auth
    access = Access(tmp_path/"private.sqlite")
    access.enroll("alice",password_hash("original password"),"A","owner")
    assert access.session(access.login(" Alice ","original password"))["name"]=="alice"
    # Each spelling of the name uses the one limiter lane of the account. A new spelling gives no new guesses.
    monkeypatch.setattr(auth,"LOGIN_BURST",2)
    monkeypatch.setattr(auth.time,"sleep",lambda seconds: None)
    for spelling in ("alice","ALICE","Alice","aLice","alicE"):
        access.login(spelling,"wrong","source-a")
    assert access.login("alice","original password","source-a") is None
    # The service log tells why, and it does not have what the person typed.
    assert "Sign-in refused: wrong password" in caplog.text and "Sign-in refused: too many attempts" in caplog.text
    assert "ALICE" not in caplog.text and "wrong\n" not in caplog.text.replace("wrong password","")


def test_http_signin_accepts_the_account_name_with_a_capital_letter(tmp_path):
    from gemba.pages.web import create_app
    from starlette.testclient import TestClient
    origin="https://board.example.test"
    app=create_app(root=tmp_path/"state",project="A",origin=origin)
    app.state.access.enroll("owner",password_hash("owner password"),"A","owner")
    browser=TestClient(app,base_url=origin)
    assert browser.post("/login",data=dict(name="Owner",password="owner password"),headers={"origin":origin}).url.path=="/"
    assert browser.cookies["__Host-gemba_v2_device"]


def test_guesses_through_the_shared_tunnel_cannot_lock_out_a_browser_that_signed_in_before(tmp_path,monkeypatch):
    from gemba.accounts import access as auth
    access = Access(tmp_path/"private.sqlite")
    access.enroll("alice",password_hash("original password"),"A","owner")
    monkeypatch.setattr(auth.time,"sleep",lambda seconds: None)
    assert access.login("alice","original password","tunnel")
    device = access.remember_device("alice")
    # An attacker behind the same tunnel peer fills the account lane and the shared peer lane.
    for _ in range(auth.LOGIN_BURST + 2):
        access.login("alice","wrong","tunnel")
    for n in range(70):
        access.login(f"invented-{n}","wrong","tunnel")
    assert access.login("alice","original password","tunnel") is None
    assert access.login("alice","original password","tunnel","forged-device-token") is None
    assert access.login("alice","original password","tunnel",device)


def test_http_signin_gives_the_browser_a_device_cookie_that_survives_a_guessing_flood(tmp_path,monkeypatch):
    from gemba.pages.web import create_app
    from starlette.testclient import TestClient
    monkeypatch.setattr(time,"sleep",lambda seconds: None)
    origin="https://board.example.test"
    app=create_app(root=tmp_path/"state",project="A",origin=origin)
    app.state.access.enroll("owner",password_hash("owner password"),"A","owner")
    owner=TestClient(app,base_url=origin)
    attacker=TestClient(app,base_url=origin)
    hdr={"origin":origin}
    assert owner.post("/login",data=dict(name="owner",password="owner password"),headers=hdr).url.path=="/"
    assert owner.cookies["__Host-gemba_v2_device"]
    for _ in range(12):
        attacker.post("/login",data=dict(name="owner",password="wrong"),headers=hdr)
    assert attacker.post("/login",data=dict(name="owner",password="owner password"),headers=hdr).status_code==401
    assert owner.post("/login",data=dict(name="owner",password="owner password"),headers=hdr).url.path=="/"


def test_http_signin_ignores_forged_forwarded_client_headers(tmp_path):
    from gemba.pages.web import create_app
    from starlette.testclient import TestClient
    origin="https://board.example.test"
    app=create_app(root=tmp_path/"state",project="A",origin=origin)
    seen=[]
    app.state.access.login=lambda name,password,peer,device: seen.append(peer)
    response=TestClient(app,base_url=origin).post("/login",data=dict(name="owner",password="wrong"),
        headers={"origin":origin,"X-Forwarded-For":"spoofed-client","CF-Connecting-IP":"forged"})
    assert response.status_code==401 and seen==["testclient"]


def test_cli_grant_and_explicit_password_reset(tmp_path,monkeypatch):
    from gemba.accounts import manage
    import sys
    access = Access(tmp_path/"access.sqlite")
    access.enroll("alice",password_hash("original password"),"A","owner")
    base=["gemba-admin", "grant", "--data-root", str(tmp_path), "--name","alice"]
    monkeypatch.setattr(sys,"argv",base+["--project","B","--role","viewer","--until",str(int(time.time())+360),
                                         "--reason","Review the B release","--owner","alice"])
    monkeypatch.setattr(manage.getpass,"getpass",lambda *args: "original password")
    manage.main()
    token=access.login("alice","original password")
    assert token and access.allows("alice","B","read")
    monkeypatch.setattr(sys,"argv",[base[0],"reset-password",*base[2:]])
    monkeypatch.setattr(manage.getpass,"getpass",lambda *args: "rotated secret")
    manage.main()
    assert not access.session(token) and access.login("alice","rotated secret")


def test_cli_grant_and_revoke_need_the_password_of_a_current_owner(tmp_path,monkeypatch,capsys):
    from gemba.accounts import manage
    import pytest
    import sys
    access = Access(tmp_path/"access.sqlite")
    access.enroll("riley",password_hash("owner password"),"A","owner")
    access.enroll("mia",password_hash("member password"),"A","member",int(time.time())+600)
    grant=["gemba-admin","grant","--data-root",str(tmp_path),"--name","mia","--project","A","--role","owner",
           "--reason","Promote mia"]

    monkeypatch.setattr(sys,"argv",grant+["--owner","mia"])
    monkeypatch.setattr(manage.getpass,"getpass",lambda *args: "member password")
    with pytest.raises(SystemExit):
        manage.main()
    assert "current owner of every project" in capsys.readouterr().err
    monkeypatch.setattr(sys,"argv",grant+["--owner","riley"])
    monkeypatch.setattr(manage.getpass,"getpass",lambda *args: "wrong password")
    with pytest.raises(SystemExit):
        manage.main()
    assert not access.allows("mia","A","operate")

    monkeypatch.setattr(manage.getpass,"getpass",lambda *args: "owner password")
    manage.main()
    assert access.allows("mia","A","operate")
    monkeypatch.setattr(sys,"argv",["gemba-admin","revoke","--data-root",str(tmp_path),"--name","mia","--project","A",
                                    "--reason","Promotion ended","--owner","riley"])
    manage.main()
    assert not access.allows("mia","A","read")


def test_cli_department_delegation_needs_an_owner_and_a_maintainer_and_ends_with_the_grant(tmp_path,monkeypatch,capsys):
    from gemba.accounts import manage
    import pytest
    import sqlite3
    import sys
    access = Access(tmp_path/"access.sqlite")
    access.enroll("riley",password_hash("owner password"),"A","owner")
    access.enroll("mia",password_hash("maintainer password"),"A","maintainer",int(time.time())+600)
    access.enroll("guest",password_hash("guest password"),"A","viewer",int(time.time())+600)
    monkeypatch.setattr(manage.getpass,"getpass",lambda *args: "owner password")
    delegate=["gemba-admin","delegate","--data-root",str(tmp_path),"--project","A","--department","engineering",
              "--until",str(int(time.time())+300),"--reason","Cover engineering staffing","--owner","riley"]

    monkeypatch.setattr(sys,"argv",delegate+["--name","guest"])
    with pytest.raises(SystemExit):
        manage.main()
    assert "current project maintainer" in capsys.readouterr().err
    monkeypatch.setattr(sys,"argv",delegate+["--name","mia"])
    manage.main()
    assert access.delegated("mia","A","engineering") and not access.delegated("mia","A","qa")

    monkeypatch.setattr(sys,"argv",["gemba-admin","undelegate","--data-root",str(tmp_path),"--project","A",
                                    "--department","engineering","--name","mia","--reason","Cover ended","--owner","riley"])
    manage.main()
    assert not access.delegated("mia","A","engineering")
    access.delegate("mia","A","engineering",int(time.time())+300,"Cover again")
    access.enroll("mia",None,"A","viewer",int(time.time())+600,"Stepped back")
    access.enroll("mia",None,"A","maintainer",int(time.time())+600,"Returned")
    assert not access.delegated("mia","A","engineering")
    access.delegate("mia","A","engineering",int(time.time())+300,"Cover again")
    access.revoke("mia","A","Left the project")
    access.enroll("mia",None,"A","maintainer",int(time.time())+600,"Rejoined")
    assert not access.delegated("mia","A","engineering")
    with sqlite3.connect(tmp_path/"access.sqlite") as db:
        actions = [r[0] for r in db.execute("SELECT action FROM grant_changes WHERE name='mia' ORDER BY rowid")]
    assert actions == ["grant","delegate","undelegate","delegate","grant","grant","delegate","revoke","grant"]


def test_cli_source_project_records_repositories_with_the_owner_as_steward(tmp_path,monkeypatch,capsys):
    from gemba.accounts import manage
    from gemba.work.ledger import Ledger
    from gemba.work.workflow_v2 import Workflow
    import pytest
    import sys
    access = Access(tmp_path/"access.sqlite")
    access.enroll("riley",password_hash("owner password"),"A","owner")
    access.enroll("mia",password_hash("member password"),"A","member",int(time.time())+600)
    enroll=["gemba-admin","source-project","--data-root",str(tmp_path),"--project","A","--repo","owner/repo"]

    monkeypatch.setattr(sys,"argv",enroll+["--name","mia"])
    with pytest.raises(SystemExit):
        manage.main()
    assert "existing project owner" in capsys.readouterr().err
    monkeypatch.setattr(sys,"argv",enroll+["--name","riley"])
    manage.main()
    grant=Workflow(Ledger(tmp_path/"work.sqlite")).grant("A")
    assert (grant["steward"],grant["repos"],grant["hosts"])==("riley",["owner/repo"],[])


def test_sessions_from_before_project_scoping_must_sign_in_again(tmp_path):
    import sqlite3
    from gemba.accounts.access import digest
    path = tmp_path/"private.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE accounts(name TEXT PRIMARY KEY, password_hash TEXT NOT NULL);
            CREATE TABLE grants(name TEXT NOT NULL, project TEXT NOT NULL, role TEXT NOT NULL, until_s INTEGER,
                PRIMARY KEY(name, project));
            CREATE TABLE sessions(token_hash TEXT PRIMARY KEY, name TEXT NOT NULL, csrf TEXT NOT NULL,
                until_s INTEGER NOT NULL);
        """)
        db.execute("INSERT INTO accounts VALUES('alice',?)", (password_hash("original password"),))
        db.execute("INSERT INTO grants VALUES('alice','A','owner',NULL)")
        db.execute("INSERT INTO sessions VALUES(?,'alice','old csrf',?)", (digest("old token"), int(time.time())+3600))
    db.close()

    access = Access(path)

    assert access.session("old token") is None
    assert access.session(access.login("alice","original password"))["name"] == "alice"


def test_each_grant_change_records_who_what_why_and_the_policy_version(tmp_path):
    import getpass
    import json
    import sqlite3
    from gemba.accounts.access import POLICY_VERSION
    access = Access(tmp_path/"private.sqlite")
    started = int(time.time())
    access.enroll("alice",password_hash("original password"),"A","owner",reason="First owner")
    until = int(time.time())+360
    access.enroll("alice",None,"B","viewer",until,"Review the B release")
    access.enroll("alice",None,"B","viewer",until,"Same grant again")
    access.enroll("alice",None,"B","member",until,"Take the B to-dos")
    access.revoke("alice","B","Release reviewed")

    with sqlite3.connect(tmp_path/"private.sqlite") as db:
        rows = db.execute("SELECT action,name,project,previous,new,reason,policy FROM grant_changes ORDER BY rowid").fetchall()
        actors_and_times = db.execute("SELECT DISTINCT actor, at_s >= ? FROM grant_changes", (started,)).fetchall()
    viewer = json.dumps({"role":"viewer","until_s":until})
    member = json.dumps({"role":"member","until_s":until})
    assert rows == [
        ("grant","alice","A",None,json.dumps({"role":"owner","until_s":None}),"First owner",POLICY_VERSION),
        ("grant","alice","B",None,viewer,"Review the B release",POLICY_VERSION),
        ("grant","alice","B",viewer,member,"Take the B to-dos",POLICY_VERSION),
        ("revoke","alice","B",member,None,"Release reviewed",POLICY_VERSION),
    ]
    assert actors_and_times == [(getpass.getuser(), 1)]


def test_owner_bootstrap_reuses_the_v1_password_and_leaves_the_v1_database_unchanged(tmp_path,monkeypatch):
    import sqlite3
    import sys
    from gemba.accounts import manage
    legacy = tmp_path/"v1-clone.db"
    with sqlite3.connect(legacy) as db:
        db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO settings VALUES('password_hash',?)", (password_hash("v1 owner password"),))
    db.close()
    before = legacy.read_bytes()
    monkeypatch.setattr(sys,"argv",["gemba-admin","owner-from-v1","--data-root",str(tmp_path/"v2"),
                                    "--project","Demo","--name","riley","--legacy-db",str(legacy)])

    manage.main()

    access = Access(tmp_path/"v2"/"access.sqlite")
    assert access.login("riley","v1 owner password")
    assert access.allows("riley","Demo","operate")
    assert legacy.read_bytes() == before


def test_a_member_reads_and_acts_on_its_own_items_only(tmp_path):
    access = Access(tmp_path/"private.sqlite")
    access.enroll("mia",password_hash("member password"),"A","member",int(time.time())+360)

    assert access.allows("mia","A","read") and access.allows("mia","A","own_action")
    for action in ("write","triage","tune","operate","history"):
        assert not access.allows("mia","A",action)


def test_cli_a_new_account_on_a_board_with_accounts_needs_an_owner_to_confirm(tmp_path,monkeypatch,capsys):
    from gemba.accounts import manage
    import pytest
    import sys
    access = Access(tmp_path/"access.sqlite")
    access.enroll("riley",password_hash("owner password"),"A","owner")
    create=["gemba-admin","account","--data-root",str(tmp_path),"--name","eve","--project","A","--role","owner"]

    monkeypatch.setattr(sys,"argv",create)
    monkeypatch.setattr(manage.getpass,"getpass",lambda prompt: "eve's long new password")
    with pytest.raises(SystemExit):
        manage.main()
    assert "needs --owner" in capsys.readouterr().err
    assert not access.allows("eve","A","read")

    monkeypatch.setattr(sys,"argv",create+["--owner","riley"])
    monkeypatch.setattr(manage.getpass,"getpass",
                        lambda prompt: "owner password" if prompt.startswith("Owner") else "eve's long new password")
    manage.main()
    assert access.allows("eve","A","operate")


def test_the_last_current_owner_cannot_be_revoked_or_downgraded_by_any_caller(tmp_path,monkeypatch,capsys):
    from gemba.accounts import manage
    import pytest
    import sys
    access = Access(tmp_path/"access.sqlite")
    access.enroll("riley",password_hash("owner password"),"A","owner")
    access.enroll("expired",password_hash("other password"),"A","owner",int(time.time())-1)
    access.enroll("bob",password_hash("other password"),"A","owner",int(time.time())+600)

    # Bob can step down while the owner remains; an expired owner grant does not count as a second owner.
    access.revoke("bob","A")
    with pytest.raises(ValueError,match="needs another current owner before this owner can be revoked"):
        access.revoke("riley","A")
    with pytest.raises(ValueError,match="needs another current owner before this owner's role can change"):
        access.enroll("riley",None,"A","maintainer",int(time.time())+600)

    # The operator command reports the same refusal instead of a traceback.
    monkeypatch.setattr(manage.getpass,"getpass",lambda *args: "owner password")
    monkeypatch.setattr(sys,"argv",["gemba-admin","revoke","--data-root",str(tmp_path),"--project","A",
                                    "--name","riley","--reason","Step back","--owner","riley"])
    with pytest.raises(SystemExit):
        manage.main()
    assert "needs another current owner before this owner can be revoked" in capsys.readouterr().err
    assert [g for g in access.project_grants("A")[0] if g["name"]=="riley"]==[dict(name="riley",role="owner",until_s=None)]


def test_a_denied_check_writes_nothing_to_the_service_log_once_the_server_configures_logging(tmp_path,caplog):
    import logging.config
    from uvicorn.config import LOGGING_CONFIG
    access=Access(tmp_path/"private.sqlite")
    access.enroll("reviewer",password_hash("correct password for the test"),"Demo","viewer",int(time.time())+30)
    assert access.allows("reviewer","Demo","read")  # the board checks access before uvicorn starts
    logging.config.dictConfig(LOGGING_CONFIG)  # what uvicorn.run does at startup
    assert not access.allows("reviewer","Demo","write")
    assert [r.getMessage() for r in caplog.records if r.name.startswith("casbin")]==[]


def test_only_one_thread_is_inside_casbin_at_a_time(tmp_path):
    # On Python 3.11.0 to 3.11.7, two threads inside casbin at the same time can fail with SystemError (gh-106905).
    access = Access(tmp_path/"private.sqlite")
    access.enroll("reviewer", password_hash("correct password for the test"), "Demo", "viewer", int(time.time())+30)
    assert access.allows("reviewer", "Demo", "read")  # this builds the casbin enforcer of the active policy
    (enforcer,) = access.rules.enforcers.values()
    inside = []    # the threads that are inside casbin now
    together = []  # the number of threads inside casbin, recorded each time a thread goes in

    def slow_casbin_check(*request):
        inside.append(request)
        together.append(len(inside))
        time.sleep(0.05)
        inside.pop()
        return True
    enforcer.enforce = slow_casbin_check

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda _: access.allows("reviewer", "Demo", "read"), range(2)))

    assert answers == [True, True]
    assert together == [1, 1]


def test_personal_settings_saved_before_the_time_zone_existed_read_as_utc(tmp_path):
    access = Access(tmp_path/"access.sqlite")
    access.enroll("member", password_hash("synthetic password for migration"), "Widget", "member", int(time.time()) + 600)
    with closing(sqlite3.connect(tmp_path/"access.sqlite")) as db, db:
        db.execute("DROP TABLE personal_settings")
        db.execute("""CREATE TABLE personal_settings(name TEXT PRIMARY KEY REFERENCES accounts(name),
            theme TEXT NOT NULL, density TEXT NOT NULL, changed_s INTEGER NOT NULL)""")
        db.execute("INSERT INTO personal_settings VALUES ('member','dark','compact',1)")

    reopened = Access(tmp_path/"access.sqlite")

    # A row saved before the time zone and the Undo existed reads as UTC, with nothing to undo.
    assert reopened.personal_settings("member") == dict(theme="dark", density="compact", timezone="UTC", changed_s=1,
                                                        previous=None)
