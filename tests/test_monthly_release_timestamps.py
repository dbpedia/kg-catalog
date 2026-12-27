import csv
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from rdflib import Graph, Literal, URIRef

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import build_monthly_release as release


class MonthlyReleaseTimestampTests(unittest.TestCase):
    def test_latest_version_with_fractional_seconds(self):
        base = release.DATABUS_ACCOUNT + 'example/artifact/'
        older, newer = base + 'old', base + 'new'
        snapshot = Mock()
        snapshot.manifests = {
            release.KINDS[0]: [{'kg_id': 'example', 'path': 'metadata.yaml'}],
            release.KINDS[1]: [{'version_uri': older}, {'version_uri': newer}],
            release.KINDS[2]: [{'kg': 'example'}],
        }
        snapshot.hierarchy = []
        snapshot.read.return_value = b'title: Example\n'
        graphs = []
        for uri, issued in [(older, '2026-12-01T12:00:00Z'),
                            (newer, '2026-12-01T13:00:00.500+01:00')]:
            graph = Graph()
            graph.add((URIRef(uri), release.ISSUED, Literal(issued)))
            graphs.append(graph)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'summary.csv'
            with patch.object(release, 'parse_rdf', side_effect=graphs):
                release.write_summary(snapshot, ['example'], 'kg-catalog-2026-12', '', output)
            with output.open() as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual(row['latest_databus_version_uri'], newer)
            self.assertEqual(row['latest_databus_version_issued_at_utc'], '2026-12-01T12:00:00.500000Z')
