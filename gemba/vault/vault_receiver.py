"""Forced SSH command for a separately administered Gemba recovery destination."""
import argparse
from pathlib import Path
import os,json,sys,tempfile
from gemba.vault.operator_receipts import _trusted
from gemba.work.protection import GPG, Policy, Vault, Held
from gemba.vault.vault_catalog import Catalog, private_root

def receive(config,source):
    settings=json.loads(_trusted(config,65536))
    if os.environ.get("SSH_ORIGINAL_COMMAND")!="gemba-store-operator-event":
        raise Held("Restricted vault identity")
    policy=Policy(settings["vault"],settings["signer"],tuple(settings["recipients"]))
    base=private_root(settings["root"])
    catalog=Catalog(base,settings["board"])
    keys=GPG(settings["gpg_home"])
    limit=settings.get("max_bytes",16*1024*1024)
    if type(limit) is not int or not 1024<=limit<=512*1024*1024:raise Held("Invalid vault input envelope")
    # The encrypted storage routine validates the entire manifest and writes a signed immutable receipt.
    # Keep transfer plaintext in an anonymous temporary file, including on process death.
    with tempfile.TemporaryFile(dir=base) as tmp:
        total=0
        while chunk:=source.read(65536):
            total+=len(chunk)
            if total>limit:raise Held("Vault input exceeds its approved limit")
            tmp.write(chunk)
        tmp.seek(0)
        allowed=settings.get("projects")
        if not isinstance(allowed,list) or not allowed or not all(isinstance(p,str) and p for p in allowed):
            raise Held("A recovery sender needs an explicit project grant")
        return Vault(base,policy,keys).store(tmp,allowed_projects=set(allowed),catalog=catalog)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",type=Path,required=True)
    args=parser.parse_args()
    os.umask(0o077)
    sys.stdout.buffer.write(receive(args.config,sys.stdin.buffer))

if __name__=="__main__":main()
