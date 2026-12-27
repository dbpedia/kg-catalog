from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import daily_check


class DailyCheck(unittest.TestCase):
    def test_invalid_metadata_does_not_stop_later_checkers(self):
        cases = {
            "empty": "",
            "list": "[]",
            "scalar": "text",
            "bad-checker": "check-new-release: [check.py]",
            "no-checker": "id: no-checker",
            "valid": "check-new-release: check.py",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, content in cases.items():
                folder = Path(tmp) / name
                folder.mkdir()
                (folder / "metadata.yaml").write_text(content, encoding="utf-8")
            script = Path(tmp) / "valid" / "check.py"
            script.touch()

            with (
                patch.object(daily_check, "KGS_ROOT", tmp),
                patch.object(daily_check.os, "listdir", return_value=list(cases)),
                patch.object(daily_check.subprocess, "run") as run,
                patch.object(daily_check, "log") as log,
            ):
                daily_check.run_daily_check()

            run.assert_called_once_with(["python3", str(script)], check=True)
            for name in ("empty", "list", "scalar"):
                log.assert_any_call(f"Expected a YAML mapping in {name}/metadata.yaml, skipping.")
            log.assert_any_call("Expected a string for 'check-new-release' in bad-checker, skipping.")
            log.assert_any_call("No 'check-new-release' script for no-checker, skipping.")
