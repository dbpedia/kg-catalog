import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import Mock, patch

import requests
import yaml
from rdflib import BNode, Graph, Literal, URIRef
from rdflib.compare import isomorphic
from rdflib.namespace import DCTERMS, FOAF, RDF, VOID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import moss_entry as moss
import publish_to_moss_http as publisher
import update_kg_sizes as sizes
import update_kg_update_frequency as frequency

KG = sizes.CATALOG + "/example"
SUBJECT = URIRef(KG)
NOTE = URIRef("urn:external:annotation")
SCHEMA = publisher.SCHEMA


class RdfOwnership(unittest.TestCase):
    def test_replace_owned_values_and_remove_private_subtrees(self):
        old = {"homepage": "https://old.example", "domains": ["old"], "keywords": ["old"],
               "sparql": [{"url": "https://old.example/query"}],
               "maintainers": [{"name": "Before", "github": "old"}]}
        existing = publisher.yaml_graph(SUBJECT, old)
        person = existing.value(SUBJECT, SCHEMA.maintainer)
        account = existing.value(person, FOAF.account)
        foreign = BNode()
        external = Graph()
        external.add((SUBJECT, RDF.type, URIRef("urn:other-type")))
        external.add((SUBJECT, moss.BYTE_SIZE, Literal("123")))
        external.add((SUBJECT, moss.MOSS.updatesLast180Days, Literal(4)))
        external.add((SUBJECT, NOTE, foreign))
        external.add((foreign, DCTERMS.description, Literal("External\n説明")))
        existing += external
        text = '“Žluťoučký” \\ "text"\nsecond line . <urn:x> <urn:y> "size" .'
        data = {"keywords": [text], "homepage": "https://example.org/café",
                "maintainers": [{"name": text, "contact": "user@example.org"}],
                "description": "Databus description\n別の行", "last-version-size": 42}
        updated = publisher.merged_graph(existing, SUBJECT, data)
        expected = publisher.yaml_graph(SUBJECT, data) + external
        self.assertTrue(isomorphic(updated, expected))
        self.assertFalse(list(updated.triples((person, None, None))))
        self.assertFalse(list(updated.triples((account, None, None))))
        self.assertEqual(list(updated.objects(SUBJECT, SCHEMA.keywords)), [Literal(text)])
        self.assertEqual(list(updated.objects(SUBJECT, FOAF.homepage)), [URIRef(data["homepage"])])
        self.assertFalse(list(updated.objects(SUBJECT, VOID.sparqlEndpoint)))
        wire = Graph().parse(data=updated.serialize(format="turtle"), format="turtle")
        self.assertTrue(isomorphic(updated, wire))
        self.assertTrue(isomorphic(publisher.merged_graph(updated, SUBJECT, {}), external +
                                  publisher.yaml_graph(SUBJECT, {})))

    def test_invalid_iri_cannot_introduce_statements(self):
        with self.assertRaises(ValueError):
            publisher.yaml_graph(SUBJECT, {"homepage": 'https://example.org/> . <urn:other>'})

    def test_ambiguous_or_shared_nodes_are_retained(self):
        data = {"maintainers": [{"name": "Annotated", "github": "kept"},
                                {"name": "Shared"}, {"name": "Private", "github": "shared-account"}]}
        existing = publisher.yaml_graph(SUBJECT, data)
        people = {str(existing.value(p, FOAF.name)): p for p in existing.objects(SUBJECT, SCHEMA.maintainer)}
        existing.add((people["Annotated"], NOTE, Literal("external data")))
        existing.add((URIRef("urn:other"), NOTE, people["Shared"]))
        account = existing.value(people["Private"], FOAF.account)
        existing.add((URIRef("urn:other"), NOTE, account))
        self.assertTrue(isomorphic(existing, publisher.merged_graph(existing, SUBJECT, data)))
        updated = publisher.merged_graph(existing, SUBJECT, {"maintainers": [data["maintainers"][0]]})
        self.assertEqual(list(updated.objects(SUBJECT, SCHEMA.maintainer)), [people["Annotated"]])
        self.assertIn((people["Annotated"], NOTE, Literal("external data")), updated)
        self.assertIn((people["Shared"], FOAF.name, Literal("Shared")), updated)
        self.assertIn((account, FOAF.accountName, Literal("shared-account")), updated)
        self.assertFalse(list(updated.triples((people["Private"], None, None))))

    def test_yaml_flag_survives_failed_save_and_identical_retry_skips_write(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "metadata.yaml"
            data = {"databus-account": "knowledge-graph-catalog", "id": "example",
                    "moss-publish": True, "maintainers": [{"name": "Someone"}]}
            path.write_text(yaml.safe_dump(data))
            with patch.object(publisher, "read_entry", return_value=Graph()), patch.object(
                    publisher, "save_entry", side_effect=ValueError("Unconfirmed save")):
                with self.assertRaises(ValueError):
                    publisher.publish(path)
            self.assertTrue(yaml.safe_load(path.read_text())["moss-publish"])
            already_saved = publisher.yaml_graph(SUBJECT, data)
            with patch.object(publisher, "read_entry", return_value=already_saved), patch.object(
                    publisher, "save_entry") as save, redirect_stdout(io.StringIO()):
                publisher.publish(path)
                save.assert_not_called()
            self.assertFalse(yaml.safe_load(path.read_text())["moss-publish"])

    def test_frequency_updates_only_owned_value_and_skips_equal_graph(self):
        graph = publisher.yaml_graph(SUBJECT, {"keywords": ["keep"]})
        graph.add((SUBJECT, moss.BYTE_SIZE, Literal("123")))
        graph.add((SUBJECT, NOTE, Literal("unrelated")))
        expected = graph + Graph()
        graph.add((SUBJECT, moss.MOSS.updatesLast180Days, Literal(1)))
        with patch.object(frequency, "read_entry", return_value=graph), patch.object(frequency, "save_entry") as save:
            frequency.publish_frequency(KG, 3)
            frequency.publish_frequency(KG, 3)
            save.assert_called_once()
        value = graph.value(SUBJECT, moss.MOSS.updatesLast180Days)
        self.assertEqual(value.toPython(), 3)
        graph.remove((SUBJECT, moss.MOSS.updatesLast180Days, value))
        self.assertTrue(isomorphic(graph, expected))


class SaveContract(unittest.TestCase):
    def test_confirmed_save_and_unexpected_replies(self):
        path = "databus.dbpedia.org/knowledge-graph-catalog/example/kg-metadata.ttl"
        ok = {"message": "Success", "path": path}
        cases = [(200, "application/json; charset=utf-8", ok, True),
                 (302, "application/json", ok, False), (201, "application/json", ok, False),
                 (200, "text/html", ok, False), (200, "application/json", [], False),
                 (200, "application/json", ValueError("invalid json"), False),
                 (200, "application/json", dict(ok, message="Failed"), False),
                 (200, "application/json", dict(ok, path=path.replace("example", "other")), False),
                 (200, "application/json", dict(ok, path=path.replace("kg-metadata", "other")), False)]
        for status, mime, body, valid in cases:
            with self.subTest(status=status, body=body):
                response = Mock(status_code=status, headers={"Content-Type": mime})
                if isinstance(body, Exception):
                    response.json.side_effect = body
                else:
                    response.json.return_value = body
                with patch.dict(os.environ, MOSS_KG_CATALOG="mock-key"), patch.object(requests, "post", return_value=response) as post:
                    if valid:
                        moss.save_entry(KG, "kg-metadata", Graph())
                    else:
                        with self.assertRaises((ValueError, requests.HTTPError)):
                            moss.save_entry(KG, "kg-metadata", Graph())
                    self.assertFalse(post.call_args[1]["allow_redirects"])
                    self.assertEqual(post.call_args[1]["headers"]["X-API-KEY"], "mock-key")

    def test_transport_errors_do_not_echo_header(self):
        with patch.dict(os.environ, MOSS_KG_CATALOG="mock-key"), patch.object(
                requests, "post", side_effect=requests.exceptions.InvalidHeader("mock-key")):
            with self.assertRaises(RuntimeError) as caught:
                moss.save_entry(KG, "kg-metadata", Graph())
            self.assertNotIn("mock-key", str(caught.exception))

    def test_generated_envelope_is_removed_without_losing_other_annotations(self):
        url = moss.ENDPOINT + "/entries/" + KG.split("://")[1] + "/kg-metadata"
        entry = URIRef(url)
        graph = Graph()
        graph.add((entry, RDF.type, moss.MOSS.MetadataEntry))
        graph.add((entry, moss.MOSS.extends, SUBJECT))
        graph.add((entry, NOTE, Literal("keep")))
        graph.add((entry, RDF.type, URIRef("urn:other-type")))
        response = Mock(status_code=200, history=[], content=graph.serialize(format="turtle", encoding="utf-8"))
        with patch.object(requests, "get", return_value=response):
            preserved = moss.read_entry(KG, "kg-metadata")
        self.assertEqual(set(preserved), {(entry, NOTE, Literal("keep")),
                                          (entry, RDF.type, URIRef("urn:other-type"))})


class PublicationRecovery(unittest.TestCase):
    def test_complete_queries_change_known_total_to_unknown(self):
        databus = Graph().parse(format="turtle", data=sizes.PREFIXES + f"""
          <{KG}> a db:Group ; db:account <{sizes.CATALOG}> .
          <{KG}/core/1> a db:Version ; db:account <{sizes.CATALOG}> ; db:group <{KG}> ;
              db:artifact <{KG}/core> ; dct:hasVersion "1" ; dcat:distribution <urn:file> .
          <urn:file> dcat:byteSize 12 .
        """)
        store = {KG: publisher.yaml_graph(SUBJECT, {})}

        def query(url, params, timeout):
            result = databus.query(params["query"])
            return Mock(status_code=200, headers={}, json=lambda: json.loads(result.serialize(format="json")))

        def read(resource, module, allow_missing, *, endpoint):
            self.assertEqual(endpoint, moss.ENDPOINT)
            return store.get(resource, Graph()) + Graph()

        def save(resource, module, graph, *, endpoint):
            self.assertEqual(endpoint, moss.ENDPOINT)
            store[resource] = graph + Graph()

        with patch.object(requests, "get", side_effect=query), patch.object(
                sizes, "read_entry", side_effect=read), patch.object(
                sizes, "save_entry", side_effect=save) as writes, redirect_stdout(io.StringIO()):
            sizes.run(False)
            self.assertEqual(store[sizes.CATALOG].value(URIRef(sizes.CATALOG), moss.BYTE_SIZE), Literal("12"))
            databus.remove((URIRef("urn:file"), moss.BYTE_SIZE, None))
            sizes.run(False)
            self.assertEqual(len(store[sizes.CATALOG]), 0)
            self.assertEqual(list(store[KG]), [(SUBJECT, RDF.type, publisher.GROUP)])
            sizes.run(False)
            self.assertEqual(writes.call_count, 4)

    def test_resume_partial_publications_and_clear_unknown_total(self):
        second = KG + "-two"
        for failure in [second, sizes.CATALOG]:
            with self.subTest(failed_resource=failure):
                store = {}
                writes = []
                for resource in [KG, second, sizes.CATALOG]:
                    store[resource] = Graph()
                    store[resource].add((URIRef(resource), moss.BYTE_SIZE, Literal("1")))

                def read(resource, module, allow_missing, *, endpoint):
                    self.assertEqual(endpoint, moss.ENDPOINT)
                    return store[resource] + Graph()

                def save(resource, module, graph, *, endpoint):
                    self.assertEqual(endpoint, moss.ENDPOINT)
                    writes.append(resource)
                    if resource == failure and writes.count(failure) == 1:
                        raise requests.HTTPError("save failed")
                    store[resource] = graph + Graph()

                with patch.object(sizes, "read_entry", side_effect=read), patch.object(sizes, "save_entry", side_effect=save), redirect_stdout(io.StringIO()):
                    with patch.object(sizes, "compute", return_value={KG: {"a": 3}, second: {"b": 4}}):
                        with self.assertRaises(requests.HTTPError):
                            sizes.run(False)
                        self.assertEqual(store[sizes.CATALOG].value(URIRef(sizes.CATALOG), moss.BYTE_SIZE), Literal("1"))
                        before_retry = len(writes)
                        sizes.run(False)
                        self.assertEqual(writes[before_retry:], [second, sizes.CATALOG] if failure == second else [sizes.CATALOG])
                        self.assertEqual(store[sizes.CATALOG].value(URIRef(sizes.CATALOG), moss.BYTE_SIZE), Literal("7"))
                        completed = len(writes)
                        sizes.run(False)
                        self.assertEqual(len(writes), completed)
                    with patch.object(sizes, "compute", return_value={KG: {"a": None}, second: {"b": None}}):
                        sizes.run(False)
                        self.assertEqual(writes[completed:], [KG, second, sizes.CATALOG])
                        self.assertFalse(len(store[sizes.CATALOG]))
                        sizes.run(False)
                        self.assertEqual(len(writes), completed + 3)
