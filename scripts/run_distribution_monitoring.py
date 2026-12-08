"""Collect a bounded catalog monitoring report without writing to MOSS."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
from html import escape
from pathlib import Path
import re

import requests
import yaml
from rdflib import Literal, URIRef
from rdflib.exceptions import ParserError
from rdflib.namespace import RDF

from distribution_checks import CheckLimits, CheckResult, CheckSkip, DownloadChecks
from distribution_inventory import read_releases, reconcile_version
from moss_entry import read_entry
from publish_distribution_observations import MODULE, MON, write_report
from update_kg_sizes import CATALOG, complete_rows, latest, term


ROOT = Path(__file__).resolve().parents[1]
SCHEDULES = {"17 4 * * 1": "access", "47 5 1 * *": "integrity"}
OPENCITATIONS = f"{CATALOG}/opencitations-index/citation-data"
PILOT = (
    f"{CATALOG}/hello-world/chucks-data",
    f"{CATALOG}/open-english-wordnet/english-wordnet",
    f"{CATALOG}/open-english-wordnet/english-wordnet-plus",
    OPENCITATIONS,
)
VERSION_RE = re.compile(re.escape(CATALOG) + r"/([a-zA-Z0-9][a-zA-Z0-9_-]*)/[^/#?\s<>]+/[^/#?\s<>]+")
UNEXPECTED_ACCESS = {"notFound", "timeout", "unexpectedContent", "httpError", "networkError",
                     "incompleteTransfer"}


def pilot_versions():
    values = " ".join(URIRef(artifact).n3() for artifact in PILOT)
    query = f"""
SELECT DISTINCT ?artifact ?version ?label WHERE {{
  VALUES ?artifact {{ {values} }}
  ?version a db:Version ; db:artifact ?artifact .
  OPTIONAL {{ ?version dct:hasVersion ?label }}
}}"""
    releases = defaultdict(dict)
    problems = {}
    for row in complete_rows(query, "artifact version label"):
        artifact = term(row, "artifact", "uri")
        version = term(row, "version", "uri")
        if artifact not in PILOT:
            raise ValueError("Databus returned an artifact outside the requested pilot")
        if (version.rpartition("/")[0] != artifact or not VERSION_RE.fullmatch(version)
                or "label" not in row):
            problems[artifact] = "incomplete release metadata"
            continue
        label = term(row, "label", "literal")
        if releases[artifact].setdefault(version, label) != label:
            problems[artifact] = "conflicting release labels"
    selected = []
    for artifact in PILOT:
        if artifact not in problems:
            if not releases[artifact]:
                problems[artifact] = "no registered releases found"
                continue
            try:
                selected.append(latest(artifact, releases[artifact]))
            except ValueError:
                problems[artifact] = "latest registered release is ambiguous"
    return selected, problems


def resolve_targets(repo, version=None, distribution=None):
    if version is not None and not VERSION_RE.fullmatch(version):
        raise ValueError("Expected an exact version IRI in the DBpedia KG Catalog")
    if distribution is not None and (not version or distribution.rpartition("#")[0] != version):
        raise ValueError("A distribution target must belong to the supplied version")
    versions, problems = ([version], {}) if version else pilot_versions()
    rows = read_releases(versions)
    registrations = []
    for release in versions:
        kg = VERSION_RE.fullmatch(release)[1]
        try:
            with (repo / "knowledge-graphs" / kg / "metadata.yaml").open(encoding="utf-8") as source:
                metadata = yaml.safe_load(source)
            if not isinstance(metadata, dict):
                raise ValueError
            registrations.extend(reconcile_version(metadata, release, rows[release]))
        except (OSError, TypeError, KeyError, ValueError, yaml.YAMLError):
            problems[release] = "could not reconcile the Databus release with YAML"
    if distribution:
        registrations = [item for item in registrations if item.distribution == distribution]
        if not registrations and not problems:
            problems[version] = "distribution was not found in the selected release"
    return sorted(registrations, key=lambda item: (item.version, item.distribution)), problems


def previous_access(graph, result):
    """Find the preceding access observation for the same published registration."""
    reg = result.registration
    expected = {
        MON.version: URIRef(reg.version), MON.file: URIRef(reg.file), MON.sourceUrl: URIRef(reg.url),
        MON.group: URIRef(reg.group), RDF.type: MON.Check, MON.checkType: MON.access,
        MON.accessContext: MON.anonymous,
    }
    candidates = []
    for subject in graph.subjects(MON.distribution, URIRef(reg.distribution)):
        if not all((subject, predicate, obj) in graph for predicate, obj in expected.items()):
            continue
        digests = {str(digest) for digest in graph.objects(subject, MON.publishedSha256)}
        if digests != ({reg.published_sha256} if reg.published_sha256 is not None else set()):
            continue
        date = graph.value(subject, MON.checkedAt)
        if isinstance(date, Literal) and isinstance(date.value, datetime) and date.value.tzinfo is not None:
            if date.value < result.checked_at:
                candidates.append((date.value, subject))
    if not candidates:
        return None
    date, subject = max(candidates)
    return date, graph.value(subject, MON.run), graph.value(subject, MON.outcome)


def code(value):
    return "<code>" + escape(str(value).replace("\n", " ").replace("\r", " ")).replace("|", "&#124;") + "</code>"


def follow_up(results, run_iri, targeted):
    lines, histories = [], {}
    for result in results:
        if not isinstance(result, CheckResult):
            continue
        reg = result.registration
        details = f"{code(reg.distribution)} at {code(result.checked_at.isoformat())}"
        if result.outcome == "mismatch":
            lines.append(f"- SHA-256 mismatch for {details}. Expected {code(reg.expected_sha256)}, "
                         f"computed {code(result.computed_sha256)} ({result.bytes_received:,} bytes).")
        if result.check_type != "access" or result.outcome not in UNEXPECTED_ACCESS:
            continue
        if targeted and result.outcome == "notFound":
            lines.append(f"- Targeted check found no file for {details}. Confirm publisher retention before outreach.")
            continue
        if reg.group not in histories:
            try:
                histories[reg.group] = read_entry(reg.group, MODULE, allow_missing=True)
            except (OSError, ValueError, SyntaxError, ParserError, requests.RequestException):
                histories[reg.group] = None
                lines.append(f"- Previous MOSS access history unavailable for {code(reg.group)}.")
        history = histories[reg.group]
        previous = previous_access(history, result) if history is not None else None
        if previous:
            date, previous_run, outcome = previous
            if (isinstance(previous_run, URIRef) and previous_run != URIRef(run_iri)
                    and outcome in {MON[name] for name in UNEXPECTED_ACCESS}):
                lines.append(f"- Repeated access failure for {details} ({code(result.outcome)}, "
                             f"{result.bytes_received:,} bytes). Previous check: "
                             f"{code(str(outcome).rsplit('#', 1)[-1])} at {code(date.isoformat())}.")
    return lines


def write_summary(path, results, problems, checker, mode, run_iri, dry_run, targeted):
    lines = [
        "## KG distribution monitoring", "",
        f"Mode: **{mode}**. Scope: **{'targeted release' if targeted else 'pilot'}**. "
        + ("Dry run (MOSS publication disabled)." if dry_run else "Report prepared for the MOSS publish job."),
        f"Bytes read: **{checker.bytes_received:,}** / **{checker.limits.batch_bytes:,}**. "
        f"Integrity limit per file: **{checker.limits.file_bytes:,} bytes**.", "",
        "| Release | Distribution | Check time or skip decision (UTC) | Result | Bytes read |",
        "| --- | --- | --- | --- | ---: |",
    ]
    for result in results:
        reg = result.registration
        if isinstance(result, CheckSkip):
            time = result.decided_at
            outcome, count = f"Skipped: {result.reason}", "—"
        else:
            time = result.checked_at
            outcome, count = result.outcome, f"{result.bytes_received:,}"
        lines.append(f"| {code(reg.version)} | {code(reg.distribution)} | {code(time.isoformat())} "
                     f"| {code(outcome)} | {count} |")
    if problems:
        lines += ["", "### Inventory issues", ""]
        lines.extend(f"- {code(target)}: {code(problem)}" for target, problem in sorted(problems.items()))
    notes = follow_up(results, run_iri, targeted)
    lines += ["", "### Maintainer review", ""]
    lines.extend(notes or ["No follow-up candidates in this run."])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def collect(repo, output, mode, run_iri, *, version=None, distribution=None, limits=CheckLimits(), dry_run=True):
    output.mkdir(parents=True, exist_ok=True)
    checker = DownloadChecks(limits)
    results = []
    try:
        registrations, problems = resolve_targets(repo, version, distribution)
    except (OSError, ValueError, requests.RequestException):
        write_summary(output / "summary.md", results, {"Databus": "could not resolve requested registrations"},
                      checker, mode, run_iri, dry_run, version is not None)
        raise
    report = output / "observations.ttl"
    for reg in registrations:
        if mode == "access":
            result = checker.check_access(reg)
        elif not version and reg.version.rpartition("/")[0] == OPENCITATIONS:
            result = CheckSkip(reg, mode, datetime.now(timezone.utc), "pilot-access-only")
        else:
            result = checker.check_integrity(reg)
        results.append(result)
        write_report(report, results, run_iri)
    write_summary(output / "summary.md", results, problems, checker, mode, run_iri, dry_run, version is not None)
    if not results:
        raise ValueError("No monitoring records produced. See the run summary.")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    trigger = parser.add_mutually_exclusive_group(required=True)
    trigger.add_argument("--mode", choices=("access", "integrity"))
    trigger.add_argument("--schedule", choices=tuple(SCHEDULES))
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--run-iri", required=True)
    parser.add_argument("--version", help="Exact catalog Databus version IRI")
    parser.add_argument("--distribution", help="Exact distribution IRI within --version")
    parser.add_argument("--file-bytes", type=int, default=CheckLimits.file_bytes)
    parser.add_argument("--batch-bytes", type=int, default=CheckLimits.batch_bytes)
    parser.add_argument("--publish-enabled", action="store_true", help="Mark the report for the separate publisher")
    args = parser.parse_args()
    if args.schedule and (args.version or args.distribution):
        parser.error("Scheduled runs use the configured pilot targets")
    limits = CheckLimits(file_bytes=args.file_bytes, batch_bytes=args.batch_bytes)
    collect(args.repo, args.output, args.mode or SCHEDULES[args.schedule], args.run_iri,
            version=args.version, distribution=args.distribution, limits=limits,
            dry_run=not args.publish_enabled)


if __name__ == "__main__":
    main()
