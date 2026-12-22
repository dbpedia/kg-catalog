from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from rdflib import BNode, Graph, Literal, URIRef
from rdflib.namespace import RDF, RDFS, XSD
import requests
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from distribution_checks import CheckResult, CheckSkip
from distribution_inventory import CATALOG, Registration
import moss_entry
import publish_distribution_observations as publication
from test_distribution_inventory import dskg_query

MON = publication.MON
STAGING = "https://staging.example.org"
RUN = "https://github.com/dbpedia/kg-catalog/actions/runs/42"
GROUP = CATALOG + "/dskg"
VERSION = GROUP + "/dskg/1.0"
SOURCE = "https://zenodo.org/records/4478921/files/DSKG.rdf?download=1"
DIGEST = "f3979683c137e77585f9f9b3a21cedd5ad4fd840facbd21efcab2b3944b396ac"
REGISTRATION = Registration(GROUP, VERSION, VERSION + "#dskg.rdf", VERSION + "/dskg.rdf",
                            SOURCE, DIGEST, DIGEST, None)


def check(kind, outcome, day, *, digest=None, registration=REGISTRATION):
    return CheckResult(registration, kind, uuid4().urn,
                       datetime(2026, 11, day, 12, tzinfo=timezone.utc),
                       outcome, 200, 8, digest)


class ObservationPublication(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.report = Path(work.name) / "monitoring.ttl"

    def test_records_serialize_and_feed_the_frontend_query(self):
        match = check("integrity", "match", 23, digest=DIGEST)
        access = check("access", "readable", 27)
        timeout = check("integrity", "timeout", 28)
        skip = CheckSkip(REGISTRATION, "integrity", datetime(2026, 11, 29, tzinfo=timezone.utc),
                         "file-byte-limit")
        publication.write_report(self.report, [match, access, timeout, skip], RUN)
        graph = Graph().parse(self.report, format="turtle")
        skipped, = graph.subjects(RDF.type, MON.Skip)
        self.assertIn((skipped, MON.reason, Literal("file-byte-limit")), graph)
        self.assertIsNone(graph.value(skipped, MON.checkedAt))
        bad = URIRef(timeout.observation_id)
        self.assertIn((bad, MON.bytesReceived, Literal(8)), graph)
        self.assertIn((bad, MON.run, URIRef(RUN)), graph)
        self.assertIsNone(graph.value(bad, MON.computedSha256))
        self.assertEqual({row.view: str(row.observation) for row in graph.query(dskg_query())}, {
            MON.latestAccess: access.observation_id, MON.latestIntegrity: timeout.observation_id,
            MON.lastComparison: match.observation_id,
        })
        publication.write_report(self.report, [skip], RUN)
        self.assertEqual(list(Graph().parse(self.report, format="turtle").subjects(RDF.type, MON.Skip)), [skipped])

    def test_dry_run_validates_without_accessing_moss(self):
        publication.write_report(self.report, [check("access", "readable", 27)], RUN)
        with patch.object(publication, "read_entry") as read, patch.object(publication, "save_entry") as save:
            self.assertEqual(publication.publish_report(self.report, endpoint=STAGING), {GROUP: 1})
            read.assert_not_called()
            save.assert_not_called()

    def test_report_only_artifact_validates_offline_and_blocks_all_moss_access(self):
        regular = check("access", "readable", 27)
        catalog = check("access", "readable", 10)
        publication.write_report(self.report, [catalog], RUN, report_only=True)
        graph = Graph().parse(self.report, format="turtle")
        graph += publication.observation_graph([regular], RUN)
        graph.serialize(destination=self.report, format="turtle")
        with patch.object(publication, "read_entry") as read, patch.object(publication, "save_entry") as save:
            self.assertEqual(publication.publish_report(self.report), {catalog.registration.group: 2})
            with self.assertRaisesRegex(ValueError, "report-only"):
                publication.publish_report(self.report, dry_run=False)
            read.assert_not_called()
            save.assert_not_called()

    def test_retry_after_lost_save_confirmation_uses_the_same_report(self):
        old = check("access", "readable", 23)
        new = check("access", "timeout", 28)
        note = BNode()
        existing = publication.observation_graph([old], RUN)
        existing.add((URIRef(old.observation_id), RDFS.seeAlso, note))
        existing.add((note, RDFS.label, Literal("Publisher follow-up")))
        stored = [existing.serialize(format="turtle", encoding="utf-8")]
        publication.write_report(self.report, [new], RUN)
        original_report = self.report.read_bytes()

        def read(url, **kwargs):
            self.assertEqual(url, f"{STAGING}/entries/{GROUP.split('://', 1)[1]}/{publication.MODULE}")
            self.assertEqual(kwargs["headers"], {"Accept": "text/turtle"})
            return Mock(status_code=200, history=[], content=stored[0])

        def save(url, **kwargs):
            self.assertEqual(url, f"{STAGING}/api/v1/save-entry")
            self.assertEqual(kwargs["params"], {"resource": GROUP, "module": publication.MODULE})
            self.assertFalse(kwargs["allow_redirects"])
            stored[0] = kwargs["data"]
            raise requests.Timeout("response lost after save")

        with patch.dict("os.environ", {"MOSS_STAGING_API_KEY": "test-key"}), \
                patch.object(moss_entry.requests, "get", side_effect=read), \
                patch.object(moss_entry.requests, "post", side_effect=save) as post:
            with self.assertRaisesRegex(RuntimeError, "MOSS save request failed"):
                publication.publish_report(self.report, endpoint=STAGING, dry_run=False)
            self.assertEqual(publication.publish_report(self.report, endpoint=STAGING, dry_run=False), {GROUP: 0})
            post.assert_called_once()

        persisted = Graph().parse(data=stored[0], format="turtle")
        self.assertEqual(set(persisted.subjects(RDF.type, MON.Check)),
                         {URIRef(old.observation_id), URIRef(new.observation_id)})
        preserved_note = persisted.value(URIRef(old.observation_id), RDFS.seeAlso)
        self.assertEqual(persisted.value(preserved_note, RDFS.label), Literal("Publisher follow-up"))
        self.assertEqual(self.report.read_bytes(), original_report)

    def test_conflicting_observation_id_cannot_overwrite_history(self):
        original = check("access", "readable", 27)
        saved = publication.observation_graph([original], RUN)
        subject = URIRef(original.observation_id)
        saved.set((subject, MON.method, Literal("GET", datatype=XSD.string)))
        self.assertEqual(publication.append_observations(saved, publication.observation_graph([original], RUN)), 0)
        publication.write_report(self.report, [replace(original, outcome="timeout")], RUN)
        with patch.object(publication, "read_entry", return_value=saved), \
                patch.object(publication, "save_entry") as save:
            with self.assertRaisesRegex(ValueError, "different content"):
                publication.publish_report(self.report, dry_run=False)
            save.assert_not_called()
        self.assertEqual(saved.value(subject, MON.outcome), MON.readable)

    def test_new_groups_are_saved_sequentially_in_the_monitoring_module(self):
        second_group = CATALOG + "/another"
        second = replace(REGISTRATION, group=second_group, version=VERSION.replace(GROUP, second_group),
                         file=REGISTRATION.file.replace(GROUP, second_group),
                         distribution=REGISTRATION.distribution.replace(GROUP, second_group))
        publication.write_report(self.report, [check("access", "readable", 27),
                                               check("access", "notFound", 27, registration=second)], RUN)
        calls = []

        def read(group, module, **kwargs):
            self.assertTrue(kwargs["allow_missing"])
            calls.append(("read", group, module))
            return Graph()

        def save(group, module, graph, **kwargs):
            self.assertEqual(set(graph.objects(None, MON.group)), {URIRef(group)})
            calls.append(("save", group, module))

        with patch.object(publication, "read_entry", side_effect=read), \
                patch.object(publication, "save_entry", side_effect=save):
            self.assertEqual(publication.publish_report(self.report, dry_run=False), {second_group: 1, GROUP: 1})
            self.assertEqual(calls, [(action, group, publication.MODULE)
                                     for group in (second_group, GROUP) for action in ("read", "save")])

    def test_rejects_misattributed_files_and_invented_digests_before_saving(self):
        match = check("integrity", "match", 27, digest=DIGEST)
        malformed = [
            publication.observation_graph([replace(match, registration=replace(
                REGISTRATION, file=CATALOG + "/other/other/1/file.rdf"))], RUN),
            publication.observation_graph([replace(match, outcome="timeout")], RUN),
        ]
        with patch.object(publication, "read_entry") as read, patch.object(publication, "save_entry") as save:
            for graph in malformed:
                graph.serialize(self.report, format="turtle")
                with self.assertRaises(ValueError):
                    publication.publish_report(self.report, dry_run=False)
            read.assert_not_called()
            save.assert_not_called()

    def test_module_descriptor_matches_publisher(self):
        descriptor = yaml.safe_load(
            (ROOT / "docs" / "moss" / "distribution-monitoring.yml").read_text(encoding="utf-8"))
        self.assertEqual(descriptor["id"], publication.MODULE)
        self.assertEqual(descriptor["language"], "text/turtle")


if __name__ == "__main__":
    unittest.main()
