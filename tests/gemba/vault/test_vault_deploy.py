import shutil
import subprocess
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[3] / "deploy"
BASH = shutil.which("bash")


def test_install_vault_stops_without_the_board_address(tmp_path):
    (tmp_path / "hostname").write_text("#!/bin/sh\necho gemba-vault\n")
    (tmp_path / "hostname").chmod(0o755)
    result = subprocess.run([BASH, str(DEPLOY / "install-vault.sh"), "gemba_board.whl", "board-id", "sender.pub"],
                            env={"PATH": str(tmp_path)}, capture_output=True, text=True)
    assert result.returncode == 1
    assert "Give the IPv4 address of the board machine as the fourth argument." in result.stderr
