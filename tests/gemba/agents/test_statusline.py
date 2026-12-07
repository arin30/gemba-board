import json
import os
import subprocess
from pathlib import Path

STATUSLINE = Path(__file__).resolve().parents[3] / "gemba/agents/agent_host/statusline"


def test_the_status_line_saves_the_plan_usage_and_keeps_the_last_numbers_when_a_session_has_none(tmp_path):
    (tmp_path / ".gemba").mkdir()
    with_usage = {"session_id": "s1", "rate_limits": {"five_hour": {"used_percentage": 94.2, "resets_at": 1794000000},
                                                      "seven_day": {"used_percentage": 63, "resets_at": 1794400000}}}

    seven_day_only = {"session_id": "s2", "rate_limits": {"seven_day": {"used_percentage": 64, "resets_at": 1794400000}}}

    shown = [subprocess.run([str(STATUSLINE)], input=json.dumps(status), capture_output=True, text=True,
                            env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]}).stdout.strip()
             for status in (with_usage, seven_day_only, {"session_id": "s3"})]   # s3: a session before its first answer
    saved = json.loads((tmp_path / ".gemba" / "claude-usage.json").read_text())

    assert shown == ["5 h 94% · 7 d 63%", "7 d 64%", ""]
    assert (saved["session"], saved["seven_day"]["used_percentage"], "five_hour" in saved) == ("s2", 64, False)
