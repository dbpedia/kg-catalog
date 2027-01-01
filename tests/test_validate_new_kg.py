import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

import yaml


ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = ROOT / "scripts" / "validate_new_kg.py"
GENERATOR = ROOT / "scripts" / "generate_metadata.py"


def issue_body(kg_id):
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
- artifact: core
  title: Core data
  versions:
    - version: v1
      license: https://example.org/license
      distributions:
        - file: https://example.org/core.nt
          format: nt
"""


def run_script(script, body, cwd):
    with tempfile.TemporaryDirectory() as output_dir:
        output_file = Path(output_dir) / "github-output.txt"
        env = os.environ.copy()
        env["ISSUE_BODY"] = body
        env["GITHUB_OUTPUT"] = str(output_file)
        env["PYTHONIOENCODING"] = "utf-8"
        process = subprocess.run(
            [sys.executable, str(script)],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        output = output_file.read_text(encoding="utf-8") if output_file.exists() else ""
        return process, output


class ValidatorTests(unittest.TestCase):
    def test_existing_kg_id_is_rejected_from_another_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            process, output = run_script(VALIDATOR, issue_body("dblp"), tmp)

        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn("status=failure", output)
        self.assertIn("KG ID 'dblp' already exists in the catalog.", output)

    def test_new_kg_id_passes_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            process, output = run_script(
                VALIDATOR, issue_body(f"test-new-kg-{uuid4().hex}"), tmp
            )

        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn("status=success", output)


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "repo"
        scripts = self.repo / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy2(GENERATOR, scripts / "generate_metadata.py")
        self.generator = scripts / "generate_metadata.py"

    def test_refuses_to_overwrite_existing_metadata(self):
        metadata_file = (
            self.repo / "knowledge-graphs" / "dblp" / "metadata.yaml"
        )
        metadata_file.parent.mkdir(parents=True)
        metadata_file.write_text("existing: record\n", encoding="utf-8")

        process, _ = run_script(
            self.generator, issue_body("dblp"), self.tmp.name
        )

        self.assertNotEqual(process.returncode, 0)
        self.assertIn("Metadata already exists", process.stderr)
        self.assertEqual(
            metadata_file.read_text(encoding="utf-8"), "existing: record\n"
        )

    def test_creates_metadata_for_new_kg_id(self):
        process, _ = run_script(
            self.generator, issue_body("new-test-kg"), self.tmp.name
        )

        self.assertEqual(process.returncode, 0, process.stderr)
        metadata_file = (
            self.repo / "knowledge-graphs" / "new-test-kg" / "metadata.yaml"
        )
        data = yaml.safe_load(metadata_file.read_text(encoding="utf-8"))
        self.assertEqual(data["id"], "new-test-kg")


if __name__ == "__main__":
    unittest.main()
