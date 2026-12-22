from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import requests
from rdflib import Dataset, Graph, URIRef
from rdflib.namespace import RDF
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import cleanup_moss_stage_b as cleanup
import test_production_moss as stage
from test_moss_stage_b import hal, response

ENDPOINT = stage.PRODUCTION_ENDPOINT


class CleanupTest(unittest.TestCase):
    def setUp(self):
        self.dataset = Dataset(default_union=True)
        self.headers = {}
        self.deleted = []
        self.raw_404 = []
        self.verified_before_first_delete = []
        for (resource, module), graph in cleanup.expected_entries().items():
            entry = ENDPOINT + cleanup.entry_path(resource, module)
            content = ENDPOINT + stage.raw_path(resource, module)
            self.headers[entry] = (URIRef(resource), URIRef(f"{ENDPOINT}/modules/{module}"), URIRef(content))
            stored = self.dataset.graph(URIRef(content))
            stored += graph
        self.unrelated = self.dataset.graph(URIRef("urn:real-catalog"))
        self.unrelated.parse(data="<urn:real> <urn:statement> 1 .", format="turtle")
        original = set(self.unrelated)
        self.addCleanup(lambda: self.assertEqual(set(self.unrelated), original))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(requests, "get", side_effect=self.fake_get))
        self.enterContext(patch.dict(os.environ, {"MOSS_KG_CATALOG_PROD": "cleanup-fixture-key"}, clear=True))

    def fake_get(self, url, *, headers, allow_redirects, timeout, params=None):
        self.assertTrue(url.startswith(ENDPOINT + "/"))
        self.assertNotIn("X-API-KEY", headers)
        self.assertFalse(allow_redirects)
        path = url.removeprefix(ENDPOINT)
        if path.startswith("/modules/"):
            return response(body={"id": path.split("/")[-1], "language": "text/turtle"})
        if path == "/sparql":
            return response(200, stage.RESULTS_JSON,
                            self.dataset.query(params["query"]).serialize(format="json"))
        if path.startswith("/entries/"):
            if url not in self.headers:
                return hal([], path)
            resource, module, content = self.headers[url]
            entry = URIRef(url)
            graph = Graph() + self.dataset.graph(content)
            graph.add((entry, RDF.type, stage.MOSS.MetadataEntry))
            for predicate, value in ((stage.MOSS.extends, resource), (stage.MOSS.instanceOf, module),
                                     (stage.MOSS.content, content)):
                graph.add((entry, predicate, value))
        else:
            graph = self.dataset.graph(URIRef(url))
            if not graph:
                self.raw_404.append(url)
                return response(404, "text/turtle")
            if not self.deleted:
                self.verified_before_first_delete.append(url)
        return response(200, "text/turtle", graph.serialize(format="turtle", encoding="utf-8"))

    def fake_delete(self, url, *, headers, allow_redirects, timeout):
        self.assertIn(url, {ENDPOINT + cleanup.entry_path(*target) for target in stage.TARGETS})
        self.assertEqual(headers, {"X-API-KEY": "cleanup-fixture-key"})
        self.assertFalse(allow_redirects)
        _, _, content = self.headers.pop(url)
        self.dataset.remove_graph(content)
        self.deleted.append(url)
        return response(204)

    def test_exact_three_entries_removed_after_all_three_preflight_checks(self):
        with patch.object(requests, "delete", side_effect=self.fake_delete):
            cleanup.cleanup(delete=True)
        self.assertEqual(self.deleted, [ENDPOINT + cleanup.entry_path(*target) for target in stage.TARGETS])
        expected = [ENDPOINT + stage.raw_path(*target) for target in stage.TARGETS]
        self.assertEqual(self.verified_before_first_delete[:3], expected)
        self.assertEqual(self.raw_404, expected)
        self.assertFalse(self.headers)
        for resource, module in stage.TARGETS:
            for query in stage.absence_queries(resource, module):
                self.assertFalse(self.dataset.query(query).askAnswer)

    def test_dry_run_uses_no_key_and_never_deletes(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(requests, "delete") as delete:
            cleanup.cleanup()
        self.assertEqual(len(self.verified_before_first_delete), 3)
        self.assertEqual(len(self.headers), 3)
        delete.assert_not_called()

    def test_wrong_resource_module_or_content_in_header_aborts(self):
        target = ENDPOINT + cleanup.entry_path(stage.MONITOR, stage.MODULE)
        identity = self.headers[target]
        for field in range(len(identity)):
            with self.subTest(field=field), patch.object(requests, "delete") as delete:
                modified = list(identity)
                modified[field] = URIRef("https://example.invalid/wrong-identity")
                self.headers[target] = tuple(modified)
                with self.assertRaisesRegex(ValueError, "Unexpected MOSS entry identity"):
                    cleanup.cleanup(delete=True)
                delete.assert_not_called()

    def test_unexpected_content_in_last_entry_prevents_all_deletes(self):
        path = ENDPOINT + stage.raw_path(stage.MONITOR, stage.MODULE)
        self.dataset.graph(URIRef(path)).parse(data="<urn:unexpected> <urn:statement> 1 .", format="turtle")
        with patch.object(requests, "delete") as delete:
            with self.assertRaisesRegex(ValueError, "Unexpected Stage B RDF"):
                cleanup.cleanup(delete=True)
            delete.assert_not_called()

    def test_partial_run_missing_last_entry_prevents_all_deletes(self):
        self.headers.pop(ENDPOINT + cleanup.entry_path(stage.MONITOR, stage.MODULE))
        with patch.object(requests, "delete") as delete:
            with self.assertRaisesRegex(ValueError, "Expected Turtle"):
                cleanup.cleanup(delete=True)
            delete.assert_not_called()

    def test_changed_entry_after_preflight_prevents_delete(self):
        url = ENDPOINT + stage.raw_path(stage.KG, stage.KG_MODULE)
        raw_reads = 0

        def changed_get(path, **kwargs):
            nonlocal raw_reads
            result = self.fake_get(path, **kwargs)
            if path == url:
                raw_reads += 1
                if raw_reads == 2:
                    return response(200, "text/turtle", result.content + b"\n<urn:unexpected> <urn:p> 1 .")
            return result

        with patch.object(requests, "get", side_effect=changed_get), patch.object(requests, "delete") as delete:
            with self.assertRaisesRegex(ValueError, "Unexpected Stage B RDF"):
                cleanup.cleanup(delete=True)
            delete.assert_not_called()
        self.assertEqual(raw_reads, 2)

    def test_ambiguous_delete_stops_without_retrying_or_disclosing_key(self):
        for result in (response(302), requests.Timeout("cleanup-fixture-key")):
            with self.subTest(result=result), patch.object(requests, "delete") as delete:
                if isinstance(result, Exception):
                    delete.side_effect = result
                else:
                    delete.return_value = result
                with self.assertRaises((ValueError, RuntimeError)) as caught:
                    cleanup.cleanup(delete=True)
                self.assertNotIn("cleanup-fixture-key", str(caught.exception))
                delete.assert_called_once()

    def test_successful_delete_with_surviving_storage_stops_before_next_entry(self):
        with patch.object(requests, "delete", return_value=response(204)) as delete:
            with self.assertRaisesRegex(ValueError, "Expected a Turtle MOSS entry|already exists"):
                cleanup.cleanup(delete=True)
            delete.assert_called_once()

    def test_index_verification_failure_stops_before_next_entry(self):
        with (
            patch.object(requests, "delete", side_effect=self.fake_delete) as delete,
            patch.object(cleanup, "wait_for_index", side_effect=ValueError("Index still present")) as check,
        ):
            with self.assertRaisesRegex(ValueError, "Index still present"):
                cleanup.cleanup(delete=True)
            self.assertEqual(check.call_args.args[0], stage.absence_queries(stage.KG, stage.KG_MODULE))
            self.assertFalse(check.call_args.kwargs["present"])
            delete.assert_called_once()


class CleanupWorkflowTest(unittest.TestCase):
    def test_manual_dispatch_is_pinned_and_dry_run_has_no_secret(self):
        path = Path(__file__).resolve().parents[1] / ".github/workflows/moss-stage-b-cleanup.yml"
        workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(set(workflow["on"]), {"workflow_dispatch"})
        inputs = workflow["on"]["workflow_dispatch"]["inputs"]
        self.assertEqual(inputs["delete"]["default"], "false")
        self.assertEqual(inputs["reviewed_sha"]["required"], "true")
        self.assertEqual(workflow["concurrency"]["group"], "kg-catalog-moss-writers")
        job = workflow["jobs"]["cleanup"]
        self.assertIn("refs/heads/ops/issue-149-stage-b-cleanup", job["if"])
        self.assertEqual(job["steps"][0]["run"], 'test "$REVIEWED_SHA" = "$GITHUB_SHA"')
        dry, live = job["steps"][-2:]
        self.assertEqual(dry["if"], "!inputs.delete")
        self.assertNotIn("env", dry)
        self.assertEqual(live["if"], "inputs.delete")
        self.assertEqual(live["env"], {"MOSS_KG_CATALOG_PROD": "${{ secrets.MOSS_KG_CATALOG_PROD }}"})
        self.assertEqual(path.read_text().count("secrets."), 1)
