import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
DESCRIPTION = """First paragraph.

### Dataset details

The graph describes several data sources.

### License

The source has its own licensing notes.

```text
### License
This is an example heading inside code.
```"""
ARTIFACTS = """```yaml
- artifact: core
  title: Main dataset
  versions:
    - version: '2026.01.01'
      license: https://example.org/license
      distributions:
        - file: https://example.org/data.ttl
          format: ttl
```"""


def submission(description=DESCRIPTION, abstract="Example knowledge graph."):
    fields = {
        "KG ID": "example-kg",
        "KG Title": "Example KG",
        "KG Short Abstract": abstract,
        "KG Full Description": description,
        "License": "https://example.org/license",
        "KG Homepage": "https://example.org/",
        "KG Primary Domain": "Cross-domain",
        "Keywords": "rdf, graph, example",
        "SPARQL Endpoint URL": "_No response_",
        "KG Maintainer Name": "_No response_",
        "KG Maintainer Contact": "contact@example.org",
        "KG Maintainer GitHub Username": "_No response_",
        "KG Content (Artifacts, Versions and Distributions)": ARTIFACTS,
    }
    return "\n\n".join(f"### {name}\n\n{value}" for name, value in fields.items())


class IssueDescriptionTests(unittest.TestCase):
    def run_script(self, name, body, directory):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / name)], cwd=directory,
            env={**os.environ, "ISSUE_BODY": body, "GITHUB_OUTPUT": ""},
            text=True, capture_output=True, check=True,
        )

    def test_generated_metadata_preserves_markdown_and_other_form_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            self.run_script("generate_metadata.py", submission(), directory)
            path = Path(directory) / "knowledge-graphs/example-kg/metadata.yaml"
            metadata = yaml.safe_load(path.read_text())
            self.assertEqual(metadata["description"], DESCRIPTION)
            self.assertEqual(metadata["license"], "https://example.org/license")
            self.assertEqual(metadata["maintainers"], [{"contact": "contact@example.org"}])
            self.assertNotIn("sparql", metadata)
            self.assertEqual(metadata["artifacts"][0]["versions"][0]["distributions"][0]["status"], "pending")

    def test_validator_accepts_description_with_headings(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_script("validate_new_kg.py", submission(), directory)
            self.assertIn("KG Metadata Validation Passed", result.stdout)

    def test_inline_backticks_and_fenced_examples_preserve_form_fields(self):
        for description in (
            "```example```",
            "~~~text `example`\n### License\nexample\n~~~",
            "```text\n### License\nexample\n```",
        ):
            with self.subTest(description=description), tempfile.TemporaryDirectory() as directory:
                body = submission(description)
                result = self.run_script("validate_new_kg.py", body, directory)
                self.assertIn("KG Metadata Validation Passed", result.stdout)
                self.run_script("generate_metadata.py", body, directory)
                path = Path(directory) / "knowledge-graphs/example-kg/metadata.yaml"
                metadata = yaml.safe_load(path.read_text())
                self.assertEqual(metadata["description"], description)
                self.assertEqual(metadata["license"], "https://example.org/license")

    def test_validator_counts_text_after_abstract_heading(self):
        abstract = "Example abstract.\n\n### Details\n\n" + "a" * 300
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_script("validate_new_kg.py", submission("Description.", abstract), directory)
            self.assertIn("Abstract exceeds maximum length of 300 characters.", result.stdout)


if __name__ == "__main__":
    unittest.main()
