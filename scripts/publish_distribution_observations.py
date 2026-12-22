"""Persist and append distribution monitoring observations through the MOSS entry API."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, XSD

from distribution_checks import CheckResult, CheckSkip
from moss_entry import read_entry, save_entry
from moss_target import moss_origin, read_moss_report
from update_kg_sizes import CATALOG


MODULE = "distribution-monitoring"
MON = Namespace("https://kg-catalog.dbpedia.org/ns/monitoring#")
COMMON = {MON.group, MON.version, MON.distribution, MON.file, MON.sourceUrl, MON.checkType, MON.run}
CHECK_REQUIRED = COMMON | {MON.checkedAt, MON.outcome, MON.method, MON.accessContext, MON.bytesReceived}
CHECK_OPTIONAL = {MON.reportOnly, MON.publishedSha256, MON.expectedSha256, MON.computedSha256, MON.httpStatus, MON.reason}
SKIP_REQUIRED = COMMON | {MON.decidedAt, MON.reason}
SKIP_OPTIONAL = {MON.publishedSha256, MON.reportOnly}
OWNED = CHECK_REQUIRED | CHECK_OPTIONAL | SKIP_REQUIRED
KINDS = {MON.Check, MON.Skip}
COMPARISONS = {MON.match, MON.mismatch}
COMMON_OUTCOMES = {MON.unexpectedContent, MON.incompleteTransfer, MON.restricted, MON.notFound,
                   MON.throttled, MON.timeout, MON.httpError, MON.networkError}


def _web_iri(value):
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise ValueError("Invalid public HTTP(S) IRI") from None
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or re.search(r'[\s\x00-\x1f<>"{}|^\x60\\]', value)):
        raise ValueError("Invalid public HTTP(S) IRI")
    return URIRef(value)


def _utc(value):
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Observation timestamps must include a timezone")
    return value.astimezone(timezone.utc)


def _skip_id(result, run):
    registration = result.registration
    identity = [str(run), registration.version, registration.distribution, registration.file,
                registration.url, registration.published_sha256, result.check_type,
                _utc(result.decided_at).isoformat(), result.reason]
    return uuid5(NAMESPACE_URL, json.dumps(identity, separators=(",", ":"))).urn


def observation_graph(results, run_iri, *, report_only=False):
    graph = Graph()
    graph.bind("mon", MON)
    run = _web_iri(run_iri)
    for result in results:
        reg = result.registration
        fields = {
            MON.group: _web_iri(reg.group), MON.version: _web_iri(reg.version),
            MON.distribution: _web_iri(reg.distribution), MON.file: _web_iri(reg.file),
            MON.sourceUrl: _web_iri(reg.url), MON.checkType: MON[result.check_type], MON.run: run,
        }
        if report_only:
            fields[MON.reportOnly] = Literal(True)
        if reg.published_sha256 is not None:
            fields[MON.publishedSha256] = Literal(reg.published_sha256)
        if isinstance(result, CheckResult):
            subject = URIRef(result.observation_id)
            fields.update({
                RDF.type: MON.Check, MON.checkedAt: Literal(_utc(result.checked_at)),
                MON.outcome: MON[result.outcome], MON.method: Literal("GET"),
                MON.accessContext: MON.anonymous, MON.bytesReceived: Literal(result.bytes_received),
            })
            for predicate, value in ((MON.httpStatus, result.http_status), (MON.reason, result.reason),
                                     (MON.expectedSha256, reg.expected_sha256),
                                     (MON.computedSha256, result.computed_sha256)):
                if value is not None:
                    fields[predicate] = Literal(value)
        elif isinstance(result, CheckSkip):
            subject = URIRef(_skip_id(result, run))
            fields.update({RDF.type: MON.Skip, MON.decidedAt: Literal(_utc(result.decided_at)),
                           MON.reason: Literal(result.reason)})
        else:
            raise TypeError("Expected a check result or skip")
        for predicate, value in fields.items():
            graph.add((subject, predicate, value))
    return graph


def _validate_record(subject, fields):
    if not isinstance(subject, URIRef) or not re.fullmatch(r"urn:uuid:[a-f0-9-]{36}", str(subject)):
        raise ValueError("Expected an observation UUID IRI")
    if UUID(str(subject)).urn != str(subject):
        raise ValueError("Expected a canonical observation UUID IRI")
    kind = fields.pop(RDF.type, None)
    if kind not in KINDS:
        raise ValueError("Expected a distribution check or skip")
    required, optional = ((CHECK_REQUIRED, CHECK_OPTIONAL) if kind == MON.Check
                          else (SKIP_REQUIRED, SKIP_OPTIONAL))
    if not required <= fields.keys() <= required | optional:
        raise ValueError("Observation has missing or unknown properties")
    if MON.reportOnly in fields and fields[MON.reportOnly] != Literal(True):
        raise ValueError("Invalid report-only marker")
    for field in (MON.group, MON.version, MON.distribution, MON.file, MON.sourceUrl, MON.run):
        if not isinstance(fields[field], URIRef):
            raise ValueError("Observation identity and provenance require IRIs")
        _web_iri(str(fields[field]))
    group, version, part, file = (str(fields[field]) for field in
                                  (MON.group, MON.version, MON.distribution, MON.file))
    if (not re.fullmatch(re.escape(CATALOG) + r"/[a-zA-Z0-9][a-zA-Z0-9_-]*", group)
            or not re.fullmatch(re.escape(group) + r"/[^/#?]+/[^/#?]+", version)
            or not re.fullmatch(re.escape(version) + r"#[^#]+", part)
            or not re.fullmatch(re.escape(version) + r"/[^/#?]+", file)):
        raise ValueError("Observation does not belong to an exact catalog release and file")
    check_type = fields[MON.checkType]
    if check_type not in {MON.access, MON.integrity}:
        raise ValueError("Unknown observation check type")
    stamp = fields[MON.checkedAt if kind == MON.Check else MON.decidedAt]
    if not isinstance(stamp, Literal) or stamp.datatype != XSD.dateTime or not isinstance(stamp.value, datetime):
        raise ValueError("Expected a dated observation")
    if _utc(stamp.value).utcoffset() != stamp.value.utcoffset():
        raise ValueError("Observation timestamp must be UTC")
    for predicate in (MON.publishedSha256, MON.reason, MON.expectedSha256, MON.computedSha256):
        if predicate in fields:
            value = fields[predicate]
            if not isinstance(value, Literal) or value.language or value.datatype not in {None, XSD.string}:
                raise ValueError("Observation digest and reason fields require strings")
            if predicate in {MON.expectedSha256, MON.computedSha256} and not re.fullmatch(r"[a-f0-9]{64}", str(value)):
                raise ValueError("Expected a valid SHA-256 digest")
    if kind == MON.Check:
        _validate_check(fields, check_type)
    return group


def _validate_check(fields, check_type):
    if _plain_string(fields[MON.method]) != Literal("GET") or fields[MON.accessContext] != MON.anonymous:
        raise ValueError("Expected an anonymous GET check")
    outcome = fields[MON.outcome]
    outcomes = {MON.readable} if check_type == MON.access else COMPARISONS
    if outcome not in outcomes | COMMON_OUTCOMES:
        raise ValueError("Outcome does not match the check type")
    for predicate, minimum, maximum in ((MON.bytesReceived, 0, None), (MON.httpStatus, 100, 599)):
        if predicate in fields:
            raw = fields[predicate]
            number = raw.value if isinstance(raw, Literal) else None
            if type(number) is not int or number < minimum or (maximum is not None and number > maximum):
                raise ValueError("Invalid byte count or HTTP status")
    if outcome in COMPARISONS:
        expected = fields.get(MON.expectedSha256)
        computed = fields.get(MON.computedSha256)
        if (expected is None or computed is None
                or str(expected) != str(fields.get(MON.publishedSha256))
                or (outcome == MON.match) != (str(expected) == str(computed))):
            raise ValueError("Checksum comparison requires consistent expected and computed digests")
    elif MON.computedSha256 in fields:
        raise ValueError("Only completed comparisons can carry a computed checksum")


def reports_by_group(graph):
    reports = defaultdict(Graph)
    for subject in set(graph.subjects()):
        fields = {}
        for predicate, value in graph.predicate_objects(subject):
            if predicate in fields:
                raise ValueError(f"Observation has more than one value for {predicate}")
            fields[predicate] = value
        group = _validate_record(subject, fields)
        for triple in graph.triples((subject, None, None)):
            reports[group].add(triple)
    return dict(reports)


def write_report(path, results, run_iri, *, report_only=False):
    """Write the local artifact and mark catalog-wide results as report-only."""
    graph = observation_graph(results, run_iri, report_only=report_only)
    reports_by_group(graph)
    path = Path(path)
    with NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        staged = Path(pending.name)
    try:
        graph.serialize(destination=staged, format="turtle")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def _plain_string(value):
    if isinstance(value, Literal) and value.datatype == XSD.string:
        return Literal(str(value))
    return value


def append_observations(existing, incoming):
    """Preserve history, including annotations on previous observations."""
    added = 0
    for subject in set(incoming.subjects()):
        statements = set(incoming.triples((subject, None, None)))
        saved = {(subject, p, _plain_string(obj)) for p, obj in existing.predicate_objects(subject)
                 if p in OWNED or (p == RDF.type and obj in KINDS)}
        if saved and saved != {(s, p, _plain_string(obj)) for s, p, obj in statements}:
            raise ValueError(f"Observation {subject} already exists with different content")
        if not saved:
            for statement in statements:
                existing.add(statement)
            added += 1
    return added


def publish_report(path, *, endpoint=None, dry_run=True, require_bound_report=False):
    path = Path(path)
    endpoint = moss_origin() if endpoint is None else str(_web_iri(endpoint)).rstrip("/")
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or parsed.path or parsed.query or parsed.fragment:
        raise ValueError("Expected an HTTPS MOSS origin")
    if dry_run:
        graph = Graph().parse(path, format="turtle")
    else:
        payload = read_moss_report(path, endpoint, required=require_bound_report)
        graph = Graph().parse(data=payload, format="turtle", publicID=path.resolve().as_uri())
    reports = reports_by_group(graph)
    if not dry_run and (None, MON.reportOnly, Literal(True)) in graph:
        raise ValueError("Catalog-wide reports are report-only and cannot be published to MOSS")
    counts = {}
    for group, incoming in sorted(reports.items()):
        if dry_run:
            counts[group] = len(set(incoming.subjects()))
            continue
        existing = read_entry(group, MODULE, allow_missing=True, endpoint=endpoint)
        counts[group] = append_observations(existing, incoming)
        if counts[group]:
            save_entry(group, MODULE, existing, endpoint=endpoint)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="Local monitoring report in Turtle")
    parser.add_argument("--endpoint", help="Override the configured MOSS origin for an explicit staging run")
    parser.add_argument("--require-bound-report", action="store_true", help="Require the saved MOSS origin to match")
    parser.add_argument("--publish", action="store_true", help="Write to MOSS after validating the report")
    args = parser.parse_args()
    counts = publish_report(args.report, endpoint=args.endpoint, dry_run=not args.publish,
                            require_bound_report=args.require_bound_report)
    mode = "published" if args.publish else "validated (dry run)"
    print(f"{mode}: {sum(counts.values())} monitoring records across {len(counts)} KG entries")


if __name__ == "__main__":
    main()
