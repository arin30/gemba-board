"""Check branches before a push for credentials, keys, private data and large objects.

Run it inside the repository that will be published and name every branch and tag
that will be pushed:

    python3 tools/export_check.py [--accept FILE] [--terms FILE] REF...

It reads every file version, commit message and tag message reachable from those
refs, so it checks the whole history, not only the newest files. It prints the
export manifest: the refs and their commits, the files at each ref, the names and
email addresses in the commits, the findings the reviewer accepted and the findings
still open. It never prints a matched value. It exits 1 while any finding is open.

--accept FILE: findings the reviewer checked and found harmless. Each line is a
finding copied from the output, without "open ", then " # " and the reason.

--terms FILE: private words to find, one per line, such as host or customer names.
Case is ignored. Keep this file out of the repository: the words are private too.
"""
import argparse
import re
import subprocess
import sys

LARGE_OBJECT_BYTES = 1024 * 1024

# Applied to every file version and to every commit and tag message.
CONTENT_RULES = {
    "private-key": rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY",
    "access-token": rb"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_\w{22,}|glpat-[\w-]{20}|xox[abprs]-[\w-]{10,}|AKIA[0-9A-Z]{16}|sk-[\w-]{20,})",
    "secret-value": rb"(?i)\b(?:password|passwd|secret|token|api[_-]?key)\b\s*[:=]\s*[\"'][^\"'\s]{8,}[\"']",
    "private-address": rb"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b",
    "home-directory": rb"(?:/Users|/home)/[\w.-]+/",
}

# Applied to every path that exists in any commit.
PATH_RULES = {
    "credential-file": r"(?:^|/)(?:\.env(?:\..+)?|id_(?:rsa|dsa|ecdsa|ed25519)|[^/]*\.(?:pem|key|p12|pfx|gpg|asc|kdbx))$",
    "database-file": r"\.(?:db|sqlite3?|sqlite-\w+)$",
    "archive-file": r"\.(?:tar|tgz|gz|zip|7z|xz|bz2)$",
    "transcript-file": r"\.jsonl$",
    "recovery-path": r"(?:^|/)recovery/",
    "private-note": r"(?:^|/)REMOVELATER\.md$",
}


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True, errors="replace")
    if result.returncode:
        raise SystemExit(f"export check: git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def reachable_objects(refs):
    """Yield (sha, type, path, content) for every object reachable from refs."""
    listing = subprocess.Popen(["git", "rev-list", "--objects", *refs], stdout=subprocess.PIPE)
    batch = subprocess.Popen(
        ["git", "cat-file", "--batch=%(objectname) %(objecttype) %(objectsize) %(rest)"],
        stdin=listing.stdout,
        stdout=subprocess.PIPE,
    )
    listing.stdout.close()
    for header in batch.stdout:
        sha, kind, size, path = header.decode("utf-8", "replace").rstrip("\n").split(" ", 3)
        content = batch.stdout.read(int(size))
        batch.stdout.read(1)  # the newline after each object
        yield sha, kind, path, content
    if listing.wait() or batch.wait():
        raise SystemExit("export check: git could not read the history of " + " ".join(refs))


def findings(refs, content_rules):
    found = []
    for sha, kind, path, content in reachable_objects(refs):
        if kind == "blob":
            where = f"{path} blob {sha}"
            if len(content) > LARGE_OBJECT_BYTES:
                found.append(f"large-object {where} {len(content)} bytes")
        elif kind in ("commit", "tag"):
            # Only the message: names and addresses in the header are listed as identities.
            content = content.partition(b"\n\n")[2]
            where = f"{kind} {sha} message"
        else:
            continue
        for rule, pattern in content_rules.items():
            lines = sorted({content.count(b"\n", 0, match.start()) + 1 for match in re.finditer(pattern, content)})
            if lines:
                found.append(f"{rule} {where} lines {','.join(map(str, lines))}")

    paths = set(git("log", "-m", "--name-only", "-z", "--format=", *refs).split("\0")) - {""}
    for path in sorted(paths):
        for rule, pattern in PATH_RULES.items():
            if re.search(pattern, path):
                found.append(f"{rule} {path}")
    return found


def main():
    parser = argparse.ArgumentParser(description="Check a proposed public export for private material.")
    parser.add_argument("refs", nargs="+", help="every branch and tag that will be pushed")
    parser.add_argument("--accept", help="file of reviewed findings, each followed by ' # ' and the reason")
    parser.add_argument("--terms", help="file of private words, one per line; keep it out of the repository")
    args = parser.parse_args()

    if git("rev-parse", "--is-shallow-repository").strip() != "false":
        raise SystemExit("export check: this clone is shallow, so part of the history is missing")

    content_rules = dict(CONTENT_RULES)
    if args.terms:
        with open(args.terms) as terms:
            words = [line.strip() for line in terms if line.strip()]
        if words:
            alternatives = b"|".join(re.escape(word.encode()) for word in words)
            content_rules["private-term"] = rb"(?i)\b(?:" + alternatives + rb")\b"

    accepted = {}
    if args.accept:
        with open(args.accept) as reviewed:
            for line in reviewed:
                finding, _, reason = line.strip().partition(" # ")
                if finding and not reason.strip():
                    raise SystemExit(f"export check: accepted finding has no reason: {finding}")
                if finding:
                    accepted[finding] = reason.strip()

    print("Gemba Factory export manifest")
    for ref in args.refs:
        print("ref", git("rev-parse", "--verify", f"{ref}^{{commit}}").strip(), ref)
        for entry in git("ls-tree", "-r", "--full-tree", ref).splitlines():
            mode_type_sha, path = entry.split("\t", 1)
            print("file", mode_type_sha.split()[2], path)
    identities = git("log", "--format=%an <%ae>%n%cn <%ce>", *args.refs).splitlines()
    for identity in sorted(set(identities)):
        print("identity", identity)

    found = findings(args.refs, content_rules)
    for finding in found:
        if finding in accepted:
            print(f"accepted {finding} # {accepted[finding]}")
    still_open = [finding for finding in found if finding not in accepted]
    for finding in still_open:
        print("open", finding)
    print(f"result: {len(still_open)} open findings")
    sys.exit(1 if still_open else 0)


if __name__ == "__main__":
    main()
