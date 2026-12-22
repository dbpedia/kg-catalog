#!/usr/bin/env python3
"""Back up, plan and explicitly apply issue #149's approved MOSS seed."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import time

import rdflib
import requests
from rdflib import BNode, Graph, Literal, Namespace, URIRef
from rdflib.compare import isomorphic
from rdflib.namespace import DCTERMS, RDF

from moss_entry import MOSS, media_type, save_entry
from moss_target import DEVELOPMENT_ORIGIN, PRODUCTION_ORIGIN
from update_kg_sizes import CATALOG

SCOPE = Path(__file__).resolve().parents[1] / "docs/moss/migration-scope.json"
MODULES = {"kg-metadata", "kg-catalog-metadata", "distribution-monitoring"}
ORIGINS = {"source": DEVELOPMENT_ORIGIN, "destination": PRODUCTION_ORIGIN}
CATALOG_PATH = CATALOG.removeprefix("https://")
RESULTS = "application/sparql-results+json"
TURTLE = "text/turtle"
HAL = "application/hal+json"
MON = Namespace("https://kg-catalog.dbpedia.org/ns/monitoring#")
SCHEMA_VERSION = 1
VERIFIED_PHASES = {"verified-existing", "verified-created", "verified-after-uncertain-save"}


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def digest(payload):
    return sha256(payload).hexdigest()


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def write_durable(path, body):
    with path.open("wb") as handle:
        handle.write(body)
        handle.flush()
        os.fsync(handle.fileno())


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def turtle(payload, base):
    return Graph().parse(data=payload, format="turtle", publicID=base)


def approved_scope():
    scope = json.loads(SCOPE.read_text())
    included, excluded = (set(map(tuple, scope[name])) for name in ("include", "backup_only"))
    if (included & excluded or not included or len(included) != len(scope["include"])
            or len(excluded) != len(scope["backup_only"]) or not all(map(valid_key, included | excluded))):
        raise ValueError("Invalid reviewed migration scope")
    return included, excluded


def get(origin, path, accept, *, statuses=(200,), params=None):
    if origin not in ORIGINS.values() or not path.startswith("/"):
        raise ValueError("Unexpected MOSS read origin or path")
    reply = requests.get(origin + path, params=params,
                         headers={"Accept": accept, "Cache-Control": "no-cache"},
                         timeout=30, allow_redirects=False)
    if (reply.status_code not in statuses or reply.headers.get("X-SQL-State")
            or reply.headers.get("X-SPARQL-MaxRows")):
        raise ValueError(f"Unexpected or incomplete MOSS response (HTTP {reply.status_code}): {origin}{path}")
    if reply.status_code == 200 and media_type(reply) != accept:
        raise ValueError(f"Unexpected MOSS response type: {origin}{path}")
    return reply


def select(origin, query):
    reply = get(origin, "/sparql", RESULTS, params={"query": query, "format": RESULTS, "timeout": "0"})
    return reply.json()["results"]["bindings"]


def ask(origin, query):
    reply = get(origin, "/sparql", RESULTS, params={"query": query, "format": RESULTS, "timeout": "0"})
    answer = reply.json()["boolean"]
    if type(answer) is not bool:
        raise ValueError("Expected a complete boolean SPARQL result")
    return answer


def paths(resource, module):
    suffix = f"{resource.removeprefix('https://')}/{module}"
    return f"/entries/{suffix}", f"/g/content/{suffix}.ttl"


def identity_from_suffix(suffix):
    resource, module = suffix.rsplit("/", 1)
    if (module not in MODULES
            or not re.fullmatch(r"[a-z0-9.-]+(?:/[A-Za-z0-9_.~-]+)+", resource)
            or any(segment in {".", ".."} for segment in resource.split("/"))):
        raise ValueError(f"Unexpected MOSS entry path: {suffix}")
    return "https://" + resource, module


def valid_key(key):
    resource, module = key
    return identity_from_suffix(f"{resource.removeprefix('https://')}/{module}") == key


def in_catalog(resource):
    return resource == CATALOG or resource.startswith(CATALOG + "/")


def discover(origin):
    """Reconcile catalog storage listings with indexed content graph names."""
    root = "/entries/" + CATALOG_PATH
    stored = set()
    pending = [root]
    seen = set()
    while pending:
        path = pending.pop()
        if path in seen or len(seen) >= 500:
            raise ValueError("Unexpected or oversized MOSS catalog storage tree")
        seen.add(path)
        # Development can return 404 on an entirely absent root.
        reply = get(origin, path, HAL, statuses=(200, 404) if path == root and origin == DEVELOPMENT_ORIGIN else (200,))
        if reply.status_code == 404:
            continue
        document = reply.json()
        if "next" in document.get("_links", {}):
            raise ValueError("MOSS storage listing is paginated")
        for item in document["_embedded"]["items"]:
            child = item["_links"]["self"]["href"]
            prefix = path + "/"
            if not child.startswith(prefix) or not re.fullmatch(r"[A-Za-z0-9_.~-]+", child[len(prefix):]):
                raise ValueError("Unexpected child URL in MOSS storage listing")
            if child.rsplit("/", 1)[-1] in (".", ".."):
                raise ValueError("Unexpected relative path in MOSS storage listing")
            if item["type"] == "folder":
                pending.append(child)
            elif item["type"] == "entry":
                if child.rsplit("/", 1)[-1] in MODULES:
                    stored.add(identity_from_suffix(child.removeprefix("/entries/")))
            else:
                raise ValueError("Unexpected MOSS storage item type")

    prefix = f"{origin}/g/content/{CATALOG_PATH}/"
    aggregate = origin + paths(CATALOG, "kg-catalog-metadata")[1]
    where = f"""WHERE {{
      GRAPH ?g {{ ?s ?p ?o }}
      FILTER ((STRSTARTS(STR(?g), "{prefix}") || ?g = <{aggregate}>)
              && REGEX(STR(?g), "/(kg-metadata|kg-catalog-metadata|distribution-monitoring)[.]ttl$"))
    }}"""
    indexed = {
        identity_from_suffix(row["g"]["value"].removeprefix(origin + "/g/content/").removesuffix(".ttl"))
        for row in select(origin, "SELECT DISTINCT ?g " + where)
    }
    count = select(origin, "SELECT (COUNT(DISTINCT ?g) AS ?count) " + where)
    if len(count) != 1 or int(count[0]["count"]["value"]) != len(indexed) or stored != indexed:
        raise ValueError(f"Storage and SPARQL inventories differ at {origin}")
    return stored


def inspect(origin, key):
    """Return original responses and the verified application graph, or confirmed absence."""
    resource, module = key
    entry_path, raw_path = paths(resource, module)
    # A missing production entry returns HAL despite the Turtle Accept header.
    entry = requests.get(origin + entry_path, headers={"Accept": TURTLE, "Cache-Control": "no-cache"},
                         timeout=30, allow_redirects=False)
    if entry.headers.get("X-SQL-State") or entry.headers.get("X-SPARQL-MaxRows"):
        raise ValueError(f"Incomplete MOSS entry response: {key}")
    if is_missing(origin, entry_path, entry.status_code, media_type(entry), entry.content):
        raw = get(origin, raw_path, TURTLE, statuses=(404,))
        return entry, raw, None

    if entry.status_code != 200 or media_type(entry) != TURTLE:
        raise ValueError(f"Unexpected MOSS entry response (HTTP {entry.status_code}): {key}")
    raw = get(origin, raw_path, TURTLE)
    return entry, raw, application_graph(origin, key, entry.content, raw.content)


def is_missing(origin, entry_path, status, content_type, payload):
    if origin == DEVELOPMENT_ORIGIN:
        return status == 404
    if origin == PRODUCTION_ORIGIN and status == 200 and content_type == HAL:
        listing = json.loads(payload)
        links = listing["_links"]
        return (listing["_embedded"]["items"] == [] and "next" not in links
                and links["self"]["href"] in (entry_path, origin + entry_path))
    return False


def application_graph(origin, key, entry_payload, raw_payload):
    resource, module = key
    entry_path, raw_path = paths(resource, module)
    entry_iri, raw_iri = URIRef(origin + entry_path), URIRef(origin + raw_path)
    direct = turtle(entry_payload, str(entry_iri))
    identity = {MOSS.extends: URIRef(resource), MOSS.instanceOf: URIRef(f"{origin}/modules/{module}"),
                MOSS.content: raw_iri}
    if set(direct.subjects(RDF.type, MOSS.MetadataEntry)) != {entry_iri} or any(
        set(direct.objects(entry_iri, predicate)) != {value} for predicate, value in identity.items()
    ):
        raise ValueError(f"Unexpected MOSS entry identity: {key}")
    direct.remove((entry_iri, RDF.type, MOSS.MetadataEntry))
    for predicate in (*identity, DCTERMS.created, DCTERMS.modified):
        direct.remove((entry_iri, predicate, None))
    graph = turtle(raw_payload, resource)
    if not graph or not isomorphic(direct, graph):
        raise ValueError(f"Entry and raw application graphs differ or are empty: {key}")
    return graph


def index_value_graph(graph):
    # Virtuoso can serialize the same typed value with a different lexical form.
    # This applies only to index verification; the stored and copied RDF keeps its original terms.
    values = Graph()
    for subject, predicate, obj in graph:
        values.add((subject, predicate, obj.normalize() if isinstance(obj, Literal) else obj))
    return values


def index_equivalent(stored, indexed, resource):
    if len(stored) != len(indexed):
        return False
    stored_values, indexed_values = index_value_graph(stored), index_value_graph(indexed)
    if isomorphic(stored_values, indexed_values):
        return True
    # MOSS assigns generated IRIs to blank nodes in the index. Only allow
    # that transformation for new node IRIs in the resource's namespace.
    parent = resource.rsplit("/", 1)[0]
    generated = re.compile(re.escape(parent) + r"/[0-9a-f]{32}")
    named_in_storage = {term for triple in stored for term in triple if isinstance(term, URIRef)}
    blank_nodes = {term for triple in stored for term in triple if isinstance(term, BNode)}
    replacements = {term: BNode() for term in indexed.all_nodes()
                    if isinstance(term, URIRef) and term not in named_in_storage and generated.fullmatch(term)}
    if not replacements or len(replacements) > len(blank_nodes):
        return False
    restored = Graph()
    for subject, predicate, obj in indexed_values:
        restored.add((replacements.get(subject, subject), predicate, replacements.get(obj, obj)))
    return isomorphic(stored_values, restored)


def index_term(binding):
    value, kind = binding["value"], binding["type"]
    if not isinstance(value, str):
        raise ValueError("Expected a string value in indexed RDF")
    if kind == "bnode":
        return BNode(value)
    if kind == "uri":
        # Virtuoso can label a blank node as a URI in SPARQL JSON. Its
        # Turtle serializer can emit <> for the same term and lose its ID.
        if re.fullmatch(r"_:[0-9a-f]{32}", value):
            return BNode(value[2:])
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", value):
            return URIRef(value)
    if kind in {"literal", "typed-literal"}:
        return Literal(value, lang=binding.get("xml:lang"), datatype=binding.get("datatype"), normalize=False)
    raise ValueError(f"Unexpected indexed RDF term type: {kind}")


def indexed_graph(payload):
    rows = json.loads(payload)["results"]["bindings"]
    indexed = Graph()
    for row in rows:
        terms = tuple(index_term(row[name]) for name in ("s", "p", "o"))
        if not isinstance(terms[0], (URIRef, BNode)) or not isinstance(terms[1], URIRef):
            raise ValueError("Unexpected indexed RDF triple")
        indexed.add(terms)
    if len(rows) != len(indexed):
        raise ValueError("Duplicate triples in indexed RDF")
    return indexed


def index_matches(origin, key, graph, *, save_index=None):
    _, raw_path = paths(*key)
    iri = URIRef(origin + raw_path).n3()
    pattern = f"GRAPH {iri} {{ ?s ?p ?o }}"
    if graph is None:
        return not ask(origin, f"ASK {{ {pattern} }}")
    reply = get(origin, "/sparql", RESULTS, params={
        "query": f"SELECT ?s ?p ?o WHERE {{ {pattern} }}", "format": RESULTS, "timeout": "0",
    })
    indexed = indexed_graph(reply.content)
    if save_index is not None:
        save_index(reply.content)
    return (index_equivalent(graph, indexed, key[0])
            and not ask(origin, f"ASK {{ {pattern} FILTER NOT EXISTS {{ ?s ?p ?o }} }}"))


def monitoring_ids(graph):
    return {kind: set(graph.subjects(RDF.type, MON[kind])) if graph is not None else set()
            for kind in ("Check", "Skip")}


def check_module(payload, module):
    descriptor = json.loads(payload)
    if descriptor.get("id") != module or descriptor.get("language") != TURTLE:
        raise ValueError(f"Unexpected module descriptor: {module}")


def capture(output, revision):
    """Seal both origins in one new directory after storage and index verification."""
    include, exclude = approved_scope()
    started = timestamp()
    output.mkdir()
    sync_directory(output.parent)
    manifest = {"schema": SCHEMA_VERSION, "started_utc": started, "source_revision": revision,
                "include": sorted(include), "backup_only": sorted(exclude), "instances": {}}
    for side, origin in ORIGINS.items():
        folder = output / side
        folder.mkdir()
        entries = []
        files = {}

        def store(name, body):
            write_durable(folder / name, body)
            files[name] = digest(body)

        for module in sorted(MODULES):
            reply = get(origin, f"/modules/{module}", HAL)
            check_module(reply.content, module)
            store(f"module-{module}.json", reply.content)

        found = discover(origin)

        def verify(key):
            entry, raw, graph = inspect(origin, key)
            if in_catalog(key[0]) and (graph is not None) != (key in found):
                raise ValueError(f"Inventory and exact entry disagree: {key} at {origin}")
            if side == "source" and key in exclude and graph is None:
                raise ValueError(f"Missing backup-only source entry: {key}")
            evidence = []
            matches = index_matches(origin, key, graph, save_index=evidence.append)
            if not matches and graph is None:
                raise ValueError(f"Indexed RDF exists without a confirmed entry: {key} at {origin}")
            return entry, raw, graph, matches, evidence

        keys = sorted(found | include | exclude)
        with ThreadPoolExecutor(max_workers=4) as executor:
            for index, (key, result) in enumerate(zip(keys, executor.map(verify, keys), strict=True), 1):
                entry, raw, graph, matches, evidence = result
                entry_file, raw_file = f"{index:04}-entry.body", f"{index:04}-raw.body"
                store(entry_file, entry.content)
                store(raw_file, raw.content)
                index_file = None
                if evidence:
                    index_file = f"{index:04}-index.body"
                    store(index_file, evidence[0])
                status = "named-absent" if graph is None else "named-and-default"
                entries.append({"resource": key[0], "module": key[1], "present": graph is not None,
                                "triples": len(graph) if graph is not None else 0,
                                "observations": {kind: len(ids) for kind, ids in monitoring_ids(graph).items()},
                                "index_verification": status if matches else "divergent",
                                "entry_status": entry.status_code, "raw_status": raw.status_code,
                                "entry_type": media_type(entry), "raw_type": media_type(raw),
                                "entry_file": entry_file, "raw_file": raw_file, "index_file": index_file})
        if discover(origin) != found:
            raise ValueError(f"MOSS inventory changed during capture: {origin}")
        sync_directory(folder)
        manifest["instances"][side] = {"origin": origin, "entries": entries, "files": files,
                                       "reconciled_inventory": sorted(found)}
    manifest["completed_utc"] = timestamp()
    payload = json_bytes(manifest)
    write_durable(output / "manifest.json", payload)
    sync_directory(output)
    write_durable(output / "manifest.sha256", f"{digest(payload)}  manifest.json\n".encode("ascii"))
    sync_directory(output)


def load_backup(directory):
    payload = (directory / "manifest.json").read_bytes()
    fingerprint = digest(payload)
    if (directory / "manifest.sha256").read_text(encoding="ascii").strip() != f"{fingerprint}  manifest.json":
        raise ValueError("Backup manifest checksum mismatch")
    manifest = json.loads(payload)
    if manifest["schema"] != SCHEMA_VERSION or set(manifest["instances"]) != set(ORIGINS):
        raise ValueError("Unexpected backup schema or instances")
    include, exclude = approved_scope()
    if manifest["include"] != [list(key) for key in sorted(include)] or manifest["backup_only"] != [
        list(key) for key in sorted(exclude)
    ]:
        raise ValueError("Backup scope differs from the reviewed scope")
    graphs = {}
    index_differences = {}
    for side, origin in ORIGINS.items():
        capture_record = manifest["instances"][side]
        if capture_record["origin"] != origin:
            raise ValueError("Unexpected origin in backup")
        evidence = {}
        for name, checksum in capture_record["files"].items():
            if not re.fullmatch(r"[A-Za-z0-9-]+[.](?:json|body)", name):
                raise ValueError("Unsafe backup filename")
            raw = (directory / side / name).read_bytes()
            if digest(raw) != checksum:
                raise ValueError(f"Backup payload checksum mismatch: {side}/{name}")
            evidence[name] = raw
        for module in MODULES:
            check_module(evidence[f"module-{module}.json"], module)
        initial = {}
        index_differences[side] = []
        for row in capture_record["entries"]:
            key = row["resource"], row["module"]
            if key in initial or not valid_key(key):
                raise ValueError("Duplicate or unknown backup entry")
            if not {row["entry_file"], row["raw_file"]}.issubset(evidence):
                raise ValueError("Missing entry evidence")
            graph = archived_graph(origin, key, row, evidence)
            if row["index_verification"] == "divergent":
                index_differences[side].append(key)
            if (len(graph) if graph is not None else 0) != row["triples"]:
                raise ValueError("Backup triple count mismatch")
            if row["observations"] != {kind: len(ids) for kind, ids in monitoring_ids(graph).items()}:
                raise ValueError("Backup monitoring counts mismatch")
            initial[key] = graph
        if not (include | exclude).issubset(initial):
            raise ValueError(f"Backup does not cover the reviewed entries at {origin}")
        if side == "source" and any(initial[key] is None for key in exclude):
            raise ValueError("Backup omits a backup-only source graph")
        if "reconciled_inventory" in capture_record:
            recorded = capture_record["reconciled_inventory"]
            found = sorted(key for key, graph in initial.items() if graph is not None and in_catalog(key[0]))
            if recorded != [list(key) for key in found]:
                raise ValueError(f"Archived inventory and entries disagree at {origin}")
        graphs[side] = initial
    return fingerprint, graphs, index_differences


def archived_graph(origin, key, row, evidence):
    entry, raw = evidence[row["entry_file"]], evidence[row["raw_file"]]
    status = row["index_verification"]
    if row["present"] is False:
        entry_path, _ = paths(*key)
        if (row["index_file"] is not None or status != "named-absent" or row["raw_status"] != 404
                or not is_missing(origin, entry_path, row["entry_status"], row["entry_type"], entry)):
            raise ValueError(f"Unconfirmed absence in backup: {key}")
        return None
    if (row["present"] is not True or row["entry_status"] != 200 or row["raw_status"] != 200
            or row["entry_type"] != TURTLE or row["raw_type"] != TURTLE
            or status not in {"named-and-default", "divergent"}):
        raise ValueError(f"Unexpected entry evidence in backup: {key}")
    graph = application_graph(origin, key, entry, raw)
    indexed = indexed_graph(evidence[row["index_file"]])
    if status == "named-and-default" and not index_equivalent(graph, indexed, key[0]):
        raise ValueError(f"Archived storage and named graph disagree: {key}")
    return graph


def equivalent(left, right):
    if left is None or right is None:
        return left is right
    return isomorphic(left, right)


def serializes_losslessly(graph, resource):
    encoded = graph.serialize(format="turtle", encoding="utf-8")
    return isomorphic(graph, turtle(encoded, resource))


def plan(graphs):
    include, exclude = approved_scope()
    source, destination = graphs["source"], graphs["destination"]
    owners = {}
    for entries in (source, destination):
        for key, graph in entries.items():
            for kind_ids in monitoring_ids(graph).values():
                for identifier in kind_ids:
                    owners.setdefault(identifier, set()).add(key)
    collisions = {key for keys in owners.values() if len(keys) > 1 for key in keys}
    actions = {}
    for key in sorted(set(source) | set(destination) | include | exclude):
        if key in exclude:
            status = "backup-only"
        elif key not in include:
            status = "unreviewed"
        elif source.get(key) is None:
            status = "source-missing"
        elif key in collisions:
            status = "observation-id-conflict"
        elif destination.get(key) is None:
            status = "create" if serializes_losslessly(source[key], key[0]) else "serialization-conflict"
        elif equivalent(source[key], destination[key]):
            status = "already-matches"
        else:
            status = "conflict"
        actions[key] = status
    return actions


def delta(before, after):
    changes = []
    for side in ORIGINS:
        left, right = before[side], after[side]
        for key in sorted(set(left) | set(right)):
            old, new = left.get(key), right.get(key)
            if not equivalent(old, new):
                state = "added" if old is None else "removed" if new is None else "changed"
                changes.append({"side": side, "resource": key[0], "module": key[1], "change": state})
    return changes


def wait_for_index(origin, key, graph):
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        if index_matches(origin, key, graph):
            return
        time.sleep(10)
    raise ValueError(f"Current RDF did not become queryable: {key}")


def apply(directory, confirm):
    fingerprint, graphs, index_differences = load_backup(directory)
    if confirm != fingerprint:
        raise ValueError("Provide the approved backup manifest SHA-256")
    actions = plan(graphs)
    if any(value not in {"create", "already-matches", "backup-only"} for value in actions.values()):
        raise ValueError("The plan contains a conflict, missing source or unreviewed entry")
    if index_differences["source"] or index_differences["destination"]:
        raise ValueError("Review the archived storage and SPARQL differences before any copy")
    if not os.environ.get("MOSS_KG_CATALOG_PROD"):
        raise ValueError("Missing MOSS_KG_CATALOG_PROD for the approved apply")

    with (directory / "journal.jsonl").open("a+", encoding="utf-8") as journal:
        fcntl.flock(journal, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Persist creation of the journal before the first save intent.
        sync_directory(directory)

        def record_phase(key, phase):
            entry = {"time_utc": timestamp(), "backup_sha256": fingerprint,
                     "resource": key[0], "module": key[1], "phase": phase}
            journal.write(json.dumps(entry) + "\n")
            journal.flush()
            os.fsync(journal.fileno())

        journal.seek(0)
        history = {}
        for line in journal:
            if not line.endswith("\n"):
                raise ValueError("Incomplete journal record; preserve the journal for recovery")
            record = json.loads(line)
            if record["backup_sha256"] != fingerprint:
                raise ValueError("Journal belongs to a different backup")
            key = record["resource"], record["module"]
            phase = record["phase"]
            if actions.get(key) not in {"create", "already-matches"} or phase not in VERIFIED_PHASES | {
                "save-started", "save-acknowledged"
            }:
                raise ValueError("Unexpected migration journal record")
            history[key] = phase

        for key, phase in history.items():
            if phase in VERIFIED_PHASES:
                continue
            expected = graphs["source"][key]
            _, _, destination = inspect(PRODUCTION_ORIGIN, key)
            if not equivalent(destination, expected):
                raise ValueError(f"A prior attempt is not reconciled; do not retry an uncertain save: {key}")
            wait_for_index(PRODUCTION_ORIGIN, key, expected)
            verified = "verified-created" if phase == "save-acknowledged" else "verified-after-uncertain-save"
            record_phase(key, verified)
            history[key] = verified

        for origin in ORIGINS.values():
            if discover(origin) - actions.keys():
                raise ValueError(f"Unreviewed entries appeared after backup at {origin}")
        for key, action in actions.items():
            if action == "backup-only":
                _, _, destination = inspect(PRODUCTION_ORIGIN, key)
                if not equivalent(destination, graphs["destination"][key]):
                    raise ValueError(f"Backup-only production entry changed since capture: {key}")

        for key, action in actions.items():
            if action == "backup-only":
                continue

            expected = graphs["source"][key]
            _, _, source = inspect(DEVELOPMENT_ORIGIN, key)
            if not equivalent(source, expected):
                raise ValueError(f"Development changed since backup; capture and reconcile deltas: {key}")
            _, _, destination = inspect(PRODUCTION_ORIGIN, key)
            if equivalent(destination, expected):
                wait_for_index(PRODUCTION_ORIGIN, key, expected)
                if key not in history:
                    record_phase(key, "verified-existing")
                continue
            if destination is not None or action == "already-matches":
                raise ValueError(f"Production conflict; no replacement performed: {key}")
            if key in history:
                raise ValueError(f"A prior attempt is not reconciled; do not retry an uncertain save: {key}")
            if not index_matches(PRODUCTION_ORIGIN, key, None):
                raise ValueError(f"Production contains indexed RDF without a confirmed entry: {key}")
            _, _, destination = inspect(PRODUCTION_ORIGIN, key)
            if destination is not None:
                raise ValueError(f"Production changed during preflight; no replacement performed: {key}")
            record_phase(key, "save-started")
            save_entry(*key, expected, endpoint=PRODUCTION_ORIGIN)
            record_phase(key, "save-acknowledged")
            _, _, destination = inspect(PRODUCTION_ORIGIN, key)
            if not equivalent(destination, expected):
                raise ValueError(f"Saved RDF did not match; inspect before retrying: {key}")
            wait_for_index(PRODUCTION_ORIGIN, key, expected)
            record_phase(key, "verified-created")


def main():
    rdflib.NORMALIZE_LITERALS = False
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("capture", help="Capture an anonymous backup of both origins")
    backup.add_argument("directory", type=Path)
    backup.add_argument("--source-revision", required=True, help="Reviewed Git source revision for provenance")
    preview = commands.add_parser("plan", help="Verify checksums and print an offline migration plan")
    preview.add_argument("directory", type=Path)
    compare = commands.add_parser("delta", help="Compare two verified backups offline")
    compare.add_argument("before", type=Path)
    compare.add_argument("after", type=Path)
    write = commands.add_parser("apply", help="Apply a separately approved backup and resume via its journal")
    write.add_argument("directory", type=Path)
    write.add_argument("--confirm-manifest", required=True)
    args = parser.parse_args()
    if args.command == "capture":
        if not re.fullmatch(r"[a-f0-9]{40}", args.source_revision):
            parser.error("--source-revision requires a full Git commit SHA")
        capture(args.directory, args.source_revision)
    elif args.command == "plan":
        fingerprint, graphs, index_differences = load_backup(args.directory)
        actions = [{"resource": r, "module": m, "action": action} for (r, m), action in plan(graphs).items()]
        print(json_bytes({"manifest_sha256": fingerprint, "entries": actions,
                          "index_differences": index_differences}).decode(), end="")
    elif args.command == "delta":
        print(json_bytes(delta(load_backup(args.before)[1], load_backup(args.after)[1])).decode(), end="")
    else:
        apply(args.directory, args.confirm_manifest)


if __name__ == "__main__":
    main()
