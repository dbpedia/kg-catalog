import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, XSD

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import update_kg_update_frequency as frequency


class UpdateFrequencyTests(unittest.TestCase):
    def test_counts_version_resources_with_shared_or_missing_labels(self):
        graph = Graph()
        databus = Namespace("https://dataid.dbpedia.org/databus#")
        kg = URIRef(frequency.KG_CATALOG + "/example")
        now = datetime.now(timezone.utc)
        for suffix, days, label in [("a", -1, "v1"), ("b", -2, "v1"),
                                    ("c", -3, None), ("old", -181, "v0"),
                                    ("future", 1, "v2")]:
            version = URIRef(f"https://example.org/{suffix}/version")
            graph.add((version, databus.group, kg))
            graph.add((version, DCTERMS.issued, Literal(now + timedelta(days=days), datatype=XSD.dateTime)))
            if label:
                graph.add((version, DCTERMS.hasVersion, Literal(label)))

        def query_local(query):
            return json.loads(graph.query(query).serialize(format="json"))

        with patch.object(frequency, "sparql", side_effect=query_local):
            self.assertEqual(frequency.get_updates_last_180_days(str(kg)), 3)
            self.assertEqual(frequency.get_updates_last_180_days(str(kg) + "-empty"), 0)

    def test_rejects_missing_or_invalid_aggregate(self):
        invalid = [[], None, {}, [{}, {}], [{}],
                   [{"updatesLast180Days": {"value": "-1"}}],
                   [{"updatesLast180Days": {"value": "1.5"}}],
                   [{"updatesLast180Days": {"value": "invalid"}}],
                   [{"updatesLast180Days": {"value": True}}]]
        for bindings in invalid:
            with self.subTest(bindings=bindings), patch.object(
                frequency, "sparql", return_value={"results": {"bindings": bindings}}
            ):
                with self.assertRaises(ValueError):
                    frequency.get_updates_last_180_days(frequency.KG_CATALOG + "/example")

    def test_missing_count_does_not_publish_or_stop_other_groups(self):
        first = frequency.KG_CATALOG + "/first"
        second = frequency.KG_CATALOG + "/second"
        responses = [{"results": {"bindings": []}},
                     {"results": {"bindings": [{"updatesLast180Days": {"value": "0"}}]}}]
        with patch.object(frequency, "moss_origin", return_value="https://example.org"), \
                patch.object(frequency, "get_kgs", return_value=[first, second]), \
                patch.object(frequency, "sparql", side_effect=responses), \
                patch.object(frequency, "publish_frequency") as publish:
            with self.assertRaisesRegex(SystemExit, "failed for 1 groups"):
                frequency.main()
            publish.assert_called_once_with(second, 0, endpoint="https://example.org")


if __name__ == "__main__":
    unittest.main()
