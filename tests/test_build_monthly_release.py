from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_monthly_release as release


ARTIFACT = release.DATABUS_ACCOUNT + "example/core/"


class MonthlyReleaseSummary(unittest.TestCase):
    def latest_version(self, versions):
        source, databus, moss = release.KINDS
        rows = []
        files = {"metadata.yaml": b"id: example"}
        for name, issued in versions:
            uri = ARTIFACT + name
            path = name + ".ttl"
            rows.append({"version_uri": uri, "file": path})
            files[path] = f'<{uri}> <{release.ISSUED}> "{issued}" .'.encode()

        snapshot = SimpleNamespace(
            manifests={
                source: [{"kg_id": "example", "path": "metadata.yaml"}],
                databus: rows,
                moss: [{"kg": "example"}],
            },
            hierarchy=[],
            read=lambda kind, path: files[path],
        )
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "catalog-summary.csv"
            release.write_summary(snapshot, {"example"}, "kg-catalog-2026-12",
                                  "2026-12-02T00:00:00Z", output)
            row, = release.read_csv_file(output)
        return row["latest_databus_version_uri"], row["latest_databus_version_issued_at_utc"]

    def test_fractional_second_wins_in_either_order(self):
        old = ("old", "2026-12-01T12:00:00Z")
        new = ("new", "2026-12-01T13:00:00.500+01:00")
        for versions in [(old, new), (new, old)]:
            with self.subTest(versions=versions):
                self.assertEqual(self.latest_version(versions),
                                 (ARTIFACT + "new", "2026-12-01T12:00:00.500000Z"))

    def test_equal_instants_use_version_uri_as_tiebreaker(self):
        a = ("a", "2026-12-01T12:00:00Z")
        b = ("b", "2026-12-01T07:00:00-05:00")
        for versions in [(a, b), (b, a)]:
            with self.subTest(versions=versions):
                self.assertEqual(self.latest_version(versions),
                                 (ARTIFACT + "b", "2026-12-01T12:00:00Z"))

    def test_invalid_and_naive_timestamps_leave_both_fields_empty(self):
        versions = [
            ("invalid", "not-a-date"),
            ("naive", "2026-12-01T13:00:00"),
            ("overflow", "9999-12-31T23:00:00-02:00"),
        ]
        self.assertEqual(self.latest_version(versions), ("", ""))
