"""Collect a bounded catalog monitoring report without writing to MOSS."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html import escape
from pathlib import Path
import re
from time import monotonic
from urllib.parse import urlsplit

import requests
import yaml
from rdflib import Literal, URIRef
from rdflib.exceptions import ParserError
from rdflib.namespace import RDF

from distribution_checks import CheckLimits, CheckResult, CheckSkip, DownloadChecks
from distribution_inventory import MissingYamlRegistration, read_releases, reconcile_version
from moss_entry import read_entry
from moss_target import bind_report_origin, moss_origin
from publish_distribution_observations import MODULE, MON, write_report
from update_kg_sizes import CATALOG, complete_rows, latest, term, version_inventory


ROOT = Path(__file__).resolve().parents[1]
WEEKLY_ACCESS = "17 4 * * 1"
SCHEDULES = {WEEKLY_ACCESS: "access", "47 5 * * *": "integrity"}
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


def catalog_versions():
    groups, artifacts = version_inventory()
    problems = {group: "no registered releases found" for group in groups.keys() - {kg for kg, _ in artifacts}}
    selected = []
    for (_, artifact), releases in sorted(artifacts.items()):
        if not all(VERSION_RE.fullmatch(version) for version in releases):
            problems[artifact] = "invalid catalog version IRI"
            continue
        try:
            selected.append(latest(artifact, releases))
        except ValueError:
            problems[artifact] = "latest registered release is ambiguous"
    return selected, problems


def resolve_targets(repo, version=None, distribution=None, *, catalog_wide=False):
    if version is not None and not VERSION_RE.fullmatch(version):
        raise ValueError("Expected an exact version IRI in the DBpedia KG Catalog")
    if distribution is not None and (not version or distribution.rpartition("#")[0] != version):
        raise ValueError("A distribution target must belong to the supplied version")
    if catalog_wide:
        versions, problems = catalog_versions()
        # Keep SPARQL GET URLs within endpoint limits.
        rows = {}
        for start in range(0, len(versions), 25):
            rows.update(read_releases(versions[start:start + 25]))
    else:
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
        except MissingYamlRegistration as error:
            problems[release] = str(error) if catalog_wide else "could not reconcile the Databus release with YAML"
        except (OSError, TypeError, KeyError, ValueError, yaml.YAMLError):
            problems[release] = "could not reconcile the Databus release with YAML"
    if distribution:
        registrations = [item for item in registrations if item.distribution == distribution]
        if not registrations and not problems:
            problems[version] = "distribution was not found in the selected release"
    return sorted(registrations, key=lambda item: (item.version, item.distribution)), problems, len(versions)


def previous_check(graph, reg, kind, before):
    """Find the preceding check for the same registration."""
    expected = {
        MON.version: URIRef(reg.version), MON.file: URIRef(reg.file), MON.sourceUrl: URIRef(reg.url),
        MON.group: URIRef(reg.group), RDF.type: MON.Check, MON.checkType: MON[kind],
        MON.accessContext: MON.anonymous,
    }
    candidates = []
    for subject in graph.subjects(MON.distribution, URIRef(reg.distribution)):
        if not all((subject, predicate, obj) in graph for predicate, obj in expected.items()):
            continue
        digests = {str(digest) for digest in graph.objects(subject, MON.publishedSha256)}
        if digests != ({reg.published_sha256} if reg.published_sha256 is not None else set()):
            continue
        if kind == "integrity" and str(graph.value(subject, MON.expectedSha256)) != reg.expected_sha256:
            continue
        date = graph.value(subject, MON.checkedAt)
        if isinstance(date, Literal) and isinstance(date.value, datetime) and date.value.tzinfo is not None:
            if date.value < before:
                candidates.append((date.value, subject))
    if not candidates:
        return None
    date, subject = max(candidates)
    return date, graph.value(subject, MON.run), graph.value(subject, MON.outcome)


def integrity_queue(registrations, checker, *, endpoint=None):
    """Keep unknown history out of the rotation and put unchecked registrations first."""
    endpoint = moss_origin() if endpoint is None else endpoint
    excluded = {}
    groups = defaultdict(list)
    for reg in registrations:
        reason = checker.integrity_exclusion(reg) if reg.active else "not-active-in-yaml"
        if reason:
            excluded[reg.distribution] = reason
        else:
            groups[reg.group].append(reg)

    def history(group):
        try:
            return read_entry(group, MODULE, allow_missing=True, endpoint=endpoint)
        except (OSError, ValueError, SyntaxError, ParserError, requests.RequestException):
            return None

    before = datetime.now(timezone.utc)
    dates = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for group, graph in zip(groups, pool.map(history, groups)):
            for reg in groups[group]:
                if graph is None:
                    excluded[reg.distribution] = "integrity-history-unavailable"
                else:
                    previous = previous_check(graph, reg, "integrity", before)
                    dates[reg.distribution] = previous[0] if previous else None

    eligible = [reg for reg in registrations if reg.distribution in dates]
    eligible.sort(key=lambda reg: (dates[reg.distribution] is not None, dates[reg.distribution],
                                   reg.version, reg.distribution))
    return eligible + [reg for reg in registrations if reg.distribution in excluded], excluded


def code(value):
    return "<code>" + escape(str(value).replace("\n", " ").replace("\r", " ")).replace("|", "&#124;") + "</code>"


def follow_up(results, run_iri, targeted, *, endpoint=None):
    endpoint = moss_origin() if endpoint is None else endpoint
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
                histories[reg.group] = read_entry(reg.group, MODULE, allow_missing=True, endpoint=endpoint)
            except (OSError, ValueError, SyntaxError, ParserError, requests.RequestException):
                histories[reg.group] = None
                lines.append(f"- Previous MOSS access history unavailable for {code(reg.group)}.")
        history = histories[reg.group]
        previous = previous_check(history, reg, "access", result.checked_at) if history is not None else None
        if previous:
            date, previous_run, outcome = previous
            if (isinstance(previous_run, URIRef) and previous_run != URIRef(run_iri)
                    and outcome in {MON[name] for name in UNEXPECTED_ACCESS}):
                lines.append(f"- Repeated access failure for {details} ({code(result.outcome)}, "
                             f"{result.bytes_received:,} bytes). Previous check: "
                             f"{code(str(outcome).rsplit('#', 1)[-1])} at {code(date.isoformat())}.")
    return lines


def download_host(url):
    try:
        return urlsplit(url).hostname or "unknown"
    except ValueError:
        return "unknown"


def catalog_summary(results, problems, selected_count, elapsed, mode):
    skips = Counter(result.reason for result in results if isinstance(result, CheckSkip))
    checks = [result for result in results if isinstance(result, CheckResult)]
    success = "readable" if mode == "access" else "match"
    success_label = "readable" if mode == "access" else "matched"
    failures = Counter((download_host(result.registration.url), result.outcome)
                       for result in checks if result.outcome != success)
    lines = [f"Runtime: **{elapsed:.1f} s** (inventory, probes, and Turtle report)."]
    if selected_count is None:
        return lines + ["Catalog coverage unavailable."]
    reconciled = len({result.registration.version for result in results})
    active_count = len(results) - skips["not-active-in-yaml"]
    lines += [
        f"Coverage: **{reconciled:,} / {selected_count:,}** selected latest releases reconciled "
        f"across **{len({result.registration.group for result in results}):,}** KGs. "
        f"Inventory issues: **{len(problems):,}**.",
        f"Distributions: **{len(results):,}** reconciled, **{active_count:,}** active, "
        f"**{len(checks):,}** checked, **{len(checks) - sum(failures.values()):,}** {success_label}, "
        f"**{sum(failures.values()):,}** failed, **{sum(skips.values()):,}** skipped.",
    ]
    if mode == "integrity":
        deferred = skips["batch-byte-limit"] + skips["batch-time-limit"]
        lines.append(f"Run budget: **{deferred:,}** eligible distributions deferred "
                     f"({skips['batch-byte-limit']:,} by bytes, {skips['batch-time-limit']:,} by time).")
    if problems:
        lines += ["", "### Inventory issues by reason", ""]
        lines.extend(f"- {code(reason)}: {count:,}"
                     for reason, count in sorted(Counter(problems.values()).items()))
    if skips:
        lines += ["", "### Skips by reason", ""]
        lines.extend(f"- {code(reason)}: {count:,}" for reason, count in sorted(skips.items()))
    lines += ["", "### Failures by registered download host", ""]
    if failures:
        lines += ["| Host | Outcome | Count |", "| --- | --- | ---: |"]
        lines.extend(f"| {code(host)} | {code(outcome)} | {count:,} |"
                     for (host, outcome), count in sorted(failures.items()))
    else:
        lines.append(f"No failed {mode} checks.")
    return lines


def write_summary(path, results, problems, checker, mode, run_iri, dry_run, targeted, *,
                  catalog_wide=False, scheduled=False, selected_count=None, elapsed=0, endpoint=None):
    scope = "catalog-wide" if catalog_wide else "targeted release" if targeted else "pilot"
    publication = "Dry run (MOSS publication disabled)." if dry_run else "Report prepared for the MOSS publish job."
    if catalog_wide and not scheduled:
        publication = "Report-only catalog-wide run. Changing `dry_run` alone does not enable publication."
    lines = [
        "## KG distribution monitoring", "",
        f"Mode: **{mode}**. Scope: **{scope}**. {publication}",
        f"Bytes read: **{checker.bytes_received:,}** / **{checker.limits.batch_bytes:,}**. "
        + (f"Access limit per probe: **{checker.limits.probe_bytes:,} bytes**." if catalog_wide and mode == "access"
           else f"Integrity limit per file: **{checker.limits.file_bytes:,} bytes**."),
    ]
    if catalog_wide:
        lines += catalog_summary(results, problems, selected_count, elapsed, mode)
    lines += [
        "", "### Distribution results", "",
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
    if not catalog_wide or mode == "integrity":
        notes = follow_up(results, run_iri, targeted, endpoint=endpoint)
        lines += ["", "### Maintainer review", ""]
        lines.extend(notes or ["No follow-up candidates in this run."])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def collect(repo, output, mode, run_iri, *, version=None, distribution=None, limits=CheckLimits(),
            dry_run=True, catalog_wide=False, schedule=None):
    endpoint = moss_origin()
    if schedule is not None:
        if schedule not in SCHEDULES or any(value is not None for value in (mode, version, distribution)) or catalog_wide:
            raise ValueError("A scheduled run requires a configured schedule without manual inputs")
        mode = SCHEDULES[schedule]
        catalog_wide = True
    if catalog_wide:
        if mode not in {"access", "integrity"} or version is not None or distribution is not None:
            raise ValueError("Catalog-wide mode requires access or integrity without a version or distribution target")
        if schedule is None and not dry_run:
            raise ValueError("Manual catalog-wide mode cannot publish to MOSS")
        if mode == "access" and limits.probe_bytes > CheckLimits.probe_bytes:
            raise ValueError("Catalog-wide access probes are capped at 1,024 bytes")
    started = monotonic()
    output.mkdir(parents=True, exist_ok=True)
    checker = DownloadChecks(limits)
    results = []
    try:
        registrations, problems, selected_count = resolve_targets(repo, version, distribution,
                                                                   catalog_wide=catalog_wide)
    except (OSError, ValueError, requests.RequestException):
        write_summary(output / "summary.md", results, {"Databus": "could not resolve requested registrations"},
                      checker, mode, run_iri, dry_run, version is not None,
                      catalog_wide=catalog_wide, scheduled=schedule is not None, elapsed=monotonic() - started,
                      endpoint=endpoint)
        raise
    exclusions = {}
    if catalog_wide and mode == "integrity":
        registrations, exclusions = integrity_queue(registrations, checker, endpoint=endpoint)
    report = output / "observations.ttl"
    for index, reg in enumerate(registrations):
        if reg.distribution in exclusions:
            result = CheckSkip(reg, mode, datetime.now(timezone.utc), exclusions[reg.distribution])
        elif catalog_wide and not reg.active:
            result = CheckSkip(reg, mode, datetime.now(timezone.utc), "not-active-in-yaml")
        elif mode == "access":
            result = checker.check_access(reg)
        elif not catalog_wide and not version and reg.version.rpartition("/")[0] == OPENCITATIONS:
            result = CheckSkip(reg, mode, datetime.now(timezone.utc), "pilot-access-only")
        else:
            result = checker.check_integrity(reg)
        results.append(result)
        # Keep intermediate reports without reserializing the whole catalog after every probe.
        if not catalog_wide or index % 25 == 0 or index == len(registrations) - 1:
            write_report(report, results, run_iri, report_only=catalog_wide and dry_run)
            bind_report_origin(report, endpoint)
    write_summary(output / "summary.md", results, problems, checker, mode, run_iri, dry_run, version is not None,
                  catalog_wide=catalog_wide, scheduled=schedule is not None, selected_count=selected_count,
                  elapsed=monotonic() - started, endpoint=endpoint)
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
    parser.add_argument("--catalog-wide", action="store_true", help="Dry-run access or integrity for the entire catalog")
    parser.add_argument("--version", help="Exact catalog Databus version IRI")
    parser.add_argument("--distribution", help="Exact distribution IRI within --version")
    parser.add_argument("--file-bytes", type=int, default=CheckLimits.file_bytes)
    parser.add_argument("--batch-bytes", type=int, default=CheckLimits.batch_bytes)
    parser.add_argument("--integrity-dry-run-bytes", type=int, help="Lower batch byte limit for manual catalog-wide integrity")
    parser.add_argument("--publish-enabled", action="store_true", help="Mark the report for the separate publisher")
    args = parser.parse_args()
    if args.schedule and (args.version or args.distribution or args.catalog_wide):
        parser.error("Scheduled runs use their configured scope without manual inputs")
    batch_bytes = args.batch_bytes
    if args.integrity_dry_run_bytes is not None:
        if not (args.catalog_wide and args.mode == "integrity" and not args.publish_enabled):
            parser.error("--integrity-dry-run-bytes requires a manual catalog-wide integrity dry run")
        if not 0 < args.integrity_dry_run_bytes <= batch_bytes:
            parser.error("--integrity-dry-run-bytes must be positive and within the configured batch budget")
        batch_bytes = args.integrity_dry_run_bytes
    limits = CheckLimits(file_bytes=args.file_bytes, batch_bytes=batch_bytes)
    collect(args.repo, args.output, args.mode, args.run_iri,
            version=args.version, distribution=args.distribution, limits=limits,
            dry_run=not args.publish_enabled, catalog_wide=args.catalog_wide, schedule=args.schedule)


if __name__ == "__main__":
    main()
