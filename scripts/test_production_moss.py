"""Issue #149 Stage B. Validate fixtures offline unless a live mode is selected."""

import argparse
import json
import os
from pathlib import Path
import time

import requests
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.compare import isomorphic
from rdflib.namespace import RDF, XSD

from fetch_moss_catalog import QUERY as DISCOVER
from moss_entry import BYTE_SIZE, MOSS, PRODUCTION_ENDPOINT, media_type, read_entry, save_entry
from publish_distribution_observations import MODULE, MON, publish_report, reports_by_group
from publish_to_moss_http import merged_graph
from update_kg_sizes import CATALOG

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "moss-stage-b"
KG = "https://databus.dbpedia.org/kg-catalog-api-test/issue-149-stage-b-kg"
KG_MODULE = "kg-metadata"
TOTAL = "https://databus.dbpedia.org/kg-catalog-api-test/issue-149-stage-b-total"
MONITOR = CATALOG + "/issue-149-stage-b-monitor"
TARGETS = ((KG, KG_MODULE), (TOTAL, "kg-catalog-metadata"), (MONITOR, MODULE))
SCHEMA = Namespace("https://schema.org/")
RESULTS_JSON = "application/sparql-results+json"
OLD_KEYWORD = (URIRef(KG), SCHEMA.keywords, Literal("issue-149-stage-b-v1"))
FILES = ("kg", "total", "access", "integrity")


def load_fixtures():
    graphs = {name: Graph().parse(FIXTURES / f"{name}.ttl", format="turtle") for name in FILES}
    for name in ("access", "integrity"):
        if set(reports_by_group(graphs[name])) != {MONITOR}:
            raise ValueError(f"{name} must describe only the approved monitoring resource")
    for name, resource in (("kg", KG), ("total", TOTAL)):
        if set(graphs[name].subjects()) != {URIRef(resource)}:
            raise ValueError(f"{name} must describe only the approved resource")
    return graphs


def get(path, accept, *, params=None, timeout=30):
    response = requests.get(
        PRODUCTION_ENDPOINT + path, params=params,
        headers={"Accept": accept, "Cache-Control": "no-cache"},
        timeout=timeout, allow_redirects=False,
    )
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError(f"Unexpected MOSS response for {path}: HTTP {response.status_code}")
    return response


def sparql(query, *, timeout=30):
    response = get("/sparql", RESULTS_JSON, params={
        "query": query, "format": RESULTS_JSON, "timeout": "0",
    }, timeout=timeout)
    if (media_type(response) != RESULTS_JSON
            or response.headers.get("X-SQL-State") or response.headers.get("X-SPARQL-MaxRows")):
        raise ValueError("MOSS returned invalid or incomplete SPARQL results")
    return response.json()


def catalog_snapshot():
    groups = {row["s"]["value"] for row in sparql(DISCOVER)["results"]["bindings"]}
    sizes = {row["bytes"]["value"] for row in sparql(
        f"SELECT DISTINCT ?bytes WHERE {{ <{CATALOG}> <{BYTE_SIZE}> ?bytes }}"
    )["results"]["bindings"]}
    if {KG, TOTAL, MONITOR} & groups:
        raise ValueError("A synthetic resource appears in catalog discovery")
    return groups, sizes


def raw_path(resource, module):
    return f"/g/content/{resource.split('://', 1)[1]}/{module}.ttl"


def verify_readback(resource, module, expected):
    direct = read_entry(resource, module, endpoint=PRODUCTION_ENDPOINT)
    response = get(raw_path(resource, module), "text/turtle")
    if media_type(response) != "text/turtle":
        raise ValueError("Raw content did not return Turtle")
    raw = Graph().parse(data=response.content, format="turtle")
    if not isomorphic(direct, expected) or not isomorphic(raw, expected):
        raise ValueError(f"Unexpected direct or raw graph for {resource} in {module}")


def revision_queries(resource, module, expected, removed=()):
    triples = "\n".join(f"{s.n3()} {p.n3()} {o.n3()} ." for s, p, o in sorted(expected))
    for s, p, o in removed:
        triples += f"\nFILTER NOT EXISTS {{ {s.n3()} {p.n3()} {o.n3()} }}"
    graph = PRODUCTION_ENDPOINT + raw_path(resource, module)
    return [f"ASK {{ GRAPH <{graph}> {{ {triples} }} }}", f"ASK {{ {triples} }}"]


def wait_for_index(queries, *, present, started):
    deadline = started + 300
    expected_state = "present" if present else "absent"
    while time.monotonic() < deadline:
        for query in queries:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            answer = sparql(query, timeout=min(remaining, 30)).get("boolean")
            if type(answer) is not bool:
                raise ValueError("MOSS did not return a boolean SPARQL result")
            if answer is not present:
                break
        else:
            print(f"Verified SPARQL data {expected_state} after {time.monotonic() - started:.1f}s", flush=True)
            return
        time.sleep(max(0, min(10, deadline - time.monotonic())))
    raise ValueError(f"SPARQL data was not confirmed {expected_state} within 300 seconds")


def absence_queries(resource, module):
    graph = PRODUCTION_ENDPOINT + raw_path(resource, module)
    checks = [
        f"ASK {{ GRAPH <{graph}> {{ ?s ?p ?o }} }}",
        f"ASK {{ {{ <{resource}> ?p ?o }} UNION {{ ?s <{MON.group}> <{resource}> }} }}",
    ]
    if module == MODULE:
        for report in ("access", "integrity"):
            graph = Graph().parse(FIXTURES / f"{report}.ttl", format="turtle")
            for observation in set(graph.subjects()):
                checks.append(f"ASK {{ {{ {observation.n3()} ?p ?o }} UNION "
                              f"{{ GRAPH ?g {{ {observation.n3()} ?p ?o }} }} }}")
    return checks


def check_absent(resource, module):
    read_entry(resource, module, require_absent=True, endpoint=PRODUCTION_ENDPOINT)
    if any(sparql(query).get("boolean") is not False for query in absence_queries(resource, module)):
        raise ValueError(f"Indexed data already exists: {resource} in {module}")


def check_module(module):
    descriptor = get(f"/modules/{module}", "application/hal+json").json()
    if descriptor.get("id") != module or descriptor.get("language") != "text/turtle":
        raise ValueError(f"Unexpected module descriptor: {module}")


def verify_saved(resource, module, expected, started, removed=()):
    verify_readback(resource, module, expected)
    wait_for_index(revision_queries(resource, module, expected, removed), present=True, started=started)


def save_and_verify(resource, module, expected, removed=()):
    if (resource, module) not in TARGETS:
        raise ValueError("Save target is outside the canary")
    print(f"Saving {resource} in {module}", flush=True)
    save_entry(resource, module, expected, endpoint=PRODUCTION_ENDPOINT)
    verify_saved(resource, module, expected, time.monotonic(), removed)


def kg_revisions(initial):
    subject = URIRef(KG)
    metadata = merged_graph(initial, subject, {"keywords": ["issue-149-stage-b-v2"]})
    size = Graph() + metadata
    size.set((subject, BYTE_SIZE, Literal("4096")))
    frequency = Graph() + size
    frequency.set((subject, MOSS.updatesLast180Days, Literal(2, datatype=XSD.integer)))
    return metadata, size, frequency


def run_lifecycle(expected):
    check_module(KG_MODULE)
    check_absent(KG, KG_MODULE)
    save_and_verify(KG, KG_MODULE, expected)

    # Delete only after this run's acknowledged save and a second matching
    # read of both stored representations. Never delete on an error path.
    verify_readback(KG, KG_MODULE, expected)
    print(f"Deleting {KG} in {KG_MODULE}", flush=True)
    try:
        response = requests.delete(
            f"{PRODUCTION_ENDPOINT}/entries/{KG.split('://', 1)[1]}/{KG_MODULE}",
            headers={"X-API-KEY": os.environ["MOSS_KG_CATALOG_PROD"]},
            timeout=60, allow_redirects=False,
        )
    except requests.RequestException:
        raise RuntimeError("MOSS lifecycle delete request failed. Inspect the entry before any retry.") from None
    if response.status_code != 204:
        raise ValueError(f"MOSS lifecycle delete returned HTTP {response.status_code}. Inspect before any retry.")

    started = time.monotonic()
    read_entry(KG, KG_MODULE, require_absent=True, endpoint=PRODUCTION_ENDPOINT)
    wait_for_index(absence_queries(KG, KG_MODULE), present=False, started=started)
    print("Production API lifecycle passed: entry and indexed data removed.", flush=True)


def run_canary(graphs):
    for resource, module in TARGETS:
        check_module(module)
        check_absent(resource, module)
    before = catalog_snapshot()

    check_absent(KG, "kg-metadata")
    save_and_verify(KG, "kg-metadata", graphs["kg"])
    previous = graphs["kg"]
    for revision in kg_revisions(previous):
        verify_readback(KG, "kg-metadata", previous)
        save_and_verify(KG, "kg-metadata", revision, (OLD_KEYWORD,))
        previous = revision

    check_absent(TOTAL, "kg-catalog-metadata")
    save_and_verify(TOTAL, "kg-catalog-metadata", graphs["total"])

    check_absent(MONITOR, MODULE)
    expected = Graph()
    for report in ("access", "integrity"):
        if report == "integrity" and not isomorphic(
            read_entry(MONITOR, MODULE, endpoint=PRODUCTION_ENDPOINT), expected
        ):
            raise ValueError("Monitoring graph changed since the previous canary save")
        print(f"Saving {MONITOR} report {report}", flush=True)
        result = publish_report(FIXTURES / f"{report}.ttl", endpoint=PRODUCTION_ENDPOINT, dry_run=False,
                                expected_entries={MONITOR: expected})
        if result != {MONITOR: 1}:
            raise ValueError("Expected one new monitoring observation")
        expected += graphs[report]
        verify_saved(MONITOR, MODULE, expected, time.monotonic())
    if not isomorphic(read_entry(MONITOR, MODULE, endpoint=PRODUCTION_ENDPOINT), expected):
        raise ValueError("Monitoring graph changed before replay")
    result = publish_report(FIXTURES / "integrity.ttl", endpoint=PRODUCTION_ENDPOINT, dry_run=False,
                                expected_entries={MONITOR: expected})
    if result != {MONITOR: 0}:
        raise ValueError("Monitoring replay unexpectedly added an observation")
    verify_readback(MONITOR, MODULE, expected)

    if catalog_snapshot() != before:
        raise ValueError("Catalog discovery or published total changed during the canary")
    print("B1–B6 server checks passed. Browser verification and authorized cleanup remain.", flush=True)


def browser_queries(graphs):
    # These are SELECT requests suitable for the public origin's browser client.
    # The monitoring batch mirrors the current registration join and completion marker.
    group = URIRef(MONITOR)
    access = next(graphs["access"].subjects(RDF.type, MON.Check))
    graph = graphs["access"]
    identity = " ; ".join(
        f"{predicate.n3()} {graph.value(access, predicate).n3()}"
        for predicate in (MON.group, MON.version, MON.distribution, MON.file, MON.sourceUrl)
    )
    subqueries = []
    for view, kind in (("access", MON.access), ("integrity", MON.integrity), ("comparison", MON.integrity)):
        completed = f"FILTER (?outcome IN ({MON.match.n3()}, {MON.mismatch.n3()}))" if view == "comparison" else ""
        subqueries.append(f"""{{
          SELECT (0 AS ?index) ("{view}" AS ?view) ?observation ?checkedAt ?outcome WHERE {{
            ?observation a {MON.Check.n3()} ; {identity} ;
                {MON.checkType.n3()} {kind.n3()} ;
                {MON.checkedAt.n3()} ?checkedAt ; {MON.outcome.n3()} ?outcome .
            FILTER NOT EXISTS {{ ?observation {MON.publishedSha256.n3()} ?recorded }}
            {completed}
          }} ORDER BY DESC(?checkedAt) DESC(STR(?observation)) LIMIT 1
        }}""")
    inventory = f"""SELECT DISTINCT ?distribution ?complete WHERE {{
      {{ ?observation a {MON.Check.n3()} ; {MON.group.n3()} {group.n3()} ;
             {MON.distribution.n3()} ?distribution . }}
      UNION {{ BIND(1 AS ?complete) }}
    }} ORDER BY ASC(BOUND(?complete))"""
    observations = f"""SELECT DISTINCT ?index ?view ?observation ?checkedAt ?outcome ?complete WHERE {{
      {{ {" UNION ".join(subqueries)} }} UNION {{ BIND(1 AS ?complete) }}
    }} ORDER BY ASC(BOUND(?complete))"""
    return {
        "kg": f"SELECT ?size ?frequency ?keyword WHERE {{ <{KG}> <{BYTE_SIZE}> ?size ; "
              f"<{MOSS.updatesLast180Days}> ?frequency ; <{SCHEMA.keywords}> ?keyword }}",
        "total": f"SELECT ?bytes WHERE {{ <{TOTAL}> <{BYTE_SIZE}> ?bytes }}",
        "monitoringInventory": inventory,
        "monitoring": observations,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--publish", action="store_true", help="Run the authorized production canary")
    mode.add_argument("--lifecycle", action="store_true", help="Run the authorized single-entry API lifecycle test")
    mode.add_argument("--browser-queries", action="store_true", help="Print browser verification queries offline")
    args = parser.parse_args()
    graphs = load_fixtures()
    if args.browser_queries:
        print(json.dumps(browser_queries(graphs), indent=2))
    elif args.publish or args.lifecycle:
        if not os.environ.get("MOSS_KG_CATALOG_PROD"):
            parser.error("The approved Actions step must supply the production MOSS credential")
        if args.lifecycle:
            run_lifecycle(graphs["kg"])
        else:
            run_canary(graphs)
    else:
        print("Validated the four Stage B Turtle fixtures offline.")


if __name__ == "__main__":
    main()
