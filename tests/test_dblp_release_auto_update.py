import importlib.util
from datetime import date
from pathlib import Path
from unittest import mock
import tempfile
import unittest
import yaml


def _load_dblp_module():
    path = Path(__file__).resolve().parent.parent / "knowledge-graphs" / "dblp" / "dblp_release_auto_update.py"
    spec = importlib.util.spec_from_file_location("dblp_release_auto_update", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestDblpReleaseAutoUpdate(unittest.TestCase):
    def setUp(self):
        self.mod = _load_dblp_module()

    def test_get_current_yaml_version_returns_max_date_after_backfill(self):
        data = {
            "license": "https://creativecommons.org/publicdomain/zero/1.0/legalcode.rdf",
            "artifacts": [
                {
                    "versions": [
                        {"version": date(2026, 11, 1)},
                        {"version": date(2026, 10, 3)},
                    ]
                }
            ],
        }
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8") as tmp:
            yaml.dump(data, tmp, sort_keys=False)
            tmp_path = tmp.name

        try:
            with mock.patch.object(self.mod, "YAML_FILE", tmp_path):
                latest_date, _ = self.mod.get_current_yaml_version()
            self.assertEqual(latest_date, date(2026, 11, 1))
        finally:
            Path(tmp_path).unlink(missing_ok=True)

    def test_update_yaml_skips_duplicate_and_appends_new_version(self):
        data = {
            "license": "https://creativecommons.org/publicdomain/zero/1.0/legalcode.rdf",
            "artifacts": [
                {
                    "versions": [
                        {"version": date(2026, 11, 1)},
                        {"version": date(2026, 10, 3)},
                    ]
                }
            ],
        }
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8") as tmp:
            yaml.dump(data, tmp, sort_keys=False)
            tmp_path = tmp.name

        try:
            with (
                mock.patch.object(self.mod, "YAML_FILE", tmp_path),
                mock.patch.object(self.mod, "calculate_sha256", return_value="deadbeef"),
            ):
                self.mod.update_yaml(date(2026, 11, 1), "https://example.org/dblp.nt.gz", 123, data)
                self.assertEqual(len(data["artifacts"][0]["versions"]), 2)

                self.mod.update_yaml(date(2026, 12, 1), "https://example.org/dblp-new.nt.gz", 456, data)
                versions = [str(v["version"]) for v in data["artifacts"][0]["versions"]]
                self.assertEqual(versions, ["2026-11-01", "2026-10-03", "2026-12-01"])
        finally:
            Path(tmp_path).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
