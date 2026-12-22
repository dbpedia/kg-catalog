# Distribution monitoring data contract

## Resolve the published registration

Select the latest published version of each pilot artifact using the catalog size updater's version rule. Weekly catalog-wide access and manual catalog-wide access dry runs apply the same rule across Databus catalog artifacts and probe only distributions marked `active` in YAML. Daily integrity and manual catalog-wide integrity dry runs use the same release and active-file selection. Integrity ordering uses previous attempts for the exact registration, including the expected checksum. An explicit historical check starts with the requested version IRI instead. Query Databus for the published group, artifact, version label, and `dcat:distribution` IRIs, then read each part's `databus:file`, `dcat:downloadURL`, and `databus:sha256sum`.

The version IRI and label identify the exact YAML release. Within that release, match each provider URL to exactly one YAML distribution. Require one corresponding published part and file IRI per URL and complete coverage of the YAML release. Report missing, conflicting, or ambiguous mappings for review before checking the release. Use the actual part and file IRIs returned by Databus. The publisher's input fragments such as `#e1` may differ from published fragments such as `#citation-data.nt.zip`. A URL can be reused across releases.

Compare digests case-insensitively and use the YAML SHA-256 as the expected value. Missing, invalid, or conflicting digests make the file ineligible for a full integrity check until the metadata is reconciled. A file with an otherwise unambiguous mapping remains eligible for an access probe. A syntactically valid placeholder can still produce a mismatch and needs maintainer review.

## Store one observation per executed check

Use the `distribution-monitoring` MOSS module under the Databus KG group IRI, separate from `kg-metadata`. The vocabulary prefix `mon:` is `https://kg-catalog.dbpedia.org/ns/monitoring#`.

| Predicate | Value |
| --- | --- |
| `rdf:type` | `mon:Check` for an executed check, `mon:Skip` for a scheduling decision |
| `mon:group` | Databus KG group IRI used to select the MOSS entry |
| `mon:version`, `mon:distribution`, `mon:file` | Exact published version, part, and Databus file IRIs |
| `mon:sourceUrl` | Registered provider IRI. Redirect destinations and credentials stay out of public evidence |
| `mon:publishedSha256` | Published checksum as a string, lowercase when valid and absent if missing. The version, part, file, source URL, and this value together identify the published registration checked |
| `mon:checkedAt` | UTC `xsd:dateTime` at which the check outcome was established |
| `mon:checkType`, `mon:outcome` | IRIs for check type and outcome |
| `mon:run`, `mon:method`, `mon:accessContext` | Workflow run IRI, HTTP method such as `GET`, and access context such as `mon:anonymous` |
| `mon:httpStatus`, `mon:bytesReceived` | HTTP status when available and observed byte count, including zero |
| `mon:expectedSha256`, `mon:computedSha256` | Lowercase checksum strings when available. Only store the computed checksum of a complete transfer |

Use `mon:access` and `mon:integrity` for check types. Access can return `mon:readable`. Integrity can return `mon:match` or `mon:mismatch`. Both can return `mon:unexpectedContent`, `mon:incompleteTransfer`, `mon:restricted`, `mon:notFound`, `mon:throttled`, `mon:timeout`, `mon:httpError`, or `mon:networkError`. Only `match` and `mismatch` identify a completed SHA-256 comparison. A check can carry a `mon:reason` literal such as `file-byte-limit` for an interrupted transfer.

Assign a unique observation IRI when the check is executed and persist it with the result. Replaying a write uses that IRI again. Repeating the check produces a new IRI and preserves the earlier outcome. A skip records its reason and decision time using `mon:reason` and `mon:decidedAt`. It has no `mon:checkedAt`. Keep the pilot history in the module.

## Provision and publish

Catalog-wide dry-run artifacts mark every check and skip with `mon:reportOnly true`. The publisher accepts those artifacts for offline validation and rejects publication of an artifact containing any marked record before accessing MOSS.

1. On an isolated staging MOSS instance, check `GET /modules/distribution-monitoring`. If it is absent, a MOSS administrator can send the [module descriptor](moss/distribution-monitoring.yml) as `text/yaml` to `POST /modules` using an account with `write-modules` permission. Confirm the returned ID and Turtle format. The monitor itself only needs permission to write monitoring entries for the catalog groups.
2. Save check results with `write_report(path, results, run_iri)` from `scripts/publish_distribution_observations.py`. Keep that Turtle report for replay. Validate it offline by running `python3 scripts/publish_distribution_observations.py /path/to/report.ttl`. This dry run performs no MOSS reads or writes.
3. Use a staging report for an approved test group. Set the scoped custom staging entry credential as `MOSS_STAGING_API_KEY` and run `python3 scripts/publish_distribution_observations.py /path/to/report.ttl --endpoint "$MOSS_STAGING_URL" --publish`. Read the group entry and run the [example SPARQL query](#query-the-latest-results-independently) anonymously against staging with the test registration. Publish the exact same report again and confirm that it adds zero observations. Publish a second report with a different observation IRI for the same file and confirm both are queryable.

The monitoring collector records the origin and SHA-256 of its Turtle report in the adjacent `observations.moss-origin.json`. Keep both files together. The Actions publish job uses the target selected for history reads and checks the origin and report checksum before writing. Production publication requires this record.

The publisher reads and saves each whole entry through the shared MOSS helper. It preserves existing observations and unrelated triples. If a save acknowledgment is lost, retry the same report. An existing observation with the same ID and payload needs no save. A conflicting payload for the same ID stops publication so it can be investigated. The Actions publish job uses the catalog's shared MOSS writer queue. See the [operations guide](operations.md#distribution-monitoring) for dry runs and replay.

## Run bounded HTTP checks

The checker uses anonymous GET requests and follows at most five HTTP redirects. It checks the destination before each request and blocks Databus hosts that serve counted file redirects. Access requests read at most 1,024 bytes by default, including when a server ignores the range. Full checks request the identity HTTP representation and hash file bytes without decoding or saving the dump.

Use the registered YAML size to decide whether to start a full check. An absent, invalid, or one-byte fallback size leaves the file eligible for an access probe. A transfer with a valid `Content-Length` or complete chunked framing can be compared even if the registered size differs. At the byte cap, a chunked check can confirm the end of the transfer by reading only framing. Invalid framing or reaching a cap before completion records an incomplete transfer. For a response delimited only by connection closure, require a clean EOF and the registered byte count.

Checks share the configured 10 GB batch budget and full checks have a 2 GB per-file limit. These limits count response body bytes read by the application, including failed attempts. HTTP headers and bytes already sent by the peer that the application did not read are outside this accounting. An explicit retry is a new check and uses the same remaining budget. The checker uses a socket timeout and a wall-clock deadline, runs sequentially in the Linux runner's main thread, and ends the batch's download window before its configured time reserve for publication.

## Evidence from existing bulk manifests

The October test manifests include per-file URL, processed time, result, checksum, and size for recorded successes. Some runs have an operation-level error with no file rows. The DSKG manifest from `20261023T161350Z` has a successful RDF download row and a separate group-level connection error. The successful row points to the Zenodo provider URL, gives 92,987,541 bytes, and carries the same digest as the current RDF registration. It lacks the exact published version, part, and Databus file identifiers. The live Databus join helps explain this row, but current metadata cannot prove what release was selected at run time.

Use such rows for fixtures or manual investigation. To reuse a row as a dated integrity observation, require a contemporaneous inventory or equivalent evidence of the exact registration and an explicit completed comparison with the registered checksum. An operation-level error or aggregate count supplies no file outcome. Preserve the historically reported OpenCitations mismatch in issue #112 as investigation evidence while download completeness remains open.

## Query the latest results independently

The [frontend SPARQL example](queries/latest-distribution-observations.rq) uses the synthetic
development MOSS fixture for issue #115. Substitute the current version, distribution, file,
source URL, and normalized published checksum from Databus in each subquery. For a missing
published checksum, replace each `?observation mon:publishedSha256 "…" .` triple pattern with
`FILTER NOT EXISTS { ?observation mon:publishedSha256 ?published }`.

The query returns the latest access check, latest integrity attempt, and last completed
checksum comparison independently. An observation that has never been recorded returns no row.
The [offline Turtle fixture](../tests/fixtures/distribution-monitoring.ttl) contains synthetic
records for the Monday match, Friday access check, Saturday timeout, an earlier access check,
and a separate skip decision. Load it into an in-memory RDF graph and compare the query output
with the [expected results](../tests/fixtures/distribution-monitoring-expected.json).
