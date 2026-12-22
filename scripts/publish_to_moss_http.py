"""Merge the YAML-owned KG metadata into its existing MOSS entry."""
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.compare import isomorphic
from rdflib.namespace import DCTERMS, FOAF, RDF, VOID

from moss_entry import read_entry, save_entry
from moss_target import moss_origin

SCHEMA = Namespace("https://schema.org/")
GROUP = URIRef("https://dataid.dbpedia.org/databus#Group")
YAML_PROPERTIES = (FOAF.homepage, DCTERMS.subject, SCHEMA.keywords,
                   VOID.sparqlEndpoint)


PERSON_TERMS = {FOAF.name: Literal, FOAF.mbox: URIRef, FOAF.account: BNode}
ACCOUNT_TERMS = {FOAF.accountName: Literal, FOAF.accountServiceHomepage: URIRef}


def iri(value):
    parsed = urlsplit(value)
    if parsed.scheme in ("http", "https") and not parsed.hostname:
        raise ValueError("Expected an HTTP(S) IRI with a host")
    if not parsed.scheme or re.search(r'[\s\x00-\x1f<>"{}|^\x60\\]', value):
        raise ValueError("Expected an absolute IRI without whitespace or Turtle delimiters")
    return URIRef(value)


def yaml_graph(subject, data):
    graph = Graph()
    graph.add((subject, RDF.type, GROUP))
    if data.get("homepage"):
        graph.add((subject, FOAF.homepage, iri(data["homepage"])))
    for field, predicate in (("domains", DCTERMS.subject), ("keywords", SCHEMA.keywords)):
        for value in data.get(field) or []:
            graph.add((subject, predicate, Literal(str(value))))
    endpoints = data.get("sparql") or []
    if endpoints and endpoints[0].get("url"):
        graph.add((subject, VOID.sparqlEndpoint, iri(endpoints[0]["url"])))
    for maintainer in data.get("maintainers") or []:
        person = BNode()
        graph.add((subject, SCHEMA.maintainer, person))
        graph.add((person, RDF.type, FOAF.Person))
        if maintainer.get("name"):
            graph.add((person, FOAF.name, Literal(str(maintainer["name"]))))
        if maintainer.get("contact"):
            graph.add((person, FOAF.mbox, iri("mailto:" + maintainer["contact"])))
        if maintainer.get("github"):
            account = BNode()
            graph.add((person, FOAF.account, account))
            graph.add((account, RDF.type, FOAF.OnlineAccount))
            graph.add((account, FOAF.accountName, Literal(str(maintainer["github"]))))
            graph.add((account, FOAF.accountServiceHomepage, URIRef("https://github.com/")))
    return graph


def private_node(graph, node, parent, edge, node_type, properties):
    """Only reclaim private blank nodes with the recognized outgoing shape."""
    return (isinstance(node, BNode)
            and set(graph.subject_predicates(node)) == {(parent, edge)}
            and set(graph.objects(node, RDF.type)) == {node_type}
            and all(predicate in properties and isinstance(value, properties[predicate])
                    for predicate, value in graph.predicate_objects(node) if predicate != RDF.type))


def maintainer_fields(graph, subject, person):
    """Project only the YAML fields, so unchanged annotated people keep their identity."""
    fields = Graph()
    fields.add((subject, SCHEMA.maintainer, person))
    nodes = [(person, FOAF.Person, PERSON_TERMS)]
    nodes.extend((account, FOAF.OnlineAccount, ACCOUNT_TERMS)
                 for account in graph.objects(person, FOAF.account))
    for node, node_type, predicates in nodes:
        if (node, RDF.type, node_type) in graph:
            fields.add((node, RDF.type, node_type))
        for predicate in predicates:
            for triple in graph.triples((node, predicate, None)):
                fields.add(triple)
    return fields


def merged_graph(existing, subject, data):
    desired = yaml_graph(subject, data)
    pending = [maintainer_fields(desired, subject, person)
               for person in desired.objects(subject, SCHEMA.maintainer)]
    result = existing + Graph()
    for person in existing.objects(subject, SCHEMA.maintainer):
        fields = maintainer_fields(existing, subject, person)
        match = next((candidate for candidate in pending if isomorphic(fields, candidate)), None)
        if match is not None:
            pending.remove(match)
            desired -= match
            continue
        result.remove((subject, SCHEMA.maintainer, person))
        if not private_node(existing, person, subject, SCHEMA.maintainer, FOAF.Person,
                            PERSON_TERMS):
            continue
        for account in existing.objects(person, FOAF.account):
            if private_node(existing, account, person, FOAF.account, FOAF.OnlineAccount,
                            ACCOUNT_TERMS):
                result.remove((account, None, None))
        result.remove((person, None, None))
    for predicate in YAML_PROPERTIES:
        result.remove((subject, predicate, None))
    result += desired
    return result


def publish(path):
    endpoint = moss_origin()
    with path.open(encoding="utf-8") as source:
        data = yaml.safe_load(source)
    if not data.get("moss-publish"):
        print(f"Skipping {path}: moss-publish is false")
        return
    parts = [data[key] for key in ("databus-account", "id")]
    if any(not part or part in (".", "..") or re.search(r"[/#?]", part) for part in parts):
        raise ValueError("Expected a Databus account and KG identifier")
    resource = str(iri("https://databus.dbpedia.org/" + "/".join(parts)))
    existing = read_entry(resource, "kg-metadata", allow_missing=True, endpoint=endpoint)
    updated = merged_graph(existing, URIRef(resource), data)
    if not isomorphic(existing, updated):
        save_entry(resource, "kg-metadata", updated, endpoint=endpoint)
    data["moss-publish"] = False
    with path.open("w", encoding="utf-8") as target:
        yaml.safe_dump(data, target, sort_keys=False, allow_unicode=True)
    print(f"Published metadata for {resource}")


if __name__ == "__main__":
    publish(Path(sys.argv[1]))
