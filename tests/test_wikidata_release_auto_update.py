import importlib.util
from datetime import date
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "knowledge-graphs" / "wikidata" / "wikidata_release_auto_update.py"
SPEC = importlib.util.spec_from_file_location("wikidata_release_auto_update", SCRIPT)
updater = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(updater)


class WikidataReleaseAutoUpdateTest(unittest.TestCase):
    def test_build_version_entry_omits_unverified_checksum(self):
        artifact = {"artifact": "truthy-beta", "title": "Wikidata Truthy RDF Dump - Beta"}
        with patch.object(updater, "fetch_file_size", return_value=123):
            entry = updater.build_version_entry(
                artifact,
                date(2026, 12, 28),
                "https://creativecommons.org/publicdomain/zero/1.0/",
            )
        self.assertEqual(len(entry["distributions"]), 2)
        for distribution in entry["distributions"]:
            self.assertNotIn("sha256", distribution)
            self.assertEqual(distribution["status"], "pending")


if __name__ == "__main__":
    unittest.main()
