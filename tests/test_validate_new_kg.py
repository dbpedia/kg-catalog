import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = ROOT / "scripts" / "validate_new_kg.py"


DEFAULT_ARTIFACTS = """\
- artifact: core
  title: Core data
  versions:
    - version: v1
      license: https://example.org/license
      distributions:
        - file: https://example.org/core.nt
          format: nt
"""


def issue_body(kg_id, artifacts=DEFAULT_ARTIFACTS):
    return f"""### KG ID
{kg_id}

### KG Title
Test Knowledge Graph

### KG Short Abstract
Short summary.

### KG Full Description
Longer description.

### License
https://example.org/license

### KG Homepage
https://example.org/

### KG Primary Domain
Cross-domain

### Keywords
one, two, three

### SPARQL Endpoint URL
_No response_

### KG Content (Artifacts, Versions and Distributions)
{artifacts}"""


def run_validator(artifacts=DEFAULT_ARTIFACTS):
    with tempfile.TemporaryDirectory() as tmp:
        output_file = Path(tmp) / "github-output.txt"
        env = os.environ.copy()
        env["ISSUE_BODY"] = issue_body(
            f"test-malformed-kg-{uuid4().hex}", artifacts
        )
        env["GITHUB_OUTPUT"] = str(output_file)
        env["PYTHONIOENCODING"] = "utf-8"
        process = subprocess.run(
            [sys.executable, str(VALIDATOR)],
            cwd=tmp,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        output = (
            output_file.read_text(encoding="utf-8")
            if output_file.exists()
            else ""
        )
        return process, output


class ValidatorMalformedStructureTests(unittest.TestCase):
    def assert_validation_failure(self, artifacts, expected_message):
        process, output = run_validator(artifacts)

        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertNotIn("Traceback", process.stderr)
        self.assertIn("status=failure", output)
        self.assertIn(expected_message, output)

    def test_scalar_versions_is_reported_as_validation_error(self):
        artifacts = """\
- artifact: core
  title: Core data
  versions: "1.0"
"""
        self.assert_validation_failure(
            artifacts,
            "Artifact #1: versions must be a list.",
        )

    def test_non_mapping_version_is_reported_as_validation_error(self):
        artifacts = """\
- artifact: core
  title: Core data
  versions:
    - "1.0"
"""
        self.assert_validation_failure(
            artifacts,
            "Artifact #1, version #1: invalid YAML object.",
        )

    def test_scalar_distributions_is_reported_as_validation_error(self):
        artifacts = """\
- artifact: core
  title: Core data
  versions:
    - version: v1
      license: https://example.org/license
      distributions: "https://example.org/core.nt"
"""
        self.assert_validation_failure(
            artifacts,
            "Artifact #1, version #1: distributions must be a list.",
        )

    def test_non_mapping_distribution_is_reported_as_validation_error(self):
        artifacts = """\
- artifact: core
  title: Core data
  versions:
    - version: v1
      license: https://example.org/license
      distributions:
        - "https://example.org/core.nt"
"""
        self.assert_validation_failure(
            artifacts,
            "Artifact #1, version #1, distribution #1: invalid YAML object.",
        )

    def test_valid_submission_passes_validation(self):
        process, output = run_validator()

        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn("status=success", output)


if __name__ == "__main__":
    unittest.main()
