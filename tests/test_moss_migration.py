"""Offline regression tests for the issue #149 backup and migration journal."""
import fcntl
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import rdflib
import requests
from rdflib import BNode, Graph, Literal, URIRef
from rdflib.compare import isomorphic
from rdflib.namespace import RDF

import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import migrate_moss_catalog as migration

DEV, PROD = migration.DEVELOPMENT_ORIGIN, migration.PRODUCTION_ORIGIN
KG = (migration.CATALOG + "/example", "kg-metadata")
TOTAL = (migration.CATALOG, "kg-catalog-metadata")
MONITOR = (KG[0], "distribution-monitoring")
LEGACY = ("https://databus.dbpedia.org/deutsche-natbib/gnd", "kg-metadata")
FIXTURE = (migration.CATALOG + "/monitoring-fixture-issue-115", "distribution-monitoring")
INCLUDED = {KG, TOTAL, MONITOR}
EXCLUDED = {LEGACY, FIXTURE}
REVISION = "f" * 40


def reply(status, body=b"", content_type="text/turtle"):
    result = requests.Response()
    result.status_code = status
    result.headers["Content-Type"] = content_type
    result._content = body
    return result


def metadata(key):
    return Graph().parse(data=f"<{key[0]}> <urn:statement> [ <urn:note> \"keep\"@en ] .", format="turtle")


def report():
    return Graph().parse(data=f"""
        PREFIX mon: <https://kg-catalog.dbpedia.org/ns/monitoring#>
        <urn:uuid:11111111-1111-4111-8111-111111111111> a mon:Check ;
            mon:group <{KG[0]}> ; mon:outcome mon:match .
        <urn:uuid:22222222-2222-4222-8222-222222222222> a mon:Skip ;
            mon:group <{KG[0]}> .
    """, format="turtle")


class IndexComparison(unittest.TestCase):
    def test_only_local_generated_iris_can_match_stored_blank_nodes(self):
        stored = metadata(KG)
        indexed = Graph()
        generated = URIRef(f"{migration.CATALOG}/{'1' * 32}")
        for subject, predicate, obj in stored:
            indexed.add((generated if isinstance(subject, rdflib.BNode) else subject,
                         predicate, generated if isinstance(obj, rdflib.BNode) else obj))
        self.assertTrue(migration.index_equivalent(stored, indexed, KG[0]))
        self.assertFalse(migration.index_equivalent(stored, indexed, LEGACY[0]))
        self.assertFalse(migration.equivalent(stored, indexed))


class BackupAndApply(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.directory = Path(directory) / "backup"
        self.live = {DEV: {k: metadata(k) for k in INCLUDED | EXCLUDED}, PROD: {}}
        self.live[DEV][MONITOR] = report()
        self.enterContext(patch.object(migration, "approved_scope", return_value=(INCLUDED, EXCLUDED)))
        self.discover = self.enterContext(patch.object(
            migration, "discover", side_effect=lambda origin: {key for key in self.live[origin] if key != LEGACY}
        ))
        self.enterContext(patch.object(migration, "inspect", side_effect=self.inspect))
        self.index = self.enterContext(patch.object(migration, "index_matches", side_effect=self.check_index))
        self.enterContext(patch.dict(os.environ, {"MOSS_KG_CATALOG_PROD": "offline-key"}, clear=True))
        self.save = self.enterContext(patch.object(migration, "save_entry", side_effect=self.store))

    def inspect(self, origin, key):
        graph = self.live[origin].get(key)
        path, raw_path = migration.paths(*key)
        if graph is None:
            if origin == PROD:
                payload = {"_embedded": {"items": []}, "_links": {"self": {"href": path}}}
                return reply(200, json.dumps(payload).encode(), migration.HAL), reply(404), None
            return reply(404), reply(404), None
        payload = graph.serialize(format="turtle", encoding="utf-8")
        direct = Graph() + graph
        entry = URIRef(origin + path)
        direct.add((entry, RDF.type, migration.MOSS.MetadataEntry))
        direct.add((entry, migration.MOSS.extends, URIRef(key[0])))
        direct.add((entry, migration.MOSS.instanceOf, URIRef(f"{origin}/modules/{key[1]}")))
        direct.add((entry, migration.MOSS.content, URIRef(origin + raw_path)))
        return reply(200, direct.serialize(format="turtle", encoding="utf-8")), reply(200, payload), graph

    def check_index(self, origin, key, graph, *, save_index=None):
        if graph is not None and save_index is not None:
            def term(value):
                binding = {"value": str(value), "type": "bnode" if isinstance(value, BNode) else "uri"}
                if isinstance(value, Literal):
                    binding["type"] = "literal"
                    if value.language:
                        binding["xml:lang"] = value.language
                    if value.datatype:
                        binding["datatype"] = str(value.datatype)
                return binding

            bindings = [dict(zip("spo", map(term, triple), strict=True)) for triple in graph]
            save_index(json.dumps({"results": {"bindings": bindings}}).encode())
        return True

    def store(self, resource, module, graph, *, endpoint):
        self.assertEqual(endpoint, PROD)
        self.live[PROD][resource, module] = graph

    def capture(self):
        def module_descriptor(_origin, path, _accept):
            data = {"id": path.rsplit("/", 1)[1], "language": "text/turtle"}
            return reply(200, json.dumps(data).encode(), migration.HAL)

        with patch.object(migration, "get", side_effect=module_descriptor):
            migration.capture(self.directory, REVISION)
        fingerprint, graphs, _ = migration.load_backup(self.directory)
        return fingerprint, graphs

    def test_backup_covers_both_origins_and_exclusions_without_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            fingerprint, graphs = self.capture()
            actions = migration.plan(graphs)
        self.assertEqual(len(fingerprint), 64)
        self.assertEqual(actions, {**dict.fromkeys(INCLUDED, "create"), **dict.fromkeys(EXCLUDED, "backup-only")})
        self.assertEqual(set(graphs["source"]), INCLUDED | EXCLUDED)
        self.assertTrue(all(graphs["destination"][key] is None for key in INCLUDED | EXCLUDED))
        manifest = json.loads((self.directory / "manifest.json").read_text())
        self.assertEqual(len(manifest["instances"]["source"]["files"]), 18)
        self.assertEqual(len(manifest["instances"]["destination"]["files"]), 13)
        observations = [row["observations"] for row in manifest["instances"]["source"]["entries"]
                        if (row["resource"], row["module"]) == MONITOR]
        self.assertEqual(observations, [{"Check": 1, "Skip": 1}])
        self.save.assert_not_called()

    def test_backup_seal_follows_evidence_and_directory_sync(self):
        order = Mock()
        with (
            patch.object(migration, "write_durable", wraps=migration.write_durable) as write,
            patch.object(migration, "sync_directory", wraps=migration.sync_directory) as sync,
        ):
            order.attach_mock(write, "write")
            order.attach_mock(sync, "sync")
            self.capture()
        steps = [(call[0], call.args[0]) for call in order.mock_calls]
        self.assertEqual(steps[0], ("sync", self.directory.parent))
        self.assertEqual(steps[-4:], [
            ("write", self.directory / "manifest.json"), ("sync", self.directory),
            ("write", self.directory / "manifest.sha256"), ("sync", self.directory),
        ])
        for side in ("source", "destination"):
            folder = self.directory / side
            writes = [i for i, (op, path) in enumerate(steps) if op == "write" and path.parent == folder]
            self.assertTrue(writes)
            self.assertLess(max(writes), steps.index(("sync", folder)))
            self.assertLess(steps.index(("sync", folder)), len(steps) - 4)

    def test_index_divergence_is_archived_but_blocks_writes(self):
        def divergent(origin, key, graph, *, save_index=None):
            self.check_index(origin, key, graph, save_index=save_index)
            return (origin, key) != (DEV, KG)

        self.index.side_effect = divergent
        fingerprint, _ = self.capture()
        _, _, differences = migration.load_backup(self.directory)
        self.assertEqual(differences, {"source": [KG], "destination": []})
        with self.assertRaisesRegex(ValueError, "Review the archived storage and SPARQL differences"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_not_called()

    def test_manifest_and_payload_checksums_fail_closed(self):
        self.capture()
        manifest = self.directory / "manifest.json"
        original = manifest.read_bytes()
        manifest.write_bytes(original + b"\n")
        with self.assertRaisesRegex(ValueError, "manifest checksum"):
            migration.load_backup(self.directory)
        manifest.write_bytes(original)
        (self.directory / "source" / "0001-raw.body").write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "payload checksum"):
            migration.load_backup(self.directory)
        self.save.assert_not_called()

    def test_backup_rejects_mismatched_entry_and_index_even_with_valid_checksums(self):
        self.capture()
        manifest_path = self.directory / "manifest.json"
        original = json.loads(manifest_path.read_bytes())
        for field, failure in (("entry_file", "entry identity"), ("index_file", "named graph disagree")):
            with self.subTest(field=field):
                manifest = json.loads(json.dumps(original))
                rows = manifest["instances"]["source"]["entries"]
                total = next(row for row in rows if row["resource"] == TOTAL[0])
                kg = next(row for row in rows if (row["resource"], row["module"]) == KG)
                kg[field] = total[field]
                payload = migration.json_bytes(manifest)
                manifest_path.write_bytes(payload)
                (self.directory / "manifest.sha256").write_text(f"{migration.digest(payload)}  manifest.json\n")
                with self.assertRaisesRegex(ValueError, failure):
                    migration.load_backup(self.directory)
        self.save.assert_not_called()

    def test_capture_does_not_seal_if_inventory_and_exact_entry_disagree(self):
        self.discover.side_effect = lambda origin: set() if origin == DEV else set(self.live[origin])
        with self.assertRaisesRegex(ValueError, "Inventory and exact entry disagree"):
            self.capture()
        self.assertFalse((self.directory / "manifest.sha256").exists())

    def test_apply_preserves_complete_graphs_and_replay_is_idempotent(self):
        fingerprint, _ = self.capture()
        migration.apply(self.directory, fingerprint)
        self.assertEqual(self.save.call_count, 3)
        self.assertEqual(set(self.live[PROD]), INCLUDED)
        for key in INCLUDED:
            self.assertTrue(isomorphic(self.live[DEV][key], self.live[PROD][key]))
        self.assertEqual(set(self.live[PROD][MONITOR].subjects()), set(report().subjects()))
        migration.apply(self.directory, fingerprint)
        self.assertEqual(self.save.call_count, 3)
        journal = [json.loads(line) for line in (self.directory / "journal.jsonl").read_text().splitlines()]
        self.assertEqual(sum(r["phase"] == "verified-created" for r in journal), 3)
        self.assertEqual(sum(r["phase"] == "save-started" for r in journal), 3)

    def test_lossy_serialization_blocks_writes(self):
        fingerprint, _ = self.capture()
        with patch.object(migration, "serializes_losslessly", return_value=False):
            with self.assertRaisesRegex(ValueError, "plan contains a conflict"):
                migration.apply(self.directory, fingerprint)
        self.save.assert_not_called()

    def test_conflicting_backed_up_production_entry_blocks_all_writes(self):
        self.live[PROD][KG] = Graph().parse(data="<urn:s> <urn:p> <urn:o> .", format="turtle")
        fingerprint, _ = self.capture()
        with self.assertRaisesRegex(ValueError, "plan contains a conflict"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_not_called()

    def test_observation_id_under_another_entry_blocks_apply(self):
        self.live[PROD][FIXTURE] = report()
        fingerprint, graphs = self.capture()
        self.assertEqual(migration.plan(graphs)[MONITOR], "observation-id-conflict")
        with self.assertRaisesRegex(ValueError, "plan contains a conflict"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_not_called()

    def test_production_conflict_after_capture_is_not_overwritten(self):
        fingerprint, _ = self.capture()
        first = sorted(INCLUDED)[0]
        self.live[PROD][first] = Graph().parse(data="<urn:s> <urn:p> <urn:o> .", format="turtle")
        with self.assertRaisesRegex(ValueError, "Production conflict"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_not_called()

    def test_entry_created_during_index_probe_is_not_overwritten(self):
        fingerprint, _ = self.capture()
        first = sorted(INCLUDED)[0]

        def appears_during_index_check(origin, key, graph):
            self.assertEqual((origin, key, graph), (PROD, first, None))
            self.live[PROD][first] = metadata(first)
            return True

        self.index.side_effect = appears_during_index_check
        with self.assertRaisesRegex(ValueError, "changed during preflight"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_not_called()

    def test_shared_journal_lock_blocks_second_writer(self):
        fingerprint, _ = self.capture()
        with (self.directory / "journal.jsonl").open("a") as journal:
            fcntl.flock(journal, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                migration.apply(self.directory, fingerprint)
        self.save.assert_not_called()

    def test_incomplete_journal_does_not_retry_writes(self):
        fingerprint, _ = self.capture()
        (self.directory / "journal.jsonl").write_text('{"phase": "save-started"')
        with self.assertRaisesRegex(ValueError, "Incomplete journal record"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_not_called()

    def test_lost_acknowledgement_reconciles_matching_readback_without_resave(self):
        fingerprint, _ = self.capture()
        first = sorted(INCLUDED)[0]

        def save_then_timeout(*args, **kwargs):
            self.store(*args, **kwargs)
            raise requests.Timeout("lost acknowledgement")

        self.save.side_effect = save_then_timeout
        with self.assertRaises(requests.Timeout):
            migration.apply(self.directory, fingerprint)
        self.assertIn(first, self.live[PROD])
        self.save.side_effect = self.store
        migration.apply(self.directory, fingerprint)
        self.assertEqual(self.save.call_count, 3)
        journal = [json.loads(line) for line in (self.directory / "journal.jsonl").read_text().splitlines()]
        self.assertEqual(journal[1]["phase"], "verified-after-uncertain-save")

    def test_resume_verifies_acknowledged_save_before_stopping_for_source_change(self):
        fingerprint, _ = self.capture()
        first = sorted(INCLUDED)[0]
        with patch.object(migration, "wait_for_index", side_effect=RuntimeError("poll interrupted")):
            with self.assertRaisesRegex(RuntimeError, "poll interrupted"):
                migration.apply(self.directory, fingerprint)
        self.live[DEV][first] = Graph().parse(data="<urn:new> <urn:statement> 1 .", format="turtle")
        with self.assertRaisesRegex(ValueError, "Development changed since backup"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_called_once()
        journal = [json.loads(line) for line in (self.directory / "journal.jsonl").read_text().splitlines()]
        self.assertEqual([row["phase"] for row in journal], ["save-started", "save-acknowledged", "verified-created"])

    def test_uncertain_save_with_entry_still_absent_is_not_retried(self):
        fingerprint, _ = self.capture()
        self.save.side_effect = requests.Timeout("unknown result")
        with self.assertRaises(requests.Timeout):
            migration.apply(self.directory, fingerprint)
        with self.assertRaisesRegex(ValueError, "do not retry"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_called_once()

    def test_acknowledged_save_with_wrong_readback_stops_remaining_writes(self):
        fingerprint, _ = self.capture()

        def incorrect_save(resource, module, graph, *, endpoint):
            self.live[endpoint][resource, module] = Graph().parse(
                data="<urn:wrong> <urn:statement> 1 .", format="turtle")
        self.save.side_effect = incorrect_save
        with self.assertRaisesRegex(ValueError, "Saved RDF did not match"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_called_once()
        journal = (self.directory / "journal.jsonl").read_text()
        self.assertIn("save-acknowledged", journal)
        self.assertNotIn("verified-created", journal)

    def test_new_unreviewed_entry_is_backed_up_and_blocks_apply(self):
        key = migration.CATALOG + "/new", "kg-metadata"
        self.live[DEV][key] = metadata(key)
        fingerprint, graphs = self.capture()
        self.assertIn(key, graphs["source"])
        self.assertEqual(migration.plan(graphs)[key], "unreviewed")
        with self.assertRaisesRegex(ValueError, "plan contains a conflict"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_not_called()

    def test_new_unreviewed_entry_after_capture_blocks_apply(self):
        fingerprint, _ = self.capture()
        key = migration.CATALOG + "/new", "kg-metadata"
        self.live[PROD][key] = metadata(key)
        with self.assertRaisesRegex(ValueError, "Unreviewed entries appeared"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_not_called()

    def test_backup_only_production_change_blocks_apply(self):
        fingerprint, _ = self.capture()
        self.live[PROD][FIXTURE] = report()
        with self.assertRaisesRegex(ValueError, "Backup-only production entry changed"):
            migration.apply(self.directory, fingerprint)
        self.save.assert_not_called()

    def test_source_change_after_capture_requires_reconciliation(self):
        fingerprint, graphs = self.capture()
        first = sorted(INCLUDED)[0]
        self.live[DEV][first] = Graph().parse(data="<urn:s> <urn:p> <urn:o> .", format="turtle")
        with self.assertRaisesRegex(ValueError, "Development changed"):
            migration.apply(self.directory, fingerprint)
        result = migration.delta(graphs, {"source": self.live[DEV], "destination": {}})
        self.assertEqual(result, [{"side": "source", "resource": first[0], "module": first[1],
                                   "change": "changed"}])
        self.save.assert_not_called()


class ReadContract(unittest.TestCase):
    def test_get_rejects_redirects_and_truncated_success(self):
        for result in (reply(302), reply(206), reply(200)):
            if result.status_code == 200:
                result.headers["X-SPARQL-MaxRows"] = "5000"
            with self.subTest(status=result.status_code), patch.object(requests, "get", return_value=result) as get:
                with self.assertRaisesRegex(ValueError, "Unexpected or incomplete"):
                    migration.get(PROD, "/g/content/test", "text/turtle")
                self.assertFalse(get.call_args.kwargs["allow_redirects"])
                self.assertNotIn("X-API-KEY", get.call_args.kwargs["headers"])

    def test_storage_inventory_disagrees_with_named_graph_scan(self):
        listing = {"_embedded": {"items": [{
            "type": "entry",
            "_links": {"self": {"href": migration.paths(*TOTAL)[0]}},
        }]}}
        with (
            patch.object(migration, "get", return_value=reply(200, json.dumps(listing).encode(), migration.HAL)),
            patch.object(migration, "select", side_effect=[[], [{"count": {"value": "0"}}]]),
        ):
            with self.assertRaisesRegex(ValueError, "Storage and SPARQL inventories differ"):
                migration.discover(PROD)

    def test_production_empty_hal_with_raw_content_is_not_absence(self):
        path, _ = migration.paths(*KG)
        payload = {"_embedded": {"items": []}, "_links": {"self": {"href": path}}}
        with patch.object(requests, "get", side_effect=[
            reply(200, json.dumps(payload).encode(), migration.HAL),
            reply(200, b"still exists"),
        ]):
            with self.assertRaisesRegex(ValueError, "Unexpected or incomplete"):
                migration.inspect(PROD, KG)

    def test_named_graph_match_alone_does_not_pass_without_default_graph(self):
        graph = metadata(KG)
        blank = {"type": "uri", "value": "_:" + "f" * 32}
        bindings = [
            {"s": {"type": "uri", "value": KG[0]}, "p": {"type": "uri", "value": "urn:statement"},
             "o": blank},
            {"s": blank, "p": {"type": "uri", "value": "urn:note"},
             "o": {"type": "literal", "value": "keep", "xml:lang": "en"}},
        ]
        raw = json.dumps({"results": {"bindings": bindings}}).encode()
        with patch.object(migration, "get", return_value=reply(200, raw, migration.RESULTS)), patch.object(
            migration, "ask", return_value=True
        ) as ask:
            self.assertFalse(migration.index_matches(PROD, KG, graph))
            self.assertIn("FILTER NOT EXISTS", ask.call_args.args[1])
            ask.return_value = False
            self.assertTrue(migration.index_matches(PROD, KG, graph))

    def test_index_allows_equivalent_typed_lexical_forms_without_changing_storage(self):
        with patch.object(rdflib, "NORMALIZE_LITERALS", False):
            a = migration.turtle(b'<urn:s> <urn:p> "2026-12-22T00:00:00Z"^^<http://www.w3.org/2001/XMLSchema#dateTime> .', KG[0])
            b = migration.turtle(b'<urn:s> <urn:p> "2026-12-22T00:00:00+00:00"^^<http://www.w3.org/2001/XMLSchema#dateTime> .', KG[0])
            self.assertFalse(migration.equivalent(a, b))
            self.assertTrue(migration.equivalent(migration.index_value_graph(a), migration.index_value_graph(b)))

    def test_scoped_plan_excludes_old_gnd_and_synthetic_fixture(self):
        included, excluded = migration.approved_scope()
        self.assertEqual(len(included), 100)
        self.assertEqual(excluded, {LEGACY, FIXTURE})
        self.assertIn((migration.CATALOG + "/gnd", "kg-metadata"), included)
        self.assertFalse(included & excluded)
