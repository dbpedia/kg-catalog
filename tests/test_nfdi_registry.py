import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import import_nfdi_registry as importer


SOURCE = "http://kgi.services.base4nfdi.de/entity/KGR1"


def row(**values):
    return {key: {"value": value} for key, value in values.items()}


class RegistryImportTests(unittest.TestCase):
    def setUp(self):
        self.candidates = importer.collect_candidates([
            {**row(dataset=SOURCE, description="A graph", landing="https://example.org/",
                   download="https://example.org/data.ttl.gz"),
             "title": {"value": "Example KG", "xml:lang": "en"}},
            row(dataset=SOURCE, title="Example KG", access="https://example.org/query"),
        ])
        self.review = {
            "source": SOURCE, "id": "example-kg", "domains": ["Cross-domain"],
            "license": "https://creativecommons.org/licenses/by/4.0/",
            "keywords": ["rdf", "graph"], "version": "2026-12-01",
            "downloads": ["https://example.org/data.ttl.gz"],
        }

    def test_inventory_deduplicates_and_flags_existing_titles(self):
        importer.add_matches(self.candidates, [("existing", "Example KG", "")])
        item = self.candidates[SOURCE]
        self.assertEqual(item["english_title"], ["Example KG"])
        self.assertEqual(item["possible_catalog_matches"], ["existing"])
        self.assertEqual(item["access"], ["https://example.org/query"])

    def test_reviewed_draft_preserves_provenance_and_disables_publication(self):
        drafts = importer.make_drafts(self.candidates, [self.review], set())
        record = drafts["example-kg"]
        self.assertFalse(record["moss-publish"])
        self.assertFalse(record["databus-publish"])
        self.assertIn(SOURCE, record["description"])
        dist = record["artifacts"][0]["versions"][0]["distributions"][0]
        self.assertEqual(dist, {"file": "https://example.org/data.ttl.gz",
                                "format": "ttl", "compression": "gz", "status": "pending"})

    def test_rejects_existing_ids_and_unreviewed_fields(self):
        with self.assertRaises(ValueError):
            importer.make_drafts(self.candidates, [self.review], {"example-kg"})
        for key, value in [("domains", ["unknown"]), ("license", ""), ("version", ""),
                           ("downloads", ["https://example.org/query"])]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                importer.make_drafts(self.candidates, [{**self.review, key: value}], set())

    def test_explicit_provider_distribution_and_validation(self):
        review = {**self.review, "distributions": [
            {"file": "https://example.org/file", "format": "nt", "size": 42}
        ]}
        record = importer.make_drafts(self.candidates, [review], set())["example-kg"]
        self.assertEqual(record["artifacts"][0]["versions"][0]["distributions"][0]["size"], 42)
        review["distributions"][0]["sha256"] = "bad"
        with self.assertRaises(ValueError):
            importer.make_drafts(self.candidates, [review], set())

    def test_staging_refuses_overwrite_and_catalog_directory(self):
        drafts = importer.make_drafts(self.candidates, [self.review], set())
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            output = Path(directory) / "drafts"
            importer.write_drafts(output, drafts, repo)
            path = output / "example-kg" / "metadata.yaml"
            self.assertEqual(yaml.safe_load(path.read_text())["id"], "example-kg")
            with self.assertRaises(ValueError):
                importer.write_drafts(output, drafts, repo)
            with self.assertRaises(ValueError):
                importer.write_drafts(repo / "knowledge-graphs", drafts, repo)

    def test_catalog_index_requires_directory_but_accepts_empty_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            with self.assertRaises(ValueError):
                importer.catalog_index(repo)
            (repo / "knowledge-graphs").mkdir()
            self.assertEqual(importer.catalog_index(repo), [])

    def test_staging_rejects_symlink_escape_before_writing_any_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            catalog = repo / "knowledge-graphs" / "other-kg"
            catalog.mkdir(parents=True)
            output = Path(directory) / "drafts"
            output.mkdir()
            (output / "other-kg").symlink_to(catalog, target_is_directory=True)
            with self.assertRaises(ValueError):
                importer.write_drafts(output, {"example-kg": {}, "other-kg": {}}, repo)
            self.assertFalse((output / "example-kg" / "metadata.yaml").exists())
            self.assertFalse((catalog / "metadata.yaml").exists())

    @patch.object(importer, "urlopen", side_effect=OSError("offline"))
    def test_registry_failure_is_reported(self, _request):
        with self.assertRaises(OSError):
            importer.fetch_rows()


if __name__ == "__main__":
    unittest.main()
