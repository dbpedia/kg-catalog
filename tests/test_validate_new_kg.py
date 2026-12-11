import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "validate_new_kg.py"

FIELDS = """### KG ID

demo-kg

### KG Title

Demo

### KG Short Abstract

Demo abstract.

### KG Full Description

Demo description.

### License

https://creativecommons.org/licenses/by/4.0/

### KG Homepage

https://example.org/

### KG Primary Domain

Cross-domain

### Keywords

a, b, c

### SPARQL Endpoint URL

_No response_

### KG Content (Artifacts, Versions and Distributions)

```yaml
{artifacts}
```"""

LICENSE = "https://creativecommons.org/licenses/by/4.0/"


def validate(artifacts):
    """Run the validator like the workflow does; return (exit code, GITHUB_OUTPUT text)."""
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "out"
        output.touch()
        env = dict(os.environ, ISSUE_BODY=FIELDS.format(artifacts=artifacts), GITHUB_OUTPUT=str(output))
        run = subprocess.run([sys.executable, str(SCRIPT)], env=env, cwd=tmp, capture_output=True, text=True)
        return run.returncode, output.read_text()


class MalformedArtifacts(unittest.TestCase):
    def assert_reported(self, artifacts, message):
        code, output = validate(artifacts)
        self.assertEqual(code, 0, "validator crashed instead of reporting an error")
        self.assertIn("status=failure", output)
        self.assertIn(message, output)

    def test_versions_written_as_dates(self):
        self.assert_reported(
            "- artifact: core\n  title: Core\n  versions:\n    - 2026-01-01",
            "Artifact #1, version #1: invalid YAML object.",
        )

    def test_versions_written_as_mapping(self):
        self.assert_reported(
            "- artifact: core\n  title: Core\n  versions:\n    version: 2026-01-01",
            "Artifact #1: versions must be a YAML list.",
        )

    def test_distribution_written_as_date(self):
        self.assert_reported(
            f"- artifact: core\n  title: Core\n  versions:\n    - version: v1\n      license: {LICENSE}\n"
            "      distributions:\n        - 2026-01-01",
            "Artifact #1, version #1, distribution #1: invalid YAML object.",
        )

    def test_valid_submission_still_passes(self):
        code, output = validate(
            f"- artifact: core\n  title: Core\n  versions:\n    - version: v1\n      license: {LICENSE}\n"
            "      distributions:\n        - file: https://example.org/data.ttl\n          format: ttl"
        )
        self.assertEqual(code, 0)
        self.assertIn("status=success", output)


if __name__ == "__main__":
    unittest.main()
