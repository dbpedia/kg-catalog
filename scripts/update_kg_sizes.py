"""Compute registered distribution bytes for the latest version of each artifact."""
import argparse
from collections import defaultdict
from datetime import date
import os
import re

import requests
from rdflib import Literal, URIRef

from moss_entry import BYTE_SIZE, read_entry, save_entry
from moss_target import moss_origin

ENDPOINT = "https://databus.dbpedia.org/sparql"
CATALOG = "https://databus.dbpedia.org/knowledge-graph-catalog"
PREFIXES = """
PREFIX db: <https://dataid.dbpedia.org/databus#>
PREFIX dct: <http://purl.org/dc/terms/>
PREFIX dcat: <http://www.w3.org/ns/dcat#>
"""
INVENTORY = f"""
SELECT DISTINCT ?kg ?artifact ?version ?label WHERE {{
  ?kg a db:Group ; db:account <{CATALOG}> .
  OPTIONAL {{
    ?version a db:Version ; db:group ?kg .
    OPTIONAL {{ ?version db:artifact ?artifact }}
    OPTIONAL {{ ?version dct:hasVersion ?label }}
  }}
}}"""


def select(query):
    response = requests.get(ENDPOINT, params={"query": PREFIXES + query, "format": "json"},
                            timeout=60)
    response.raise_for_status()
    if (response.status_code != 200 or response.headers.get("X-SQL-State", "00000") != "00000"
            or response.headers.get("X-SQL-Message")
            or response.headers.get("X-SPARQL-MaxRows")):
        raise ValueError(f"Incomplete Databus response (HTTP {response.status_code})")
    result = response.json()
    variables = result["head"]["vars"]
    rows = result["results"]["bindings"]
    if not isinstance(rows, list):
        raise ValueError("Malformed Databus bindings")
    return variables, rows


def complete_rows(query, variables):
    # A silent endpoint row limit can omit even entire groups. Check cardinality
    # independently of the number of rows delivered in the detail response.
    count_fields, counts = select("SELECT (COUNT(*) AS ?n) WHERE { { " + query + " } }")
    fields, rows = select(query)
    if (set(fields) != set(variables.split()) or count_fields != ["n"] or len(counts) != 1
            or len(rows) != int(counts[0]["n"]["value"])):
        raise ValueError("Incomplete Databus result for " + variables)
    return rows


def term(row, field, kind):
    value = row[field]
    if value["type"] != kind and not (kind == "literal" and value["type"] == "typed-literal"):
        raise ValueError(f"Invalid {field} binding: {value}")
    return value["value"]


def version_key(label):
    match = re.fullmatch(r"(\d{4})([-.])(\d{2})(?:\2(\d{2})(?:\.(\d+)\.(\d+)\.(\d+))?)?", label)
    if match:
        year, _, month, day, *suffix = match.groups()
        date(int(year), int(month), int(day or 1))
        return ("day" if day else "month"), (int(year), int(month), int(day or 1),
                                                *(int(part) for part in suffix if part is not None))
    if re.fullmatch(r"v?[0-9]+(?:\.[0-9]+)*", label):
        parts = list(map(int, label.lstrip("v").split(".")))
        while len(parts) > 1 and parts[-1] == 0:
            parts.pop()
        return "numeric", tuple(parts)
    raise ValueError(f"Unsupported version label {label!r}")


def latest(artifact, versions):
    if len(versions) == 1:
        return next(iter(versions))
    try:
        keys = {uri: version_key(label) for uri, label in versions.items()}
        if len({scheme for scheme, _ in keys.values()}) == 1:
            best = max(keys.values())
            candidates = [uri for uri, key in keys.items() if key == best]
            if len(candidates) == 1:
                return candidates[0]
    except ValueError as error:
        raise ValueError(f"{artifact}: {error}") from error
    raise ValueError(f"Ambiguous versions for {artifact}: {versions}")


def version_inventory():
    groups = {}
    versions = defaultdict(dict)
    for row in complete_rows(INVENTORY, "kg artifact version label"):
        kg = term(row, "kg", "uri")
        if not kg.startswith(CATALOG + "/") or "/" in kg[len(CATALOG) + 1:] or kg == CATALOG + "/":
            raise ValueError(f"Unexpected catalog group {kg}")
        groups.setdefault(kg, {})
        if "version" in row:
            artifact = term(row, "artifact", "uri")
            version = term(row, "version", "uri")
            label = term(row, "label", "literal")
            if artifact.rpartition("/")[0] != kg or version.rpartition("/")[0] != artifact:
                raise ValueError(f"Inconsistent artifact or version membership: {row}")
            if versions[kg, artifact].setdefault(version, label) != label:
                raise ValueError(f"Conflicting labels for {version}")
    if not groups:
        raise ValueError("Empty Databus catalog inventory")

    # A group join cannot reveal a registered version with a broken group link.
    # Cross-check membership from the account side before treating any KG as empty.
    query = f"SELECT DISTINCT ?version WHERE {{ ?version a db:Version ; db:account <{CATALOG}> }}"
    registered = {term(row, "version", "uri") for row in complete_rows(query, "version")}
    grouped = {uri for releases in versions.values() for uri in releases}
    if registered != grouped:
        raise ValueError(f"Inconsistent catalog version inventory: {sorted(registered ^ grouped)}")

    return groups, versions


def inventory():
    groups, versions = version_inventory()
    selected = {latest(artifact, releases): kg for (kg, artifact), releases in versions.items()}
    return groups, selected


def compute():
    groups, selected = inventory()
    for version in sorted(selected):
        print("Selected", version)
    ordered = sorted(selected)
    owners = {}
    for start in range(0, len(ordered), 25):
        batch = ordered[start:start + 25]
        values = " ".join(URIRef(uri).n3() for uri in batch)
        query = f"""
SELECT DISTINCT ?version ?distribution ?bytes WHERE {{
  VALUES ?version {{ {values} }}
  ?version a db:Version .
  OPTIONAL {{
    ?version dcat:distribution ?distribution .
    OPTIONAL {{ ?distribution dcat:byteSize ?bytes }}
  }}
}}"""
        seen = set()
        for row in complete_rows(query, "version distribution bytes"):
            version = term(row, "version", "uri")
            if version not in batch:
                raise ValueError(f"Unexpected version {version}")
            seen.add(version)
            if "distribution" not in row:
                if "bytes" in row:
                    raise ValueError(f"Size without distribution for {version}")
                continue
            distribution = term(row, "distribution", "uri")
            kg = selected[version]
            size = None
            if "bytes" in row:
                raw = term(row, "bytes", "literal")
                if not re.fullmatch(r"[+]?(?:[0-9]+(?:\.0*)?|\.0+)", raw):
                    raise ValueError(f"Invalid byte size for {distribution}: {raw}")
                size = int(raw.lstrip("+").partition(".")[0] or "0")
            if owners.setdefault(distribution, kg) != kg:
                raise ValueError(f"Distribution belongs to multiple KGs: {distribution}")
            if groups[kg].setdefault(distribution, size) != size:
                raise ValueError(f"Conflicting sizes for {distribution}")
        if seen != set(batch):
            raise ValueError(f"Missing selected versions: {set(batch) - seen}")
    return groups


def summarize(groups):
    sizes = {}
    known = distributions = 0
    lines = ["## Registered KG data volume", ""]
    for kg, files in sorted(groups.items()):
        measured = [size for size in files.values() if size is not None]
        size = sum(measured) if measured or not files else None
        sizes[kg] = size
        known += len(measured)
        distributions += len(files)
        lines.append(f"- {kg}: {size if size is not None else 'unknown'} bytes "
                     f"({len(measured)}/{len(files)} distributions measured)")
        for uri, value in files.items():
            if value == 1:
                lines.append(f"  - Review registered one-byte distribution: {uri}")
    total = None
    if known or not distributions:
        total = sum(size for size in sizes.values() if size is not None)
    lines.extend(["", f"Catalog: {total if total is not None else 'unknown'} bytes. "
                  f"Known sizes: {known}/{distributions}. Missing: {distributions - known}."])
    report = "\n".join(lines)
    print(report)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print(report, file=summary)
    return sizes, total


def publish_size(resource, module, size, *, endpoint=None):
    endpoint = moss_origin() if endpoint is None else endpoint
    graph = read_entry(resource, module, allow_missing=resource == CATALOG, endpoint=endpoint)
    subject = URIRef(resource)
    current = set(graph.objects(subject, BYTE_SIZE))
    expected = set() if size is None else {Literal(str(size))}
    if current == expected:
        return
    graph.remove((subject, BYTE_SIZE, None))
    for value in expected:
        graph.add((subject, BYTE_SIZE, value))
    save_entry(resource, module, graph, endpoint=endpoint)


def run(dry_run):
    endpoint = moss_origin()
    sizes, total = summarize(compute())
    if dry_run:
        return
    for kg, size in sizes.items():
        publish_size(kg, "kg-metadata", size, endpoint=endpoint)
    publish_size(CATALOG, "kg-catalog-metadata", total, endpoint=endpoint)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="report sizes without accessing MOSS")
    run(parser.parse_args().dry_run)
