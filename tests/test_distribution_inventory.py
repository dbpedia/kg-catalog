import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, XSD

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import distribution_inventory as inventory
from update_kg_sizes import PREFIXES

GROUP = inventory.CATALOG + "/dskg"
ARTIFACT = GROUP + "/dskg"
VERSION = ARTIFACT + "/1.0"
SOURCE = "https://zenodo.org/records/4478921/files/DSKG.rdf?download=1"
DIGEST = "f3979683c137e77585f9f9b3a21cedd5ad4fd840facbd21efcab2b3944b396ac"
MON = Namespace("https://kg-catalog.dbpedia.org/ns/monitoring#")


def published(version, name="dskg.rdf", source=SOURCE, checksum=DIGEST):
    row = {field: {"type": "uri", "value": value} for field, value in {
        "group": GROUP, "artifact": ARTIFACT, "version": version,
        "distribution": f"{version}#{name}", "file": f"{version}/{name}", "url": source,
    }.items()}
    row["label"] = {"type": "literal", "value": version.rsplit("/", 1)[1]}
    if checksum is not None:
        row["sha256"] = {"type": "literal", "value": checksum}
    return row


def catalog(*releases):
    return {
        "databus-account": "knowledge-graph-catalog",
        "id": "dskg",
        "artifacts": [{"artifact": "dskg", "versions": list(releases)}],
    }


def release(version=1.0, *files):
    return {"version": version, "distributions": [
        {"file": source, "sha256": checksum} for source, checksum in (files or ((SOURCE, DIGEST),))
    ]}


def dskg_query():
    query = (ROOT / "docs" / "queries" / "latest-distribution-observations.rq").read_text(encoding="utf-8")
    return query.replace(
        inventory.CATALOG + "/monitoring-fixture-issue-115/synthetic/2026-11-23", VERSION,
    ).replace(
        "https://example.invalid/kg-catalog-issue-115/synthetic-test-only.ttl", SOURCE,
    ).replace("synthetic-test-only.ttl", "dskg.rdf").replace(
        "cf7c5c6313398e823bfdb913fc58dde109b2b1f6f716ad35d1a5c54fd68058f1", DIGEST,
    )


class DistributionInventory(unittest.TestCase):
    def test_published_query_and_multiple_files_join_by_url(self):
        second = "https://example.org/dskg.nt"
        graph = Graph().parse(format="turtle", data=PREFIXES + f"""
            <{VERSION}> a db:Version ; db:group <{GROUP}> ; db:artifact <{ARTIFACT}> ;
                dct:hasVersion "1.0" ; dcat:distribution <{VERSION}#dskg.rdf>, <{VERSION}#dskg.nt> .
            <{VERSION}#dskg.rdf> db:file <{VERSION}/dskg.rdf> ;
                dcat:downloadURL <{SOURCE}> ; db:sha256sum "{DIGEST}" .
            <{VERSION}#dskg.nt> db:file <{VERSION}/dskg.nt> ; dcat:downloadURL <{second}> .
        """)

        def select(query, variables):
            result = json.loads(graph.query(PREFIXES + query).serialize(format="json"))
            self.assertEqual(set(result["head"]["vars"]), set(variables.split()))
            return result["results"]["bindings"]

        with patch.object(inventory, "complete_rows", side_effect=select):
            rows = inventory.read_releases([VERSION])[VERSION]
        items = inventory.reconcile_version(
            catalog(release(1.0, (second, None), (SOURCE, DIGEST.upper()))), VERSION, rows)
        by_url = {item.url: item for item in items}
        self.assertEqual(by_url[SOURCE].distribution, f"{VERSION}#dskg.rdf")
        self.assertEqual(by_url[SOURCE].file, f"{VERSION}/dskg.rdf")
        self.assertEqual(by_url[SOURCE].expected_sha256, DIGEST)
        self.assertIsNone(by_url[SOURCE].checksum_issue)
        self.assertEqual(by_url[second].checksum_issue, "missing-expected-checksum")

    def test_same_url_across_versions_keeps_distinct_identity(self):
        older = ARTIFACT + "/0.9"
        old_digest = "1" * 64
        data = catalog(release(0.9, (SOURCE, old_digest)), release())
        first, = inventory.reconcile_version(data, older, [published(older, checksum=old_digest)])
        second, = inventory.reconcile_version(data, VERSION, [published(VERSION)])
        self.assertEqual(first.url, second.url)
        self.assertNotEqual(first.file, second.file)
        self.assertEqual(first.expected_sha256, old_digest)
        with self.assertRaisesRegex(ValueError, "membership"):
            inventory.reconcile_version(data, VERSION, [published(older)])

    def test_rejects_duplicate_or_incomplete_mappings(self):
        wrong_file = published(VERSION)
        wrong_file["file"]["value"] = ARTIFACT + "/0.9/dskg.rdf"
        for rows, reason in [
            ([published(VERSION), published(VERSION, "dskg.nt")], "Ambiguous"),
            ([wrong_file], "outside"),
            ([{"version": published(VERSION)["version"]}], "Incomplete"),
            ([published(VERSION, source="https://example.org/other")], "no YAML match"),
            ([], "do not cover"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                inventory.reconcile_version(catalog(release()), VERSION, rows)
        with self.assertRaisesRegex(ValueError, "ambiguous YAML"):
            data = catalog(release(1.0, (SOURCE, DIGEST), (SOURCE, DIGEST)))
            inventory.reconcile_version(data, VERSION, [published(VERSION)])

    def test_digest_disagreement_is_not_a_file_mismatch(self):
        for checksum, reason in [
            ("1" * 64, "checksum-metadata-disagreement"),
            (None, "missing-published-checksum"),
            ("bad", "invalid-published-checksum"),
        ]:
            with self.subTest(checksum=checksum):
                item, = inventory.reconcile_version(
                    catalog(release()), VERSION, [published(VERSION, checksum=checksum)])
                self.assertEqual(item.expected_sha256, DIGEST)
                self.assertEqual(item.checksum_issue, reason)

    def test_publisher_size_fallback_does_not_make_file_eligible_for_integrity(self):
        release_metadata = release()
        for size, expected in [(1, None), (0, 0), (24, 24)]:
            with self.subTest(size=size):
                release_metadata["distributions"][0]["size"] = size
                item, = inventory.reconcile_version(
                    catalog(release_metadata), VERSION, [published(VERSION)])
                self.assertEqual(item.registered_bytes, expected)


class ObservationQuery(unittest.TestCase):
    def test_latest_results_keep_their_own_dates_and_registration(self):
        graph = Graph()

        def observation(id_, kind, outcome, day, *, source=SOURCE, checksum=DIGEST, type_=MON.Check):
            subject = URIRef(f"urn:check:{id_}")
            properties = {
                RDF.type: type_, MON.version: URIRef(VERSION),
                MON.distribution: URIRef(f"{VERSION}#dskg.rdf"),
                MON.file: URIRef(f"{VERSION}/dskg.rdf"), MON.sourceUrl: URIRef(source),
                MON.checkType: kind, MON.outcome: outcome,
                (MON.checkedAt if type_ == MON.Check else MON.decidedAt):
                    Literal(f"2026-11-{day:02d}T12:00:00Z", datatype=XSD.dateTime),
            }
            if checksum is not None:
                properties[MON.publishedSha256] = Literal(checksum)
            for predicate, value in properties.items():
                graph.add((subject, predicate, value))
            return subject

        matched = observation("match", MON.integrity, MON.match, 23)
        access = observation("access", MON.access, MON.readable, 27)
        timeout = observation("timeout", MON.integrity, MON.timeout, 28)
        observation("changed-checksum", MON.integrity, MON.mismatch, 29, checksum="2" * 64)
        observation("changed-url", MON.access, MON.notFound, 29, source="https://example.org/new.rdf")
        undigested = observation("missing-digest", MON.access, MON.readable, 29, checksum=None)
        observation("skipped", MON.integrity, MON.timeout, 30, type_=MON.Skip)

        query = dskg_query()
        self.assertEqual({row.view: row.observation for row in graph.query(query)}, {
            MON.latestAccess: access, MON.latestIntegrity: timeout, MON.lastComparison: matched,
        })
        missing_digest = query.replace(
            f'?observation mon:publishedSha256 "{DIGEST}" .',
            "FILTER NOT EXISTS { ?observation mon:publishedSha256 ?published }",
        )
        self.assertEqual({row.view: row.observation for row in graph.query(missing_digest)},
                         {MON.latestAccess: undigested})


if __name__ == "__main__":
    unittest.main()
