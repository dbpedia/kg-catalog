from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import RDF
import requests
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import publish_distribution_observations as publication
import run_distribution_monitoring as monitoring
from distribution_checks import CheckLimits, CheckResult, CheckSkip
from distribution_inventory import Registration

CATALOG = monitoring.CATALOG
RUN = "https://github.com/dbpedia/kg-catalog/actions/runs/42"
PREVIOUS_RUN = RUN.rsplit("/", 1)[0] + "/41"
DIGEST = "a" * 64


def published(version, file, url):
    artifact = version.rpartition("/")[0]
    return {
        **{key: {"type": "uri", "value": value} for key, value in {
            "group": artifact.rpartition("/")[0], "artifact": artifact, "version": version,
            "distribution": f"{version}#{file}", "file": f"{version}/{file}", "url": url,
        }.items()},
        "label": {"type": "literal", "value": version.rsplit("/", 1)[1]},
        "sha256": {"type": "literal", "value": DIGEST},
    }


class MonitoringRun(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.repo = Path(work.name)
        self.output = self.repo / "report"
        self.rows = {}

    def add_release(self, artifact, label, files):
        group, _, name = artifact.rpartition("/")
        kg = group.rsplit("/", 1)[1]
        path = self.repo / "knowledge-graphs" / kg / "metadata.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = yaml.safe_load(path.read_text()) if path.exists() else {
            "databus-account": "knowledge-graph-catalog", "id": kg, "artifacts": [],
        }
        artifact_data = next((item for item in data["artifacts"] if item["artifact"] == name), None)
        if artifact_data is None:
            artifact_data = {"artifact": name, "versions": []}
            data["artifacts"].append(artifact_data)
        artifact_data["versions"].append({"version": label, "distributions": [
            {"file": source, "sha256": DIGEST, "size": size} for _, source, size in files
        ]})
        path.write_text(yaml.safe_dump(data))
        version = f"{artifact}/{label}"
        self.rows[version] = [published(version, filename, source) for filename, source, _ in files]
        return version

    def test_pilot_inventory_selects_latest_by_catalog_rule_and_reports_missing_artifacts(self):
        artifact = monitoring.PILOT[0]
        rows = [published(artifact + "/" + label, "data.ttl", "https://example.invalid/data")
                for label in ("v9", "v10")]
        with patch.object(monitoring, "complete_rows", return_value=rows):
            releases, problems = monitoring.pilot_versions()
        self.assertEqual(releases, [artifact + "/v10"])
        self.assertEqual(set(problems), set(monitoring.PILOT[1:]))

    def test_catalog_access_checks_only_active_distributions_in_latest_releases(self):
        group = CATALOG + "/example"
        first, second = group + "/core", group + "/extra"
        older = self.add_release(first, "v9", [("old.ttl", "https://example.invalid/old", 20)])
        current = self.add_release(first, "v10", [
            ("active.ttl", "https://download.example/active", 20),
            ("pending.ttl", "https://example.invalid/pending", 20),
            ("missing.ttl", "https://example.invalid/missing-status", 20),
        ])
        other = self.add_release(second, "v1", [("extra.ttl", "https://download.example/extra", 20)])
        metadata_path = self.repo / "knowledge-graphs/example/metadata.yaml"
        data = yaml.safe_load(metadata_path.read_text())
        data["artifacts"][0]["versions"][0]["distributions"][0]["status"] = "active"
        active, pending, _ = data["artifacts"][0]["versions"][1]["distributions"]
        active["status"], pending["status"] = "active", "pending"
        data["artifacts"][1]["versions"][0]["distributions"][0]["status"] = "active"
        metadata_path.write_text(yaml.safe_dump(data))
        empty = CATALOG + "/empty"
        ambiguous = group + "/ambiguous"
        inventory = ({group: {}, empty: {}}, {
            (group, first): {older: "v9", current: "v10"},
            (group, second): {other: "v1"},
            (group, ambiguous): {ambiguous + "/v1": "v1", ambiguous + "/2026-01": "2026-01"},
        })

        def request(reg, kind, transfer):
            self.assertEqual(kind, "access")
            if reg.version == current:
                raise ConnectionResetError
            transfer.bytes_received = 1024
            return "readable", None, None

        with patch.object(monitoring, "version_inventory", return_value=inventory), \
                patch.object(monitoring, "pilot_versions") as pilot, \
                patch.object(monitoring, "read_releases",
                             return_value={version: self.rows[version] for version in (current, other)}) as records, \
                patch.object(monitoring.DownloadChecks, "_request", side_effect=request) as get, \
                patch.object(monitoring, "read_entry") as moss:
            results = monitoring.collect(self.repo, self.output, "access", RUN, catalog_wide=True)
        pilot.assert_not_called()
        moss.assert_not_called()
        records.assert_called_once_with([current, other])
        self.assertEqual([call.args[0].distribution for call in get.call_args_list],
                         [current + "#active.ttl", other + "#extra.ttl"])
        self.assertCountEqual([item.reason for item in results if isinstance(item, CheckSkip)],
                              ["not-active-in-yaml", "not-active-in-yaml"])
        summary = (self.output / "summary.md").read_text()
        for fragment in ("Scope: **catalog-wide**", "**2 / 2** selected latest releases",
                         "**4** reconciled, **2** active", "**2** checked", "**2** skipped", "Runtime:",
                         "Report-only catalog-wide run. Changing `dry_run` alone does not enable publication.",
                         "<code>download.example</code> | <code>networkError</code> | 1", empty, ambiguous):
            self.assertIn(fragment, summary)
        graph = Graph().parse(self.output / "observations.ttl", format="turtle")
        self.assertEqual(sum(1 for _ in graph.subjects(RDF.type, publication.MON.Check)), 2)
        self.assertEqual(sum(1 for _ in graph.subjects(RDF.type, publication.MON.Skip)), 2)
        self.assertEqual(len(set(graph.subjects(publication.MON.reportOnly, Literal(True)))), 4)

    def test_catalog_reports_confirmed_and_unexplained_inventory_gaps(self):
        group = CATALOG + "/example"
        missing_artifact = group + "/missing/v1"
        missing_release = group + "/core/v2"
        unresolved = self.add_release(group + "/core", "v1", [
            ("data.ttl", "https://example.invalid/data", 20),
        ])
        self.rows[unresolved][0].pop("file")
        self.rows[missing_artifact] = [published(missing_artifact, "data.ttl", "https://example.invalid/data")]
        self.rows[missing_release] = [published(missing_release, "data.ttl", "https://example.invalid/data")]
        with patch.object(monitoring, "catalog_versions", return_value=(list(self.rows), {})), \
                patch.object(monitoring, "read_releases", return_value=self.rows), \
                patch.object(monitoring.DownloadChecks, "_request") as get:
            with self.assertRaisesRegex(ValueError, "No monitoring records"):
                monitoring.collect(self.repo, self.output, "access", RUN, catalog_wide=True)
        get.assert_not_called()
        summary = (self.output / "summary.md").read_text()
        for version, reason in ((missing_artifact, "No matching artifact in YAML"),
                                (missing_release, "No matching release in YAML"),
                                (unresolved, "could not reconcile the Databus release with YAML")):
            self.assertIn(f"<code>{reason}</code>: 1", summary)
            self.assertIn(f"<code>{version}</code>: <code>{reason}</code>", summary)

    def test_manual_catalog_checks_reject_targeting_and_publishing_before_inventory(self):
        with patch.object(monitoring, "resolve_targets") as resolve:
            for mode, options, error in (
                ("integrity", {"dry_run": False}, "cannot publish"),
                ("access", {"version": CATALOG + "/example/core/v1"}, "without a version"),
                ("access", {"dry_run": False}, "cannot publish"),
                ("access", {"limits": CheckLimits(probe_bytes=1025)}, "capped at 1,024"),
            ):
                with self.subTest(mode=mode, options=options), self.assertRaisesRegex(ValueError, error):
                    monitoring.collect(self.repo, self.output, mode, RUN, catalog_wide=True, **options)
        resolve.assert_not_called()

    def test_manual_historical_dry_run_saves_report_and_summary_without_credential(self):
        artifact = CATALOG + "/example/core"
        older = self.add_release(artifact, "v1", [
            ("a.ttl", "https://example.invalid/a", 20), ("b.ttl", "https://example.invalid/b", 21),
        ])
        self.add_release(artifact, "v2", [("a.ttl", "https://example.invalid/a", 20)])
        selected = older + "#b.ttl"
        metadata_path = self.repo / "knowledge-graphs/example/metadata.yaml"
        metadata = yaml.safe_load(metadata_path.read_text())
        metadata.update({"databus-publish": False, "moss-publish": True})
        metadata["artifacts"][0]["versions"][0]["distributions"][1]["status"] = "active"
        metadata_path.write_text(yaml.safe_dump(metadata))
        original_yaml = metadata_path.read_bytes()
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(monitoring, "read_releases", return_value={older: self.rows[older]}) as records, \
                patch.object(monitoring.DownloadChecks, "_request", return_value=("timeout", None, None)) as get, \
                patch.object(monitoring, "read_entry", side_effect=requests.Timeout), \
                patch.object(publication, "save_entry") as save:
            results = monitoring.collect(self.repo, self.output, "access", RUN,
                                         version=older, distribution=selected)
            records.assert_called_once_with([older])
            self.assertEqual(get.call_count, 1)
            self.assertEqual(get.call_args.args[0].distribution, selected)
            save.assert_not_called()
        result, = results
        graph = Graph().parse(self.output / "observations.ttl", format="turtle")
        self.assertIn((URIRef(result.observation_id), publication.MON.version, URIRef(older)), graph)
        self.assertIn((URIRef(result.observation_id), publication.MON.outcome, publication.MON.timeout), graph)
        self.assertEqual(metadata_path.read_bytes(), original_yaml)
        summary = (self.output / "summary.md").read_text()
        self.assertIn("Dry run", summary)
        self.assertIn("history unavailable", summary)
        self.assertIn(selected, summary)
        self.assertNotIn(older + "#a.ttl", summary)

    def test_invalid_manual_target_cannot_fall_back_to_pilot_downloads(self):
        version = self.add_release(CATALOG + "/example/core", "v1", [
            ("data.ttl", "https://example.invalid/data", 20),
        ])
        with patch.object(monitoring, "pilot_versions") as pilot, \
                patch.object(monitoring, "read_releases", return_value=self.rows), \
                patch.object(monitoring.DownloadChecks, "_request") as get:
            with self.assertRaisesRegex(ValueError, "No monitoring records"):
                monitoring.collect(self.repo, self.output, "access", RUN,
                                   version=version, distribution=version + "#other.ttl")
            pilot.assert_not_called()
            get.assert_not_called()
        self.assertIn("distribution was not found", (self.output / "summary.md").read_text())
        self.assertFalse((self.output / "observations.ttl").exists())

    def test_failed_file_preserves_earlier_observations_and_the_batch_continues(self):
        version = self.add_release(CATALOG + "/example/core", "v1", [
            (f"{name}.ttl", f"https://example.invalid/{name}", 20) for name in ("a", "b", "c")
        ])
        report = self.output / "observations.ttl"
        paths = {name: URIRef(f"{version}#{name}.ttl") for name in ("a", "b", "c")}
        first_observation = []

        def request(reg, kind, transfer):
            if URIRef(reg.distribution) == paths["b"]:
                graph = Graph().parse(report, format="turtle")
                first, = graph.subjects(publication.MON.distribution, paths["a"])
                first_observation.append(first)
                raise UnicodeError("request target could not be encoded")
            transfer.bytes_received = 8
            return "readable", None, None

        with patch.object(monitoring, "read_releases", return_value=self.rows), \
                patch.object(monitoring.DownloadChecks, "_request", side_effect=request), \
                patch.object(monitoring, "read_entry", return_value=Graph()):
            results = monitoring.collect(self.repo, self.output, "access", RUN, version=version)

        graph = Graph().parse(report, format="turtle")
        self.assertEqual(len(results), 3)
        self.assertEqual(first_observation, [URIRef(results[0].observation_id)])
        self.assertEqual(set(graph.subjects(RDF.type, publication.MON.Check)),
                         {URIRef(result.observation_id) for result in results})
        for path, outcome in ((paths["a"], publication.MON.readable), (paths["b"], publication.MON.httpError),
                              (paths["c"], publication.MON.readable)):
            subject, = graph.subjects(publication.MON.distribution, path)
            self.assertIn((subject, publication.MON.outcome, outcome), graph)
        summary = (self.output / "summary.md").read_text()
        for path in paths.values():
            self.assertIn(str(path), summary)

    def test_weekly_schedule_stages_catalog_access_for_the_existing_publisher(self):
        version = self.add_release(CATALOG + "/example/core", "v1", [
            ("active.ttl", "https://example.invalid/active", 20),
            ("pending.ttl", "https://example.invalid/pending", 20),
        ])
        metadata = self.repo / "knowledge-graphs/example/metadata.yaml"
        data = yaml.safe_load(metadata.read_text())
        data["artifacts"][0]["versions"][0]["distributions"][0]["status"] = "active"
        metadata.write_text(yaml.safe_dump(data))
        with patch.object(monitoring, "catalog_versions", return_value=([version], {})), \
                patch.object(monitoring, "pilot_versions") as pilot, \
                patch.object(monitoring, "read_releases", return_value=self.rows), \
                patch.object(monitoring.DownloadChecks, "_request", return_value=("timeout", None, None)) as get:
            check, skip = monitoring.collect(self.repo, self.output, None, RUN,
                                             schedule=monitoring.WEEKLY_ACCESS, dry_run=False)
        pilot.assert_not_called()
        get.assert_called_once()
        self.assertEqual(get.call_args.args[1], "access")
        self.assertEqual(check.registration.distribution, version + "#active.ttl")
        self.assertEqual(skip.reason, "not-active-in-yaml")
        report = self.output / "observations.ttl"
        with patch.object(publication, "read_entry", return_value=Graph()), \
                patch.object(publication, "save_entry") as save:
            self.assertEqual(publication.publish_report(report, dry_run=False), {CATALOG + "/example": 2})
            save.assert_called_once()
        summary = (self.output / "summary.md").read_text()
        self.assertIn("Scope: **catalog-wide**. Report prepared for the MOSS publish job.", summary)
        self.assertIn("Access limit per probe: **1,024 bytes**.", summary)

    def test_manual_pilot_access_and_integrity_keep_existing_budget_and_scope(self):
        versions = [self.add_release(artifact, "v1", [(f"{i}.ttl", f"https://example.invalid/{i}", 6)])
                    for i, artifact in enumerate(monitoring.PILOT)]
        limits = CheckLimits(file_bytes=7, batch_bytes=10, probe_bytes=2)

        def request(reg, kind, transfer):
            transfer.bytes_received = 2 if kind == "access" else reg.registered_bytes
            return ("readable", None, None) if kind == "access" else ("match", None, DIGEST)

        with patch.object(monitoring, "pilot_versions", return_value=(versions, {})), \
                patch.object(monitoring, "read_releases", return_value=self.rows), \
                patch.object(monitoring.DownloadChecks, "_request", side_effect=request):
            access = monitoring.collect(self.repo, self.output, monitoring.SCHEDULES["17 4 * * 1"],
                                        RUN, limits=limits)
            self.assertEqual(len(access), 4)
            self.assertTrue(all(isinstance(result, CheckResult) and result.outcome == "readable" for result in access))
            with patch.object(monitoring, "catalog_versions") as catalog:
                integrity = monitoring.collect(self.repo, self.output, "integrity", RUN, limits=limits, dry_run=False)
                catalog.assert_not_called()
        self.assertIn("Scope: **pilot**", (self.output / "summary.md").read_text())
        self.assertEqual(sum(isinstance(item, CheckResult) for item in integrity), 1)
        self.assertCountEqual([item.reason for item in integrity if isinstance(item, CheckSkip)],
                              ["pilot-access-only", "batch-byte-limit", "batch-byte-limit"])

    def test_monthly_integrity_rotates_exact_registrations_and_separates_exclusions(self):
        names = ("a", "b", "c", "large", "missing", "unknown-history")
        regs = {}
        for name in names:
            group = CATALOG + ("/unavailable" if name == "unknown-history" else "/example")
            version = group + f"/{name}/v1"
            regs[name] = Registration(group, version, version + "#data.ttl", version + "/data.ttl",
                                      "https://example.invalid/" + name, None if name == "missing" else DIGEST,
                                      None if name == "missing" else DIGEST, None,
                                      11 if name == "large" else 6, True)
        history = Graph()
        for name, day, outcome in (("a", 3, "timeout"), ("b", 1, "match")):
            reg = regs[name]
            previous = CheckResult(reg, "integrity", uuid4().urn, datetime(2026, 11, day, tzinfo=timezone.utc),
                                   outcome, None, 6, DIGEST if outcome == "match" else None)
            history += publication.observation_graph([previous], PREVIOUS_RUN)
        # An access check and an integrity skip must not move c to the back of the integrity queue.
        stamp = datetime(2026, 11, 5, tzinfo=timezone.utc)
        history += publication.observation_graph([
            CheckResult(regs["c"], "access", uuid4().urn, stamp, "readable", 206, 6),
            CheckSkip(regs["c"], "integrity", stamp, "batch-byte-limit"),
        ], PREVIOUS_RUN)

        def read(group, *args, **kwargs):
            if group.endswith("/unavailable"):
                raise requests.Timeout
            return history

        def request(reg, kind, transfer):
            self.assertEqual(kind, "integrity")
            transfer.bytes_received = 6
            return "match", None, DIGEST

        with patch.object(monitoring, "resolve_targets", return_value=(list(regs.values()), {}, len(regs))) as select, \
                patch.object(monitoring, "read_entry", side_effect=read), \
                patch.object(monitoring.DownloadChecks, "_request", side_effect=request):
            for name in ("c", "b", "a"):
                results = monitoring.collect(self.repo, self.output, None, RUN,
                                             schedule="47 5 1 * *", dry_run=False,
                                             limits=CheckLimits(file_bytes=10, batch_bytes=10))
                checked, *skips = results
                self.assertEqual(checked.registration, regs[name])
                self.assertCountEqual([item.reason for item in skips],
                                      ["batch-byte-limit", "batch-byte-limit", "file-byte-limit",
                                       "missing-expected-checksum", "integrity-history-unavailable"])
                history += Graph().parse(self.output / "observations.ttl", format="turtle")
            manual = monitoring.collect(self.repo, self.output, "integrity", RUN, catalog_wide=True,
                                        limits=CheckLimits(file_bytes=10, batch_bytes=10))
        select.assert_called_with(self.repo, None, None, catalog_wide=True)
        graph = Graph().parse(self.output / "observations.ttl", format="turtle")
        self.assertEqual(len(set(graph.subjects(publication.MON.reportOnly, Literal(True)))), len(manual))
        summary = (self.output / "summary.md").read_text()
        self.assertIn("**2** eligible distributions deferred (2 by bytes, 0 by time)", summary)
        self.assertIn("<code>file-byte-limit</code>: 1", summary)
        self.assertIn("<code>missing-expected-checksum</code>: 1", summary)

    def test_saved_report_retries_after_publish_failure_without_downloads_or_duplicates(self):
        version = self.add_release(CATALOG + "/example/core", "v1", [
            ("data.ttl", "https://example.invalid/data", 20),
        ])
        path = self.output / "observations.ttl"
        stored = Graph()

        def save(group, module, graph, **kwargs):
            self.assertTrue(path.is_file())
            stored.__iadd__(graph)
            raise RuntimeError("simulated failure after MOSS stored the entry")

        with patch.object(monitoring, "read_releases", return_value=self.rows), \
                patch.object(monitoring.DownloadChecks, "_request", return_value=("readable", None, None)) as get, \
                patch.object(publication, "read_entry", side_effect=lambda *a, **k: stored + Graph()), \
                patch.object(publication, "save_entry", side_effect=save) as post:
            result, = monitoring.collect(self.repo, self.output, "access", RUN, version=version, dry_run=False)
            report_bytes = path.read_bytes()
            with self.assertRaisesRegex(RuntimeError, "simulated failure"):
                publication.publish_report(path, dry_run=False)
            self.assertEqual(publication.publish_report(path, dry_run=False), {result.registration.group: 0})
            self.assertEqual(path.read_bytes(), report_bytes)
            self.assertEqual(list(stored.subjects(RDF.type, publication.MON.Check)),
                             [URIRef(result.observation_id)])
            get.assert_called_once()
            post.assert_called_once()

    def test_repeated_failures_are_reported_only_after_a_distinct_preceding_run(self):
        base = CATALOG + "/test"
        version = base + "/core/v1"
        source = "https://example.invalid/current"
        registration = Registration(base, version, version + "#data.ttl", version + "/data.ttl",
                                    source, DIGEST, DIGEST, None, 10)

        def observation(day, outcome, reg=registration):
            return CheckResult(reg, "access", uuid4().urn, datetime(2026, 11, day, tzinfo=timezone.utc),
                               outcome, 404, 0)

        current = observation(22, "notFound")
        changed = Registration(base, version, registration.distribution, registration.file,
                               "https://example.invalid/old", DIGEST, DIGEST, None, 10)
        history = publication.observation_graph(
            [observation(17, "timeout"), observation(21, "notFound", changed)], PREVIOUS_RUN)
        with patch.object(monitoring, "read_entry", return_value=history):
            notes = monitoring.follow_up([current], RUN, False)
            self.assertIn("Repeated access failure", notes[0])
            self.assertIn("2026-11-17", notes[0])
            self.assertEqual(monitoring.follow_up([current], PREVIOUS_RUN, False), [])
            self.assertIn("Confirm publisher retention", monitoring.follow_up([current], RUN, True)[0])
            history += publication.observation_graph([observation(19, "readable")], PREVIOUS_RUN)
            self.assertEqual(monitoring.follow_up([current], RUN, False), [])
        with patch.object(monitoring, "read_entry", side_effect=requests.Timeout):
            self.assertIn("history unavailable", monitoring.follow_up([current], RUN, False)[0])

    def test_summary_flags_completed_mismatch_with_both_digests(self):
        version = self.add_release(CATALOG + "/example/core", "v1",
                                   [("data.ttl", "https://example.invalid/data", 20)])

        def mismatch(reg, kind, transfer):
            transfer.bytes_received = reg.registered_bytes
            return "mismatch", None, "b" * 64

        with patch.object(monitoring, "read_releases", return_value=self.rows), \
                patch.object(monitoring.DownloadChecks, "_request", side_effect=mismatch), \
                patch.object(monitoring, "read_entry") as history:
            monitoring.collect(self.repo, self.output, "integrity", RUN, version=version)
            history.assert_not_called()
        summary = (self.output / "summary.md").read_text()
        for expected in ("SHA-256 mismatch", DIGEST, "b" * 64, "20 bytes", version + "#data.ttl"):
            self.assertIn(expected, summary)


class MonitoringWorkflow(unittest.TestCase):
    def test_schedule_manual_arguments_and_replay_artifact(self):
        workflow = yaml.load((ROOT / ".github/workflows/monitor_distributions.yml").read_text(),
                             Loader=yaml.BaseLoader)
        self.assertEqual({row["cron"] for row in workflow["on"]["schedule"]}, set(monitoring.SCHEDULES))
        self.assertEqual(workflow["on"]["workflow_dispatch"]["inputs"]["dry_run"]["default"], "true")
        steps = workflow["jobs"]["checks"]["steps"]
        publish = workflow["jobs"]["publish"]
        self.assertEqual(publish["needs"], "checks")
        self.assertEqual(" ".join(publish["if"].split()), "${{ github.event_name == 'schedule' || "
                         "(github.event_name == 'workflow_dispatch' && "
                         "((!inputs.catalog_wide && !inputs.publish_catalog_integrity && !inputs.dry_run) || "
                         "(inputs.publish_catalog_integrity && inputs.catalog_wide && inputs.mode == 'integrity' && "
                         "inputs.version == '' && inputs.distribution == '' && inputs.integrity_dry_run_bytes == ''))) }}")
        self.assertEqual(publish["concurrency"]["group"], "kg-catalog-moss-writers")
        uploader = next(step for step in steps if "upload-artifact" in step.get("uses", ""))
        downloader = next(step for step in publish["steps"] if "download-artifact" in step.get("uses", ""))
        self.assertEqual(uploader["with"]["name"], downloader["with"]["name"])
        self.assertIn("github.run_id", uploader["with"]["name"])
        self.assertNotIn("github.run_attempt", uploader["with"]["name"])
        self.assertNotIn("MOSS_KG_CATALOG", repr(steps))
        self.assertIn("publish_distribution_observations.py", publish["steps"][-1]["run"])
        run = next(step["run"] for step in steps if step.get("name") == "Run distribution checks")

        def arguments(**env):
            script = 'python() { printf "%s\\n" "$@"; }\n' + run
            return subprocess.check_output(["bash", "-ec", script], text=True,
                                           env=os.environ | {"RUN_IRI": RUN} | env).splitlines()

        manual = arguments(EVENT_NAME="workflow_dispatch", CHECK_MODE="integrity",
                           TARGET_VERSION=CATALOG + "/example/core/v1", DRY_RUN="true")
        self.assertIn("--version", manual)
        self.assertIn("integrity", manual)
        self.assertNotIn("--publish-enabled", manual)
        inputs = workflow["on"]["workflow_dispatch"]["inputs"]
        self.assertEqual(inputs["catalog_wide"]["type"], "boolean")
        self.assertEqual(inputs["catalog_wide"]["default"], "false")
        self.assertIn("report-only", inputs["catalog_wide"]["description"])
        self.assertIn("separate checkbox", inputs["dry_run"]["description"])
        self.assertEqual(inputs["publish_catalog_integrity"]["type"], "boolean")
        self.assertEqual(inputs["publish_catalog_integrity"]["default"], "false")
        run_step = next(step for step in steps if step.get("name") == "Run distribution checks")
        self.assertEqual(run_step["env"]["CATALOG_WIDE"], "${{ inputs.catalog_wide }}")
        catalog = arguments(EVENT_NAME="workflow_dispatch", CHECK_MODE="access",
                            CATALOG_WIDE="true", DRY_RUN="false")
        self.assertIn("--catalog-wide", catalog)
        self.assertNotIn("--publish-enabled", catalog)
        for dry_run in ("true", ""):
            always_dry = arguments(EVENT_NAME="workflow_dispatch", CHECK_MODE="access",
                                   CATALOG_WIDE="true", DRY_RUN=dry_run)
            self.assertIn("--catalog-wide", always_dry)
            self.assertNotIn("--publish-enabled", always_dry)
        integrity = arguments(EVENT_NAME="workflow_dispatch", CHECK_MODE="integrity",
                              CATALOG_WIDE="true", DRY_RUN="false", INTEGRITY_DRY_RUN_BYTES="250000")
        self.assertIn("--catalog-wide", integrity)
        self.assertIn("--integrity-dry-run-bytes", integrity)
        self.assertIn("250000", integrity)
        self.assertNotIn("--publish-enabled", integrity)
        opt_in = {"EVENT_NAME": "workflow_dispatch", "CHECK_MODE": "integrity",
                  "CATALOG_WIDE": "true", "PUBLISH_CATALOG_INTEGRITY": "true", "DRY_RUN": "true"}
        monthly = arguments(EVENT_NAME="schedule", SCHEDULE="47 5 1 * *")
        self.assertEqual(arguments(**opt_in), monthly)
        self.assertEqual(arguments(**(opt_in | {"DRY_RUN": "false"})), monthly)
        for invalid in ({"CHECK_MODE": "access"}, {"CATALOG_WIDE": "false"},
                        {"TARGET_VERSION": CATALOG + "/example/core/v1"}, {"TARGET_DISTRIBUTION": "some-file"},
                        {"INTEGRITY_DRY_RUN_BYTES": "250000"}):
            with self.subTest(invalid=invalid), self.assertRaises(subprocess.CalledProcessError) as error:
                arguments(**(opt_in | invalid))
            self.assertIn("::error::", error.exception.output)
        pilot = arguments(EVENT_NAME="workflow_dispatch", CHECK_MODE="access",
                          CATALOG_WIDE="false", DRY_RUN="false")
        self.assertIn("--publish-enabled", pilot)
        self.assertNotIn("--catalog-wide", pilot)
        for schedule in monitoring.SCHEDULES:
            scheduled = arguments(EVENT_NAME="schedule", SCHEDULE=schedule, CATALOG_WIDE="true")
            self.assertIn(schedule, scheduled)
            self.assertIn("--publish-enabled", scheduled)
            self.assertNotIn("--catalog-wide", scheduled)

    def test_checked_in_fixture_produces_the_documented_frontend_results(self):
        fixtures = ROOT / "tests" / "fixtures"
        graph = Graph().parse(fixtures / "distribution-monitoring.ttl", format="turtle")
        expected = json.loads((fixtures / "distribution-monitoring-expected.json").read_text())
        query = (ROOT / "docs" / "queries" / "latest-distribution-observations.rq").read_text()
        actual = {str(row.view): {"id": str(row.observation), "checkedAt": str(row.checkedAt),
                                "outcome": str(row.outcome)} for row in graph.query(query)}
        self.assertEqual(actual, expected["latest"])
        self.assertEqual({str(subject) for subject in graph.subjects(publication.MON.group, URIRef(expected["group"]))},
                         {row["id"] for row in expected["history"]})


if __name__ == "__main__":
    unittest.main()
