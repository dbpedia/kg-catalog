import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import requests
from rdflib import Dataset, Graph, Literal, URIRef

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import moss_entry as moss
import test_production_moss as stage


ENDPOINT = moss.PRODUCTION_ENDPOINT
RESOURCE, MODULE = stage.TARGETS[0]
PATH = "/entries/" + RESOURCE.split("://", 1)[1] + "/" + MODULE
RAW = stage.raw_path(RESOURCE, MODULE)


def response(status=200, media="application/hal+json", body=b""):
    result = requests.Response()
    result.status_code = status
    result.headers["Content-Type"] = media
    result._content = json.dumps(body).encode() if isinstance(body, dict) else body
    return result


def hal(items, href=PATH):
    return response(body={"_embedded": {"items": items}, "_links": {"self": {"href": href}}})


class MissingProductionEntry(unittest.TestCase):
    def test_exact_empty_hal_and_raw_404_allow_first_write(self):
        with patch.object(requests, "get", side_effect=[hal([]), response(404)]) as get:
            result = moss.read_entry(RESOURCE, MODULE, allow_missing=True, endpoint=ENDPOINT)
        self.assertEqual(len(result), 0)
        self.assertEqual([call.args[0] for call in get.call_args_list],
                         [ENDPOINT + PATH, ENDPOINT + RAW])
        self.assertTrue(all(call.kwargs["allow_redirects"] is False for call in get.call_args_list))

    def test_unexpected_responses_never_allow_first_write(self):
        for result in (hal([{}]), hal([], "/somewhere-else"), hal({}),
                       response(body=b"[]"), response(body=b"broken JSON"),
                       response(302), response(401), response(404), response(500)):
            with self.subTest(status=result.status_code, body=result.content):
                with patch.object(requests, "get", return_value=result) as get:
                    with self.assertRaises((ValueError, requests.HTTPError)):
                        moss.read_entry(RESOURCE, MODULE, allow_missing=True, endpoint=ENDPOINT)
                get.assert_called_once()

    def test_raw_content_must_be_confirmed_missing(self):
        for status in (200, 302, 401, 403, 500):
            with self.subTest(status=status):
                with patch.object(requests, "get", side_effect=[hal([]), response(status)]):
                    with self.assertRaisesRegex(ValueError, "absence was not confirmed"):
                        moss.read_entry(RESOURCE, MODULE, allow_missing=True, endpoint=ENDPOINT)

    def test_empty_hal_is_rejected_if_absence_is_not_allowed(self):
        with patch.object(requests, "get", return_value=hal([])) as get:
            with self.assertRaises(ValueError):
                moss.read_entry(RESOURCE, MODULE, endpoint=ENDPOINT)
        get.assert_called_once()

    def test_development_404_and_production_existing_turtle(self):
        with patch.object(requests, "get", return_value=response(404)) as get:
            self.assertEqual(len(moss.read_entry(RESOURCE, MODULE, allow_missing=True)), 0)
            get.assert_called_once()
        data = stage.load_fixtures()["kg"].serialize(format="turtle", encoding="utf-8")
        with patch.object(requests, "get", return_value=response(200, "text/turtle", data)) as get:
            self.assertEqual(len(moss.read_entry(RESOURCE, MODULE, endpoint=ENDPOINT)), 3)
            get.assert_called_once()


class StageBCanary(unittest.TestCase):
    def setUp(self):
        self.graphs = stage.load_fixtures()
        self.dataset = Dataset(default_union=True)
        kg = URIRef(stage.CATALOG + "/real-fixture")
        self.dataset.graph(URIRef("urn:real-catalog")).parse(data=f"""
          <{kg}> a <https://dataid.dbpedia.org/databus#Group> .
          <{stage.CATALOG}> <{moss.BYTE_SIZE}> "23" .
        """, format="turtle")
        self.saved = []
        self.deleted = []

    def fake_get(self, url, *, headers, timeout, allow_redirects, params=None):
        self.assertTrue(url.startswith(ENDPOINT + "/"))
        self.assertFalse(allow_redirects)
        self.assertNotIn("X-API-KEY", headers)
        path = url.removeprefix(ENDPOINT)
        if path.startswith("/modules/"):
            return response(body={"id": path.split("/")[-1], "language": "text/turtle"})
        if path == "/sparql":
            return response(200, stage.RESULTS_JSON,
                            self.dataset.query(params["query"]).serialize(format="json"))
        if path.startswith("/entries/"):
            raw = path.replace("/entries/", "/g/content/", 1) + ".ttl"
            payload = self.dataset.graph(URIRef(ENDPOINT + raw))
            if not payload:
                return hal([], path)
        else:
            payload = self.dataset.graph(URIRef(ENDPOINT + path))
            if not payload:
                return response(404)
        return response(200, "text/turtle", payload.serialize(format="turtle", encoding="utf-8"))

    def fake_post(self, url, *, params, data, headers, timeout, allow_redirects):
        self.assertEqual(url, ENDPOINT + "/api/v1/save-entry")
        self.assertEqual(headers["X-API-KEY"], "mock-canary-key")
        self.assertFalse(allow_redirects)
        resource, module = params["resource"], params["module"]
        self.assertIn((resource, module), stage.TARGETS)
        target = self.dataset.graph(URIRef(ENDPOINT + stage.raw_path(resource, module)))
        target.remove((None, None, None))
        target.parse(data=data, format="turtle")
        self.saved.append((resource, module))
        return response(200, "application/json",
                        {"message": "Success", "path": resource.split("://", 1)[1] + f"/{module}.ttl"})

    def fake_delete(self, url, *, headers, timeout, allow_redirects):
        self.assertEqual(url, ENDPOINT + PATH)
        self.assertEqual(headers, {"X-API-KEY": "mock-canary-key"})
        self.assertFalse(allow_redirects)
        self.assertEqual(self.saved, [(RESOURCE, MODULE)])
        self.assertEqual(set(self.dataset.graph(URIRef(ENDPOINT + RAW))), set(self.graphs["kg"]))
        self.dataset.remove_graph(URIRef(ENDPOINT + RAW))
        self.deleted.append(url)
        return response(204)

    def test_single_entry_lifecycle_then_verify_removal(self):
        with (
            patch.dict(os.environ, MOSS_KG_CATALOG_PROD="mock-canary-key"),
            patch.object(requests, "get", side_effect=self.fake_get) as get,
            patch.object(requests, "post", side_effect=self.fake_post),
            patch.object(requests, "delete", side_effect=self.fake_delete),
            redirect_stdout(io.StringIO()),
        ):
            stage.run_lifecycle(self.graphs["kg"])
            self.assertEqual(stage.catalog_snapshot(), ({stage.CATALOG + "/real-fixture"}, {"23"}))
        paths = [call.args[0] for call in get.call_args_list]
        self.assertEqual(paths.count(ENDPOINT + PATH), 4)
        self.assertEqual(paths.count(ENDPOINT + RAW), 4)
        self.assertEqual(self.saved, [(RESOURCE, MODULE)])
        self.assertEqual(self.deleted, [ENDPOINT + PATH])

    def test_existing_entry_is_never_replaced_or_deleted(self):
        existing = self.dataset.graph(URIRef(ENDPOINT + RAW))
        existing += self.graphs["kg"]
        with (
            patch.object(requests, "get", side_effect=self.fake_get),
            patch.object(requests, "post") as post,
            patch.object(requests, "delete") as delete,
        ):
            with self.assertRaisesRegex(ValueError, "already exists"):
                stage.run_lifecycle(self.graphs["kg"])
        post.assert_not_called()
        delete.assert_not_called()

    def test_changed_raw_content_prevents_delete(self):
        raw_reads_after_save = 0

        def changed_get(url, **kwargs):
            nonlocal raw_reads_after_save
            result = self.fake_get(url, **kwargs)
            if self.saved and url == ENDPOINT + RAW:
                raw_reads_after_save += 1
                if raw_reads_after_save == 2:
                    drift = f"<{RESOURCE}> <urn:unexpected> \"changed after indexing\" .".encode()
                    result = response(200, "text/turtle", result.content + b"\n" + drift)
            return result

        with (
            patch.dict(os.environ, MOSS_KG_CATALOG_PROD="mock-canary-key"),
            patch.object(requests, "get", side_effect=changed_get),
            patch.object(requests, "post", side_effect=self.fake_post),
            patch.object(requests, "delete") as delete,
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(ValueError, "Unexpected direct or raw graph"):
                stage.run_lifecycle(self.graphs["kg"])
        self.assertEqual(raw_reads_after_save, 2)
        delete.assert_not_called()

    def test_unacknowledged_post_is_never_followed_by_delete(self):
        with (
            patch.dict(os.environ, MOSS_KG_CATALOG_PROD="mock-canary-key"),
            patch.object(requests, "get", side_effect=self.fake_get),
            patch.object(requests, "post", side_effect=requests.Timeout("mock-canary-key")),
            patch.object(requests, "delete") as delete,
            redirect_stdout(io.StringIO()),
        ):
            with self.assertRaisesRegex(RuntimeError, "^MOSS save request failed$"):
                stage.run_lifecycle(self.graphs["kg"])
        delete.assert_not_called()

    def test_unconfirmed_delete_fails_without_retry_or_leaking_secret(self):
        for result in (response(302), requests.Timeout("mock-canary-key")):
            with (
                self.subTest(result=result),
                patch.dict(os.environ, MOSS_KG_CATALOG_PROD="mock-canary-key"),
                patch.object(stage, "check_module"),
                patch.object(stage, "check_absent"),
                patch.object(stage, "save_and_verify"),
                patch.object(stage, "verify_readback"),
                patch.object(requests, "delete") as delete,
                redirect_stdout(io.StringIO()),
            ):
                if isinstance(result, Exception):
                    delete.side_effect = result
                else:
                    delete.return_value = result
                with self.assertRaises((ValueError, RuntimeError)) as caught:
                    stage.run_lifecycle(self.graphs["kg"])
                self.assertNotIn("mock-canary-key", str(caught.exception))
                delete.assert_called_once()

    def test_removal_requires_false_in_both_sparql_scopes(self):
        queries = stage.absence_queries(RESOURCE, MODULE)
        with (
            patch.object(stage, "sparql", side_effect=[{"boolean": False}, {"boolean": True}]),
            patch.object(stage.time, "monotonic", side_effect=[0, 0, 0, 300, 300]),
            patch.object(stage.time, "sleep"),
        ):
            with self.assertRaisesRegex(ValueError, "not confirmed absent"):
                stage.wait_for_index(queries, present=False, started=0)

    def test_full_canary_validates_and_replays_without_extra_saves(self):
        with (
            patch.dict(os.environ, MOSS_KG_CATALOG_PROD="mock-canary-key"),
            patch.object(requests, "get", side_effect=self.fake_get),
            patch.object(requests, "post", side_effect=self.fake_post),
            redirect_stdout(io.StringIO()),
        ):
            stage.run_canary(self.graphs)
            self.assertEqual(stage.catalog_snapshot(), ({stage.CATALOG + "/real-fixture"}, {"23"}))
        self.assertEqual(self.saved, [stage.TARGETS[0]] * 4 + [stage.TARGETS[1]] + [stage.TARGETS[2]] * 2)
        query = stage.browser_queries(self.graphs)
        inventory = list(self.dataset.query(query["monitoringInventory"]))
        self.assertEqual(len(inventory), 2)
        self.assertEqual(inventory[-1].complete, Literal(1))
        rows = list(self.dataset.query(query["monitoring"]))
        self.assertCountEqual([(str(row.view), row.outcome) for row in rows[:-1]],
                              [("access", stage.MON.readable), ("integrity", stage.MON.timeout)])
        self.assertEqual(rows[-1].complete, Literal(1))
        self.assertEqual(str(list(self.dataset.query(query["kg"]))[0].size), "4096")
        self.assertEqual(str(list(self.dataset.query(query["total"]))[0].bytes), "8192")

    def test_collision_prevents_all_saves(self):
        existing = self.dataset.graph(URIRef(ENDPOINT + stage.raw_path(stage.TOTAL, "kg-catalog-metadata")))
        existing += self.graphs["total"]
        with (
            patch.object(requests, "get", side_effect=self.fake_get),
            patch.object(requests, "post") as post,
        ):
            with self.assertRaisesRegex(ValueError, "already exists"):
                stage.run_canary(self.graphs)
        post.assert_not_called()

    def test_old_revision_cannot_pass_updated_graph_checks(self):
        graph = self.dataset.graph(URIRef(ENDPOINT + RAW))
        graph += self.graphs["kg"]
        newer = stage.kg_revisions(self.graphs["kg"])[0]
        for query in stage.revision_queries(RESOURCE, MODULE, newer, (stage.OLD_KEYWORD,)):
            self.assertFalse(self.dataset.query(query).askAnswer)
        graph += newer
        for query in stage.revision_queries(RESOURCE, MODULE, newer, (stage.OLD_KEYWORD,)):
            self.assertFalse(self.dataset.query(query).askAnswer)


class WorkflowBoundaries(unittest.TestCase):
    def test_production_secret_is_bound_to_exact_origin(self):
        for endpoint in (moss.ENDPOINT, ENDPOINT + "/other", "https://staging.example.org"):
            with self.subTest(endpoint=endpoint), patch.dict(
                os.environ, {"MOSS_KG_CATALOG_PROD": "production-fixture"}, clear=True
            ), patch.object(requests, "post") as post:
                with self.assertRaises(KeyError):
                    moss.save_entry(RESOURCE, MODULE, Graph(), endpoint=endpoint)
                post.assert_not_called()

    def test_existing_entry_with_empty_application_graph_aborts(self):
        turtle = f"<{ENDPOINT + PATH}> a <{moss.MOSS.MetadataEntry}> .".encode()
        with patch.object(requests, "get", return_value=response(200, "text/turtle", turtle)) as get:
            with self.assertRaisesRegex(ValueError, "already exists"):
                moss.read_entry(RESOURCE, MODULE, require_absent=True, endpoint=ENDPOINT)
            get.assert_called_once()

    def test_unexpected_report_target_refused_before_network(self):
        with patch.object(requests.sessions.Session, "request") as network:
            with self.assertRaisesRegex(ValueError, "Unexpected monitoring publication target"):
                stage.publish_report(stage.FIXTURES / "access.ttl", endpoint=ENDPOINT,
                                     dry_run=False, expected_entries={RESOURCE: Graph()})
            network.assert_not_called()

    def test_dry_dispatch_cannot_reach_a_live_step(self):
        import yaml
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/moss-stage-b.yml"
        config = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(set(config["on"]), {"workflow_dispatch"})
        self.assertEqual(config["on"]["workflow_dispatch"]["inputs"]["publish"]["default"], "false")
        steps = config["jobs"]["canary"]["steps"]
        live = [s for s in steps if "--publish" in s.get("run", "")
                or "verify_moss_canary_browser.py" in s.get("run", "")]
        self.assertEqual(len(live), 2)
        self.assertEqual([s["if"] for s in live],
                         ["inputs.publish", "inputs.publish && !inputs.lifecycle_only"])
        self.assertIn("inputs.lifecycle_only && '--lifecycle' || '--publish'", live[0]["run"])
        self.assertEqual(config["permissions"], {"contents": "read"})
        self.assertEqual(workflow.read_text().count("secrets."), 1)
        self.assertEqual(live[0]["env"], {"MOSS_KG_CATALOG_PROD": "${{ secrets.MOSS_KG_CATALOG_PROD }}"})
        with patch.object(sys, "argv", ["canary"]), patch.object(requests.sessions.Session, "request") as net:
            with redirect_stdout(io.StringIO()):
                stage.main()
            net.assert_not_called()
