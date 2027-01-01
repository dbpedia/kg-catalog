"""Offline behavior of the normal catalog entry points for both MOSS targets."""
from contextlib import chdir, redirect_stdout
import csv
from dataclasses import replace
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import requests
from rdflib import Graph, Literal, URIRef
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_monthly_release as release
import dbpedia_catalog_read as diagnostics
import fetch_moss_catalog as exporter
import moss_entry
import moss_target as target
import publish_distribution_observations as observations
import publish_to_moss_http as publisher
import run_distribution_monitoring as monitor
import update_kg_sizes as sizes
import update_kg_update_frequency as frequency
from test_distribution_publication import REGISTRATION, RUN, check

DEV = target.DEVELOPMENT_ORIGIN
PROD = target.PRODUCTION_ORIGIN
ENV = "KG_CATALOG_MOSS_TARGET"
GROUP = sizes.CATALOG + "/example"
ENTRY = "/entries/" + GROUP.split("://")[1] + "/kg-metadata"
RAW = "/g/content/" + GROUP.split("://")[1] + "/kg-metadata.ttl"


def http(code, media="", payload=b""):
    result = requests.Response()
    result.status_code = code
    result.headers["Content-Type"] = media
    result._content = json.dumps(payload).encode() if isinstance(payload, dict) else payload
    return result


def hal(items, href=ENTRY):
    return http(200, "application/hal+json", {
        "_embedded": {"items": items},
        "_links": {"self": {"href": href}},
    })


class MossEntryTargets(unittest.TestCase):
    def test_unset_and_empty_default_to_development(self):
        for env in ({}, {ENV: ""}, {ENV: "development"}):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                self.assertEqual(target.moss_origin(), DEV)

    def test_bad_target_fails_before_network(self):
        with patch.dict(os.environ, {ENV: "https://example.invalid"}, clear=True):
            with patch.object(requests.sessions.Session, "request") as network:
                with self.assertRaisesRegex(ValueError, "must be development or production"):
                    moss_entry.read_entry(GROUP, "kg-metadata")
                with self.assertRaises(ValueError):
                    sizes.run(False)
                network.assert_not_called()

    def test_production_first_write_requires_matching_hal_and_raw_404(self):
        with (
            patch.dict(os.environ, {ENV: "production"}, clear=True),
            patch.object(requests, "get", side_effect=[hal([]), http(404)]) as get,
        ):
            self.assertFalse(moss_entry.read_entry(GROUP, "kg-metadata", allow_missing=True))
            self.assertEqual([c.args[0] for c in get.call_args_list], [PROD + ENTRY, PROD + RAW])
            self.assertTrue(all(c.kwargs["allow_redirects"] is False for c in get.call_args_list))

    def test_production_rejects_ambiguous_misses_and_unexpected_content(self):
        cases = [
            [hal([{}])], [hal([], "/entries/another")], [http(200, "application/hal+json", b"{bad")],
            [hal([]), http(200, "text/turtle")], [hal([]), http(403)], [hal([]), http(302)],
            [http(404)], [http(200, "text/html", b"<html>")], [http(302)], [http(500)],
        ]
        for results in cases:
            with self.subTest(status=[r.status_code for r in results]), patch.object(requests, "get", side_effect=results):
                with self.assertRaises((ValueError, requests.HTTPError)):
                    moss_entry.read_entry(GROUP, "kg-metadata", allow_missing=True, endpoint=PROD)

    def test_production_turtle_and_development_404_keep_existing_rules(self):
        turtle = f"<{GROUP}> <urn:note> \"existing\" .".encode()
        with patch.object(requests, "get", return_value=http(200, "text/turtle", turtle)):
            self.assertEqual(len(moss_entry.read_entry(GROUP, "kg-metadata", endpoint=PROD)), 1)
        with patch.object(requests, "get", return_value=http(404)) as get:
            self.assertFalse(moss_entry.read_entry(GROUP, "kg-metadata", allow_missing=True, endpoint=DEV))
            get.assert_called_once()
        with patch.object(requests, "get", return_value=hal([])) as get:
            with self.assertRaises(ValueError):
                moss_entry.read_entry(GROUP, "kg-metadata", endpoint=PROD)
            get.assert_called_once()

    def test_development_entry_refuses_cross_origin_redirects(self):
        for status in (200, 404):
            with self.subTest(status=status):
                reply = http(status, "text/turtle", f"<{GROUP}> <urn:statement> 1 .".encode())
                reply.history = [http(302)]
                reply.url = PROD + ENTRY
                with patch.object(requests, "get", return_value=reply):
                    with self.assertRaisesRegex(ValueError, "redirected to a different origin"):
                        moss_entry.read_entry(GROUP, "kg-metadata", allow_missing=True, endpoint=DEV)
                    reply.url = DEV + ENTRY + "?format=turtle"
                    graph = moss_entry.read_entry(GROUP, "kg-metadata", allow_missing=True, endpoint=DEV)
                self.assertEqual(len(graph), 1 if status == 200 else 0)

    def test_each_exact_origin_uses_only_its_credential(self):
        env = {"MOSS_KG_CATALOG": "dev-key", "MOSS_KG_CATALOG_PROD": "prod-key",
               "MOSS_STAGING_API_KEY": "staging-key"}
        ack = http(200, "application/json", {"message": "Success", "path": RAW.removeprefix("/g/content/")})
        with patch.dict(os.environ, env, clear=True):
            for origin, key in ((DEV, "dev-key"), (PROD, "prod-key"), ("https://staging.invalid", "staging-key")):
                with self.subTest(origin=origin), patch.object(requests, "post", return_value=ack) as post:
                    moss_entry.save_entry(GROUP, "kg-metadata", Graph(), endpoint=origin)
                    self.assertEqual(post.call_args.args[0], origin + "/api/v1/save-entry")
                    self.assertEqual(post.call_args.kwargs["headers"]["X-API-KEY"], key)
                    self.assertFalse(post.call_args.kwargs["allow_redirects"])

    def test_production_key_cannot_fall_back_to_other_hosts_or_paths(self):
        with patch.dict(os.environ, {ENV: "production", "MOSS_KG_CATALOG_PROD": "prod-key"}, clear=True):
            with patch.object(requests, "post") as post:
                for origin in (DEV, "https://staging.invalid", PROD + "/path", PROD + "/",
                               PROD.replace("https:", "http:"), PROD + "@other.invalid"):
                    with self.subTest(origin=origin), self.assertRaises(ValueError):
                        moss_entry.save_entry(GROUP, "kg-metadata", Graph(), endpoint=origin)
                post.assert_not_called()

    def test_production_save_rejects_redirect_and_unexpected_path(self):
        with patch.dict(os.environ, {"MOSS_KG_CATALOG_PROD": "prod-key"}, clear=True):
            for result in (http(302), http(200, "application/json", {"message": "Success", "path": "wrong.ttl"})):
                with self.subTest(status=result.status_code), patch.object(requests, "post", return_value=result) as post:
                    with self.assertRaises((ValueError, requests.HTTPError)):
                        moss_entry.save_entry(GROUP, "kg-metadata", Graph(), endpoint=PROD)
                    self.assertFalse(post.call_args.kwargs["allow_redirects"])


class CatalogTools(unittest.TestCase):
    def test_metadata_publication_preserves_unowned_rdf_and_flags(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {ENV: "production"}, clear=True):
            path = Path(tmp) / "metadata.yaml"
            path.write_text("id: example\ndatabus-account: knowledge-graph-catalog\n"
                            "moss-publish: true\ndatabus-publish: true\n", encoding="utf-8")
            before = path.read_bytes()
            graph = Graph()
            triple = (URIRef(GROUP), URIRef("urn:custom"), Literal("keep"))
            graph.add(triple)
            with (
                patch.object(publisher, "read_entry", return_value=graph) as read,
                patch.object(publisher, "save_entry", side_effect=[requests.Timeout, None]) as save,
            ):
                with self.assertRaises(requests.Timeout):
                    publisher.publish(path)
                self.assertEqual(path.read_bytes(), before)
                publisher.publish(path)
                read.assert_called_with(GROUP, "kg-metadata", allow_missing=True, endpoint=PROD)
                self.assertIn(triple, save.call_args.args[2])
                self.assertEqual(save.call_args.kwargs["endpoint"], PROD)
            self.assertEqual(yaml.safe_load(path.read_text())["databus-publish"], True)
            self.assertEqual(yaml.safe_load(path.read_text())["moss-publish"], False)

    def test_enrichment_uses_one_origin_and_dry_run_never_contacts_moss(self):
        with (
            patch.dict(os.environ, {ENV: "production"}, clear=True),
            patch.object(sizes, "compute", return_value={GROUP: {"urn:d": 23}}),
            patch.object(sizes, "read_entry", return_value=Graph()) as size_read,
            patch.object(sizes, "save_entry") as size_save,
            patch.object(frequency, "get_kgs", return_value=[GROUP]),
            patch.object(frequency, "get_updates_last_180_days", return_value=2),
            patch.object(frequency, "read_entry", return_value=Graph()) as freq_read,
            patch.object(frequency, "save_entry") as freq_save,
            redirect_stdout(io.StringIO()),
        ):
            sizes.run(True)
            size_read.assert_not_called()
            size_save.assert_not_called()
            sizes.run(False)
            frequency.main()
            self.assertEqual([c.args[0] for c in size_save.call_args_list], [GROUP, sizes.CATALOG])
            for spy in (size_read, size_save, freq_read, freq_save):
                self.assertTrue(spy.called)
                self.assertTrue(all(c.kwargs["endpoint"] == PROD for c in spy.call_args_list))

    def test_monitoring_collects_with_target_and_binds_report(self):
        result = check("access", "readable", 1)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {ENV: "production"}, clear=True):
            output = Path(tmp)
            with (
                patch.object(monitor, "resolve_targets", return_value=([REGISTRATION], {}, 1)),
                patch.object(monitor.DownloadChecks, "check_access", return_value=result),
                patch.object(monitor, "follow_up", return_value=[]) as follow_up,
            ):
                monitor.collect(ROOT, output, "access", RUN)
            self.assertEqual(follow_up.call_args.kwargs["endpoint"], PROD)
            target.read_moss_report(output / "observations.ttl", PROD, required=True)

    def test_interrupted_monitoring_retains_verified_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {ENV: "production"}, clear=True):
            output = Path(tmp)
            original = check("access", "readable", 1)
            with (
                patch.object(monitor, "resolve_targets", return_value=([REGISTRATION, REGISTRATION], {}, 2)),
                patch.object(monitor.DownloadChecks, "check_access", side_effect=[original, requests.Timeout]),
                self.assertRaises(requests.Timeout),
            ):
                monitor.collect(ROOT, output, "access", RUN)
            payload = target.read_moss_report(output / "observations.ttl", PROD, required=True)
            self.assertEqual(set(Graph().parse(data=payload, format="turtle").subjects()),
                             {URIRef(original.observation_id)})

    def test_integrity_history_and_repeat_failure_reads_use_selected_origin(self):
        checker = Mock()
        checker.integrity_exclusion.return_value = None
        result = check("access", "timeout", 1)
        with (
            patch.dict(os.environ, {ENV: "production"}, clear=True),
            patch.object(monitor, "read_entry", return_value=Graph()) as read,
        ):
            monitor.integrity_queue([replace(REGISTRATION, active=True)], checker)
            monitor.follow_up([result], RUN, False)
            self.assertEqual(read.call_count, 2)
            self.assertTrue(all(c.kwargs["endpoint"] == PROD for c in read.call_args_list))

    def test_monitoring_report_cannot_be_routed_to_other_origin_or_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "observations.ttl"
            observations.write_report(report, [check("access", "readable", 1)], RUN)
            target.bind_report_origin(report, DEV)
            with patch.object(observations, "read_entry") as read, patch.object(observations, "save_entry") as save:
                with self.assertRaisesRegex(ValueError, "different MOSS origin"):
                    observations.publish_report(report, endpoint=PROD, dry_run=False)
                report.write_bytes(report.read_bytes() + b"\n")
                with self.assertRaisesRegex(ValueError, "does not match"):
                    observations.publish_report(report, endpoint=DEV, dry_run=False, require_bound_report=True)
                read.assert_not_called()
                save.assert_not_called()

    def test_production_replay_keeps_target_and_skips_duplicate_save(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {ENV: "production"}, clear=True):
            report = Path(tmp) / "observations.ttl"
            observations.write_report(report, [check("access", "readable", 1)], RUN)
            with patch.object(observations, "read_entry") as read:
                with self.assertRaisesRegex(ValueError, "no recorded MOSS origin"):
                    observations.publish_report(report, dry_run=False)
                read.assert_not_called()
            target.bind_report_origin(report, PROD)
            group, incoming = next(iter(observations.reports_by_group(Graph().parse(report)).items()))
            with patch.object(observations, "read_entry", return_value=incoming) as read, patch.object(
                    observations, "save_entry") as save:
                self.assertEqual(observations.publish_report(str(report), dry_run=False), {group: 0})
                read.assert_called_once_with(group, observations.MODULE, allow_missing=True, endpoint=PROD)
                save.assert_not_called()

    def test_publisher_parses_exact_verified_report_even_if_file_is_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "observations.ttl"
            original = check("access", "readable", 1)
            observations.write_report(report, [original], RUN)
            target.bind_report_origin(report, PROD)

            def verify_then_replace(*args, **kwargs):
                verified = target.read_moss_report(*args, **kwargs)
                observations.write_report(report, [check("access", "readable", 2)], RUN)
                return verified

            with (
                patch.object(observations, "read_moss_report", side_effect=verify_then_replace),
                patch.object(observations, "read_entry", return_value=Graph()),
                patch.object(observations, "save_entry") as save,
            ):
                observations.publish_report(report, endpoint=PROD, dry_run=False)
            saved_graph = save.call_args.args[2]
            self.assertEqual(set(saved_graph.subjects()), {URIRef(original.observation_id)})

    def test_read_only_production_diagnostics_use_same_fixed_queries(self):
        for args in (["catalog-size"], ["monitoring-smoke"], ["kg-size", "example"], ["kg-monitoring", "example"]):
            dev = diagnostics.sparql_request(["moss-dev", *args])
            prod = diagnostics.sparql_request(["moss-prod", *args])
            self.assertEqual(prod.full_url, dev.full_url.replace(DEV, PROD))
            self.assertEqual(prod.get_method(), "GET")
            self.assertIsNone(prod.get_header("Authorization"))


class MonthlyMossExport(unittest.TestCase):
    def write_fixture(self, base, *, origin):
        def row(kind, filename, data, **fields):
            path = base / kind / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return {"status": "ok", "sha256": sha256(data).hexdigest(), **fields}

        def manifest(kind, name, rows):
            path = base / kind / "provenance" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, rows[0].keys())
                writer.writeheader()
                writer.writerows(rows)

        source, databus, moss = release.KINDS
        yaml_path = "knowledge-graphs/example/metadata.yaml"
        manifest(source, "manifest.csv", [row(source, yaml_path, b"id: example\n", path=yaml_path, kg_id="example")])
        version = GROUP + "/core/1"
        for kind, name, items in (
            (databus, "manifest.csv", [("version", version)]),
            (databus, "hierarchy-manifest.csv", [("group", GROUP), ("artifact", GROUP + "/core")]),
            (moss, "manifest.csv", [("kg", GROUP)]),
        ):
            rows = []
            for item, resource in items:
                path = f"knowledge-graphs/example/{item}.ttl"
                fields = {
                    "version": {"version_uri": resource},
                    "group": {"resource_uri": resource, "type": item},
                    "artifact": {"resource_uri": resource, "type": item},
                    "kg": {"kg": "example", "group_uri": resource,
                           "entry_url": origin + ENTRY, "content_url": origin + RAW},
                }[item]
                rows.append(row(kind, path, f"<{resource}> <urn:statement> 1 .".encode(), file=path, **fields))
            manifest(kind, name, rows)
        (base / databus / "provenance" / "context.jsonld").write_text("{}", encoding="utf-8")

    def build(self, base, release_id, origin, *args):
        env = {ENV: origin, "GITHUB_SHA": "fixture", "KG_CATALOG_SOFTWARE_VERSION": "v1"}
        with (
            chdir(base),
            patch.dict(os.environ, env, clear=True),
            patch.object(sys, "argv", ["build_monthly_release.py", "--release", release_id, *args]),
            redirect_stdout(io.StringIO()),
        ):
            release.main()
        return base / "release-assets" / f"{release_id}.zip"

    def test_production_export_provenance_matches_and_can_compare_development_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.write_fixture(base, origin=DEV)
            previous = self.build(base, "kg-catalog-2026-11", "development", "--first-release")
            self.write_fixture(base, origin=PROD)
            archive = self.build(base, "kg-catalog-2026-12", "production",
                                 "--previous-archive", str(previous), "--previous-tag", "kg-catalog-2026-11")
            with zipfile.ZipFile(archive) as snapshot:
                info = json.loads(snapshot.read("release-info.json"))
                changes = json.loads(snapshot.read("changes.json"))
            self.assertEqual(info["metadata_sources"]["level"], PROD)
            self.assertEqual(changes["collections"]["kg_level_metadata"]["counts"],
                             {"added": 0, "removed": 0, "modified": 0,
                              "serialization_only_changes": 0, "unchanged": 1})
            with self.assertRaisesRegex(RuntimeError, "MOSS export URLs do not match"):
                self.build(base, "kg-catalog-2027-01", "development", "--first-release")

    def test_exporter_reads_production_and_records_matching_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            bindings = {"results": {"bindings": [{"s": {"value": GROUP}}]}}
            with (
                patch.dict(os.environ, {ENV: "production"}, clear=True),
                patch.object(sys, "argv", ["fetch_moss_catalog.py", "--output", str(out)]),
                patch.object(exporter, "request", side_effect=[
                    (json.dumps(bindings).encode(), "application/sparql-results+json"),
                    (f"<{GROUP}> <urn:statement> 1 .".encode(), "text/turtle"),
                ]) as get,
            ):
                self.assertEqual(exporter.main(), 0)
            self.assertTrue(get.call_args_list[0].args[0].startswith(PROD + "/sparql/?"))
            self.assertEqual(get.call_args_list[1].args[0], PROD + RAW)
            with (out / "provenance" / "manifest.csv").open(newline="", encoding="utf-8") as file:
                release.validate_moss_export(list(csv.DictReader(file)), PROD)

    def test_export_rejects_cross_origin_redirect(self):
        manager = Mock()
        manager.__enter__ = Mock(return_value=Mock(geturl=lambda: DEV + RAW))
        manager.__exit__ = Mock(return_value=False)
        with patch.object(exporter.urllib.request, "urlopen", return_value=manager):
            with self.assertRaisesRegex(ValueError, "redirected to a different origin"):
                exporter.request(PROD + RAW, timeout=5, retries=0)
        manager.__enter__.return_value.read.assert_not_called()

    def test_export_rejects_partial_or_sparql_error_responses(self):
        for status, headers in ((206, {}), (200, {"X-SQL-State": "S1TAT"}),
                                (200, {"X-SPARQL-MaxRows": "10"})):
            with self.subTest(status=status, headers=headers):
                reply = Mock(status=status, headers=headers, geturl=lambda: PROD + RAW)
                manager = Mock()
                manager.__enter__ = Mock(return_value=reply)
                manager.__exit__ = Mock(return_value=False)
                with patch.object(exporter.urllib.request, "urlopen", return_value=manager):
                    with self.assertRaisesRegex(ValueError, "incomplete or unexpected"):
                        exporter.request(PROD + RAW, timeout=5, retries=0)
                reply.read.assert_not_called()

    def test_direct_kg_export_exit_code_and_manifest_status(self):
        turtle = f"<{GROUP}> <urn:statement> 1 .".encode()
        for response, status, exit_code in (
            ((None, "HTTP 404"), "missing", 1),
            ((b"", "text/turtle"), "failed", 1),
            ((turtle, "text/turtle"), "ok", 0),
        ):
            with (
                self.subTest(status=status),
                tempfile.TemporaryDirectory() as tmp,
                patch.dict(os.environ, {ENV: "development"}, clear=True),
                patch.object(sys, "argv", ["fetch_moss_catalog.py", "--output", tmp, "--kg", "example"]),
                patch.object(exporter, "request", return_value=response),
            ):
                result = exporter.main()
                with (Path(tmp) / "provenance" / "manifest.csv").open(newline="", encoding="utf-8") as file:
                    row, = csv.DictReader(file)
                self.assertEqual(row["status"], status)
                if status == "missing":
                    self.assertEqual(row["error"], "HTTP 404")
                self.assertEqual(result, exit_code)

    def test_direct_kg_export_refuses_stale_discovery_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            provenance = out / "provenance"
            provenance.mkdir()
            (provenance / "discovery.json").write_text("{}", encoding="utf-8")
            with (
                patch.dict(os.environ, {ENV: "production"}, clear=True),
                patch.object(sys, "argv", ["fetch_moss_catalog.py", "--output", str(out), "--kg", "example"]),
                patch.object(exporter, "request") as get,
                self.assertRaises(SystemExit),
            ):
                exporter.main()
            get.assert_not_called()

    def test_production_export_cannot_publish_empty_discovery(self):
        with patch.object(exporter, "request", return_value=(b'{"results":{"bindings":[]}}', "application/sparql-results+json")):
            with self.assertRaisesRegex(ValueError, "zero KG Catalog groups"):
                exporter.discover(PROD, 5, 0)


class WorkflowTargets(unittest.TestCase):
    def test_schedules_target_capture_and_write_only_credentials(self):
        definitions = {
            "check_and_publish.yml": (set(), {"Publish metadata to MOSS"}, "check-and-publish"),
            "update_kg_sizes.yml": ({"26 * * * *"}, {"Update KG catalog sizes", "Update KG update frequency in MOSS"}, "update-kg-metadata"),
            "monitor_distributions.yml": ({"17 4 * * 1", "47 5 * * *"}, {"Publish only the saved observations"}, "checks"),
            "monthly-metadata-release.yml": ({"17 6 1 * *"}, set(), "release"),
        }
        for file, (crons, writer_names, resolver_job) in definitions.items():
            with self.subTest(file=file):
                workflow = yaml.load((ROOT / ".github/workflows" / file).read_text(), Loader=yaml.BaseLoader)
                self.assertEqual({row["cron"] for row in workflow["on"].get("schedule", [])}, crons)
                self.assertNotIn(ENV, workflow.get("env", {}))
                secret_steps = set()
                for job_name, job in workflow["jobs"].items():
                    self.assertNotIn("MOSS_KG_CATALOG", repr(job.get("env", {})))
                    for step in job["steps"]:
                        env = step.get("env", {})
                        if step.get("id") == "moss":
                            self.assertEqual(job_name, resolver_job)
                            self.assertEqual(env[ENV], "${{ vars.KG_CATALOG_MOSS_TARGET }}")
                        if "MOSS_KG_CATALOG_PROD" in env:
                            secret_steps.add(step["name"])
                            self.assertIn("== 'production' && secrets.MOSS_KG_CATALOG_PROD", env["MOSS_KG_CATALOG_PROD"])
                            self.assertIn("== 'development' && secrets.MOSS_KG_CATALOG", env["MOSS_KG_CATALOG"])
                            self.assertNotIn("vars.", env[ENV])
                        else:
                            self.assertNotIn("MOSS_KG_CATALOG", env)
                self.assertEqual(secret_steps, writer_names)
                self.assertEqual(sum(s.get("id") == "moss" for j in workflow["jobs"].values() for s in j["steps"]), 1)

    def test_monitoring_uses_captured_target_and_verifies_report_before_secret(self):
        workflow = yaml.load((ROOT / ".github/workflows/monitor_distributions.yml").read_text(),
                             Loader=yaml.BaseLoader)
        jobs = workflow["jobs"]
        self.assertEqual(jobs["checks"]["outputs"]["moss_target"], "${{ steps.moss.outputs.target }}")
        verify, publish = jobs["publish"]["steps"][-2:]
        expected = "${{ needs.checks.outputs.moss_target }}"
        self.assertEqual(verify["env"][ENV], expected)
        self.assertEqual(publish["env"][ENV], expected)
        self.assertIn('test -n "$KG_CATALOG_MOSS_TARGET"', verify["run"])
        self.assertIn("--report", verify["run"])
        self.assertIn("--require-bound-report", publish["run"])
        self.assertEqual(jobs["publish"]["concurrency"]["group"], "kg-catalog-moss-writers")
