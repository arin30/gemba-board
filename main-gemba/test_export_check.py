"""tools/export_check.py holds a public export while its history has private material."""

from pathlib import Path
import subprocess
import sys

CHECK = Path(__file__).resolve().parent.parent / "tools/export_check.py"
IDENTITY = ["-c", "user.name=Tester", "-c", "user.email=t@example.invalid"]

# The private values below are split in two so this file does not trip the check itself.


def test_the_export_check_finds_private_material_anywhere_in_history_and_never_prints_it(tmp_path):
    repo = tmp_path / "export"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "notes.txt").write_text("The board is at 192." + "168.10.30.\n")
    (repo / "deploy.key").write_text("-----BEGIN " + "PRIVATE KEY-----\nSYNTHETICKEYBYTES\n")
    (repo / "big.bin").write_bytes(b"0" * (1024 * 1024 + 1))
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    subprocess.run(["git", "-C", repo, *IDENTITY, "commit", "-q", "-m", "First"], check=True)
    # Removed at the tip, but still in the history that would be published.
    subprocess.run(["git", "-C", repo, "rm", "-q", "deploy.key", "big.bin"], check=True)
    subprocess.run(["git", "-C", repo, *IDENTITY, "commit", "-q", "-m", "Clean up\n\nssh build" + "host-7"], check=True)
    terms = tmp_path / "private-terms.txt"
    terms.write_text("buildhost-7\n")

    result = subprocess.run(
        [sys.executable, CHECK, "--terms", terms, "main"], cwd=repo, capture_output=True, text=True
    )

    assert result.returncode == 1
    open_findings = {
        " ".join(line.split()[1:3]) for line in result.stdout.splitlines() if line.startswith("open ")
    }
    assert open_findings == {
        "private-address notes.txt",
        "private-key deploy.key",
        "credential-file deploy.key",
        "large-object big.bin",
        "private-term commit",
    }
    assert result.stdout.splitlines()[-1] == "result: 5 open findings"
    for private in ("192." + "168.10.30", "SYNTHETICKEYBYTES", "buildhost-7"):
        assert private not in result.stdout


def test_findings_the_reviewer_accepted_with_a_reason_let_the_export_pass(tmp_path):
    repo = tmp_path / "export"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "test_hosts.py").write_text('HOST = "10.' + '0.0.5"\n')
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    subprocess.run(["git", "-C", repo, *IDENTITY, "commit", "-q", "-m", "Add a synthetic host"], check=True)
    first = subprocess.run([sys.executable, CHECK, "main"], cwd=repo, capture_output=True, text=True)
    finding = next(line.removeprefix("open ") for line in first.stdout.splitlines() if line.startswith("open "))
    accept = tmp_path / "accepted.txt"

    accept.write_text(finding + "\n")
    without_reason = subprocess.run(
        [sys.executable, CHECK, "--accept", accept, "main"], cwd=repo, capture_output=True, text=True
    )
    accept.write_text(finding + " # synthetic test address\n")
    with_reason = subprocess.run(
        [sys.executable, CHECK, "--accept", accept, "main"], cwd=repo, capture_output=True, text=True
    )

    assert first.returncode == 1
    assert without_reason.returncode == 1 and "has no reason" in without_reason.stderr
    assert with_reason.returncode == 0
    head = subprocess.run(["git", "-C", repo, "rev-parse", "main"], capture_output=True, text=True).stdout.strip()
    blob = subprocess.run(["git", "-C", repo, "rev-parse", "main:test_hosts.py"], capture_output=True, text=True).stdout.strip()
    assert with_reason.stdout.splitlines() == [
        "Gemba Factory export manifest",
        f"ref {head} main",
        f"file {blob} test_hosts.py",
        "identity Tester <t@example.invalid>",
        f"accepted private-address test_hosts.py blob {blob} lines 1 # synthetic test address",
        "result: 0 open findings",
    ]


def test_a_shallow_clone_is_refused_because_part_of_its_history_is_missing(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)
    for message in ("One", "Two"):
        subprocess.run(["git", "-C", origin, *IDENTITY, "commit", "-q", "--allow-empty", "-m", message], check=True)
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{origin}", str(shallow)], check=True)

    result = subprocess.run([sys.executable, CHECK, "main"], cwd=shallow, capture_output=True, text=True)

    assert result.returncode == 1
    assert "shallow" in result.stderr
    assert result.stdout == ""
