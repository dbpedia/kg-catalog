"""Verify or remove the three final synthetic graphs from the Stage B run."""

import argparse
import os
import time

import requests
from rdflib import Graph, URIRef
from rdflib.compare import isomorphic
from rdflib.namespace import DCTERMS, RDF

from moss_entry import MOSS, PRODUCTION_ENDPOINT, media_type, read_entry
from test_production_moss import (
    KG, KG_MODULE, MODULE, MONITOR, TARGETS, TOTAL,
    absence_queries, check_module, get, kg_revisions, load_fixtures, raw_path, wait_for_index,
)


def entry_path(resource, module):
    return f"/entries/{resource.removeprefix('https://')}/{module}"


def expected_entries():
    fixtures = load_fixtures()
    return {
        (KG, KG_MODULE): kg_revisions(fixtures["kg"])[-1],
        (TOTAL, "kg-catalog-metadata"): fixtures["total"],
        (MONITOR, MODULE): fixtures["access"] + fixtures["integrity"],
    }


def read_turtle(path):
    response = get(path, "text/turtle")
    if media_type(response) != "text/turtle":
        raise ValueError(f"Expected Turtle at {path}")
    return Graph().parse(data=response.content, format="turtle")


def verify_entry(resource, module, expected):
    path = entry_path(resource, module)
    content = raw_path(resource, module)
    entry = URIRef(PRODUCTION_ENDPOINT + path)
    graph = read_turtle(path)
    # MOSS uses the entry header's resource and module to decide which content to delete.
    identity = {
        MOSS.extends: URIRef(resource),
        MOSS.instanceOf: URIRef(f"{PRODUCTION_ENDPOINT}/modules/{module}"),
        MOSS.content: URIRef(PRODUCTION_ENDPOINT + content),
    }
    if set(graph.subjects(RDF.type, MOSS.MetadataEntry)) != {entry} or any(
        set(graph.objects(entry, predicate)) != {value} for predicate, value in identity.items()
    ):
        raise ValueError(f"Unexpected MOSS entry identity at {path}")

    graph.remove((entry, RDF.type, MOSS.MetadataEntry))
    for predicate in (*identity, DCTERMS.created, DCTERMS.modified):
        graph.remove((entry, predicate, None))
    if not isomorphic(graph, expected) or not isomorphic(read_turtle(content), expected):
        raise ValueError(f"Unexpected Stage B RDF at {path}")


def cleanup(*, delete=False):
    entries = expected_entries()
    if entries.keys() != set(TARGETS):
        raise ValueError("Cleanup targets differ from the approved Stage B entries")
    if delete and not os.environ.get("MOSS_KG_CATALOG_PROD"):
        raise ValueError("The approved Actions step must supply the production MOSS credential")

    # Check every target before the first deletion. Refuse partial or unknown runs.
    for (resource, module), expected in entries.items():
        check_module(module)
        verify_entry(resource, module, expected)
        print(f"Verified identity and exact Turtle: {entry_path(resource, module)}", flush=True)

    if not delete:
        print("Dry run passed. No deletion was attempted.", flush=True)
        return

    for (resource, module), expected in entries.items():
        verify_entry(resource, module, expected)
        path = entry_path(resource, module)
        print(f"Deleting {path}", flush=True)
        try:
            response = requests.delete(
                PRODUCTION_ENDPOINT + path,
                headers={"X-API-KEY": os.environ["MOSS_KG_CATALOG_PROD"]},
                timeout=60, allow_redirects=False,
            )
        except requests.RequestException:
            raise RuntimeError(f"Unconfirmed DELETE for {path}. Inspect before any retry.") from None
        if response.status_code != 204:
            raise ValueError(f"DELETE returned HTTP {response.status_code} for {path}. Inspect before any retry.")
        started = time.monotonic()
        read_entry(resource, module, require_absent=True, endpoint=PRODUCTION_ENDPOINT)
        wait_for_index(absence_queries(resource, module), present=False, started=started)
        print(f"HTTP 204 and storage and SPARQL removal verified: {path}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--delete", action="store_true", help="Delete only after all three exact graphs match")
    args = parser.parse_args()
    cleanup(delete=args.delete)


if __name__ == "__main__":
    main()
