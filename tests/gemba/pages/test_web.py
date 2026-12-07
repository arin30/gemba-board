import tempfile
import time

from starlette.testclient import TestClient
from gemba.accounts.access import password_hash
from gemba.pages.web import create_app

def test_web_roles_and_todos():
    origin="https://board.example.test"
    with tempfile.TemporaryDirectory() as root:
        app=create_app(root=root,project="Demo",origin=origin)
        access=app.state.access
        stored=password_hash("long test password")
        access.enroll("owner",stored,"Demo","owner")
        access.enroll("reviewer",stored,"Demo","viewer",int(time.time())+600)
        client=TestClient(app,base_url=origin)
        viewer=TestClient(app,base_url=origin)
        hdr={"origin":origin}
        for c,name in ((client,"owner"),(viewer,"reviewer")):
            assert c.post("/login",data={"name":name,"password":"long test password"},headers=hdr).url.path=="/"
        csrf=access.session(client.cookies["__Host-gemba_v2"])["csrf"]
        data={"csrf":csrf,"key":"first","kind":"todo","title":"Verify staged release"}
        assert viewer.post("/work",data=data,headers=hdr).status_code==403
        assert client.post("/work",data=data,headers={"origin":"https://other.test"}).status_code==403
        assert client.post("/work",data={**data,"csrf":"bad"},headers=hdr).status_code==403
        result=client.post("/work",data=data,headers=hdr)
        assert result.url.path==client.post("/work",data=data,headers=hdr).url.path
        ops=client.get("/api/operations")
        assert ops.status_code==200
        action=app.state.ledger.list_actions("Demo","owner")[0]
        payload={"csrf":csrf,"key":"close","version":action["version"],"evidence":"Checked"}
        close_url=f"/work/{action['work_id']}/actions/{action['id']}/complete"
        assert client.post(close_url,data=payload,headers=hdr).status_code==200
        assert app.state.ledger.get_work("Demo",action["work_id"])["state"]=="done"
        access.revoke("reviewer","Demo")
        assert viewer.get("/").url.path=="/login"
