import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from rdflib import Graph, Literal, URIRef
import requests

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import moss_entry
import update_kg_sizes as sizes

KG = sizes.CATALOG + "/a"


class RegisteredSizes(unittest.TestCase):
    def test_registered_yago_and_other_schemes(self):
        for labels, expected in [
            (["4.5.0.2", "4.6"], "4.6"), (["v9", "v10"], "v10"),
            (["2026-11-01", "2026.10.10"], "2026-11-01"),
            (["2025-12", "2026-01"], "2026-01"),
            (["2026.12.24", "2026.12.24.1.2.3", "2026.12.24.1.10.0"], "2026.12.24.1.10.0"),
            (["2026.12.24.1.10.0", "2026.12.25"], "2026.12.25"), (["rolling"], "rolling"),
            (["current"], "current"),
        ]:
            self.assertEqual(sizes.latest("artifact", {v: v for v in labels}), expected)
        for labels in [["1.0", "1"], ["current", "2"], ["2026-11", "v3"]]:
            with self.assertRaises(ValueError):
                sizes.latest("artifact", {v: v for v in labels})

    def test_full_queries_and_coverage(self):
        graph = Graph()
        graph.parse(format="turtle", data=sizes.PREFIXES + f"""
        PREFIX : <{KG}/>
        <{KG}> a db:Group ; db:account <{sizes.CATALOG}> .
        <{sizes.CATALOG}/empty> a db:Group ; db:account <{sizes.CATALOG}> .
        <{sizes.CATALOG}/unknown> a db:Group ; db:account <{sizes.CATALOG}> .
        <{sizes.CATALOG}/unknown/core/1> a db:Version ; db:account <{sizes.CATALOG}> ; db:group <{sizes.CATALOG}/unknown> ;
            db:artifact <{sizes.CATALOG}/unknown/core> ; dct:hasVersion "1" ;
            dcat:distribution :missing .
        <{KG}/a/v9> a db:Version ; db:account <{sizes.CATALOG}> ; db:group <{KG}> ; db:artifact :a ;
            dct:hasVersion "v9" ; dcat:distribution :historical .
        <{KG}/a/v10> a db:Version ; db:account <{sizes.CATALOG}> ; db:group <{KG}> ; db:artifact :a ;
            dct:hasVersion "v10" ; dcat:distribution :ttl, :nt, :noSize .
        <{KG}/b/current> a db:Version ; db:account <{sizes.CATALOG}> ; db:group <{KG}> ; db:artifact :b ;
            dct:hasVersion "current" ; dcat:distribution :ttl, :review .
        :historical dcat:byteSize 10000 .
        :ttl dcat:byteSize 100 .
        :nt dcat:byteSize 100.00 .
        :review dcat:byteSize 1 .
        """)

        def get(endpoint, params, timeout):
            result = graph.query(params["query"])
            return Mock(status_code=200, headers={},
                        json=lambda: json.loads(result.serialize(format="json")))

        with patch.object(requests, "get", side_effect=get), patch.object(sizes, "publish_size") as save:
            with redirect_stdout(io.StringIO()) as output:
                sizes.run(dry_run=True)
            save.assert_not_called()
        report = output.getvalue()
        for expected in ("Catalog: 201 bytes", "Known sizes: 3/5", "Missing: 2",
                         "/empty: 0 bytes", "/unknown: unknown", "one-byte distribution"):
            self.assertIn(expected, report)

    def test_empty_measured_zero_and_unknown_catalog(self):
        for files, total in [({}, 0), ({"a": 0}, 0), ({"a": None}, None)]:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(sizes.summarize({KG: files}), ({KG: total}, total))

    def test_incomplete_query_never_writes(self):
        for headers, code in [({"X-SQL-State": "S1TAT"}, 200), ({}, 206),
                              ({"X-SPARQL-MaxRows": "10000"}, 200)]:
            with patch.object(requests, "get", return_value=Mock(status_code=code, headers=headers)), \
                    patch.object(sizes, "publish_size") as save, self.assertRaises(ValueError):
                sizes.run(False)
            save.assert_not_called()
        with patch.object(sizes, "select", side_effect=[
                (["n"], [{"n": {"value": "2"}}]), (["kg"], [{"kg": {"value": KG}}])]):
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                sizes.complete_rows("SELECT ?kg WHERE {}", "kg")
        with patch.object(requests, "get", side_effect=requests.Timeout), \
                patch.object(sizes, "publish_size") as save, self.assertRaises(requests.Timeout):
            sizes.run(False)
        save.assert_not_called()

    def test_moss_failure_prevents_total(self):
        with patch.object(sizes, "compute", return_value={KG: {}}), \
                patch.object(sizes, "publish_size", side_effect=requests.HTTPError) as save, \
                redirect_stdout(io.StringIO()), self.assertRaises(requests.HTTPError):
            sizes.run(False)
        save.assert_called_once_with(KG, "kg-metadata", 0, endpoint=moss_entry.ENDPOINT)

    def test_publication_order_and_total(self):
        with patch.object(sizes, "compute", return_value={KG: {"a": 5}, KG+"b": {"b": None}}), \
                patch.object(sizes, "publish_size") as save, redirect_stdout(io.StringIO()):
            sizes.run(False)
        self.assertEqual([c[0] for c in save.call_args_list], [
            (KG, "kg-metadata", 5), (KG+"b", "kg-metadata", None),
            (sizes.CATALOG, "kg-catalog-metadata", 5)])

    def test_catalog_initialization_and_update(self):
        module = "kg-catalog-metadata"
        resource = URIRef(sizes.CATALOG)
        missing = Mock(status_code=404, history=[])
        with patch.object(requests, "get", return_value=missing), patch.object(sizes, "save_entry") as save:
            sizes.publish_size(sizes.CATALOG, module, 42)
            graph = save.call_args[0][2]
        self.assertEqual(list(graph), [(resource, sizes.BYTE_SIZE, Literal("42"))])
        unrelated = (resource, URIRef("urn:other"), Literal("keep"))
        graph.add(unrelated)
        graph.add((resource, sizes.BYTE_SIZE, Literal("777")))
        with patch.object(sizes, "read_entry", return_value=graph), patch.object(sizes, "save_entry") as save:
            sizes.publish_size(sizes.CATALOG, module, 43)
            sizes.publish_size(sizes.CATALOG, module, 43)
            self.assertEqual(save.call_count, 1)
            self.assertEqual(set(graph.objects(resource, sizes.BYTE_SIZE)), {Literal("43")})
            sizes.publish_size(sizes.CATALOG, module, None)
            self.assertEqual(list(graph), [unrelated])

    def test_ordinary_publisher_preserves_size(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metadata.yaml"
            path.write_text("databus-account: knowledge-graph-catalog\nid: a\nmoss-publish: true\n"
                            "homepage: https://example.org\nlast-version-size: 123\n")
            existing = Graph()
            existing.add((URIRef(KG), sizes.BYTE_SIZE, Literal("789")))
            with patch.dict(os.environ, MOSS_KG_CATALOG="test"), \
                    patch.object(sys, "argv", ["publisher", str(path)]), \
                    patch.object(moss_entry, "read_entry", return_value=existing), \
                    patch.object(moss_entry, "save_entry") as save, redirect_stdout(io.StringIO()):
                runpy.run_path(str(SCRIPTS / "publish_to_moss_http.py"), run_name="__main__")
            self.assertEqual(set(save.call_args[0][2].objects(URIRef(KG), sizes.BYTE_SIZE)),
                             {Literal("789")})
            self.assertIn("moss-publish: false", path.read_text())

    def test_bad_distribution_rows_abort_before_publication(self):
        version = KG + "/core/1"
        row = {"version": {"type": "uri", "value": version},
               "distribution": {"type": "uri", "value": "urn:file"},
               "bytes": {"type": "literal", "value": "20"}}
        inconsistent = dict(row, bytes={"type": "literal", "value": "30"})
        invalid = dict(row, bytes={"type": "literal", "value": "-4"})
        for rows in ([], [row, inconsistent], [invalid]):
            with patch.object(sizes, "inventory", return_value=({KG: {}}, {version: KG})), \
                    patch.object(sizes, "complete_rows", return_value=rows), \
                    patch.object(sizes, "publish_size") as save, redirect_stdout(io.StringIO()):
                with self.assertRaises(ValueError):
                    sizes.run(False)
                save.assert_not_called()

    def test_moss_errors_and_partial_reads_are_not_missing_entries(self):
        for response in [Mock(status_code=403, history=[]), Mock(status_code=500, history=[])]:
            response.raise_for_status.side_effect = requests.HTTPError
            with patch.object(requests, "get", return_value=response), self.assertRaises(requests.HTTPError):
                moss_entry.read_entry(sizes.CATALOG, "kg-catalog-metadata", allow_missing=True)
        with patch.object(requests, "get", return_value=Mock(status_code=206, history=[])), self.assertRaises(ValueError):
            moss_entry.read_entry(KG, "kg-metadata")
        failed = Mock()
        failed.raise_for_status.side_effect = requests.HTTPError
        with patch.dict(os.environ, MOSS_KG_CATALOG="test"), \
                patch.object(requests, "post", return_value=failed), self.assertRaises(requests.HTTPError):
            moss_entry.save_entry(KG, "kg-metadata", Graph())
