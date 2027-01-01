# Operations and maintainer runbook

This guide is for maintainers operating the GitHub-based KG Catalog automation. It is not a guide for deploying the Databus or MOSS servers themselves; refer to their own repositories for that infrastructure.

## Operating model

The catalog's metadata and automation live in [dbpedia/kg-catalog](https://github.com/dbpedia/kg-catalog). The website lives in [dbpedia/kg-catalog-web](https://github.com/dbpedia/kg-catalog-web), a separate static frontend. The processing workflows depend on GitHub Actions, Databus, MOSS, and external dataset download URLs.

Primary maintenance activities are validating contributions, reviewing PRs, checking scheduled workflows, responding to publication failures, and verifying monthly metadata releases.

## Required access

- **Repository:** Permission to review/merge pull requests and read GitHub Actions logs.
- **Actions:** Permission to run workflows manually; appropriate GitHub Actions permissions enabled for commits/PRs/workflow dispatch and releases.
- **Databus:** `KNOWLEDGE_GRAPH_CATALOG` secret, holding the API key for the `knowledge-graph-catalog` Databus account.
- **MOSS:** `MOSS_KG_CATALOG` for development writes and `MOSS_KG_CATALOG_PROD` for production writes. Both are Actions secrets.
- **Additional integration:** Some workflows expose `DEUTSCHE_NATBIB`, although current KG YAML records use the Databus `knowledge-graph-catalog` account.

**Never** put tokens in source-controlled files, tickets, screenshots, or logs. Rotate keys according to service procedures if a secret is exposed.

## MOSS target and cutover

`KG_CATALOG_MOSS_TARGET` selects `development` or `production` in Actions and
as an environment variable for local scripts. Unset selects development, which
remains the active instance. Invalid values stop the workflow. The corresponding
origins are `https://moss.dev.dbpedia.link` and `https://moss.mods.dbpedia.org`.
The workflows resolve the target once and scope the selected credential to
MOSS write steps. Both service keys stay out of scripts, command arguments,
reports and logs.

Development signals an absent entry with HTTP 404. On production, a HTTP 200
empty HAL collection must identify the exact requested entry and its raw
content URL must return HTTP 404. The caller must allow creation before this
is treated as absence. Unexpected responses stop the affected write. Inspect
the stored entry before retrying an ambiguous save.
[Compatibility evidence](https://github.com/dbpedia/kg-catalog/issues/149#cleanup-and-subtask-1-completion)

Before a later, separately approved cutover, reconcile metadata and monitoring
history, verify current statistics and a snapshot candidate, and account for
queued writers and saved monitoring reports. Switch backend readers and writers
together. For rollback, pause production writes, preserve and reconcile
post-cutover changes, restore the development target, then verify readback.
Changing the target does not move data or undo writes.

For read-only diagnostics in the repository helper, use `moss-dev` or
`moss-prod` with the named catalog-size, KG-size and monitoring queries.

## Where to inspect status

| What | Where |
| --- | --- |
| Submission processing | [Validate New KG Submission workflow](https://github.com/dbpedia/kg-catalog/actions/workflows/validate-new-kg.yml) and Issue comments |
| Publication | [Check URLs & Publish Knowledge Graphs workflow](https://github.com/dbpedia/kg-catalog/actions/workflows/check_and_publish.yml) |
| New-release detection | [Daily KG Release Check workflow](https://github.com/dbpedia/kg-catalog/actions/workflows/daily_check.yml) |
| MOSS enrichment | [Update KG catalog sizes workflow](https://github.com/dbpedia/kg-catalog/actions/workflows/update_kg_sizes.yml) |
| Distribution monitoring | [Monitor KG distribution downloads workflow](https://github.com/dbpedia/kg-catalog/actions/workflows/monitor_distributions.yml) |
| Monthly snapshots | [Monthly metadata release workflow](https://github.com/dbpedia/kg-catalog/actions/workflows/monthly-metadata-release.yml) |
| Public catalog | https://kg-catalog.dbpedia.org/ |
| Published Databus entries | https://databus.dbpedia.org/knowledge-graph-catalog |
| GitHub Releases | https://github.com/dbpedia/kg-catalog/releases |

A green GitHub Action does not guarantee that all external KGs are downloadable. Particularly, the daily update driver catches and logs individual KG script failures without necessarily failing the job.

## Triaging community pull requests

Prepare a dedicated backend checkout **before starting Codex**. The operator should obtain the exact commit from a maintainer approval, verify that it came from the trusted `dbpedia/kg-catalog` repository, and create a fresh detached worktree from that commit. Run these commands from a trusted backend clone, with `TRIAGE_DIR` set to a new directory under a trusted parent outside any contributor worktree.

```sh
git worktree add --detach "$TRIAGE_DIR" "$APPROVED_COMMIT"
git -C "$TRIAGE_DIR" rev-parse HEAD
git -C "$TRIAGE_DIR" status --porcelain --untracked-files=all --ignored
```

Confirm HEAD matches the approved full SHA and the fresh checkout status output is empty. Use a trusted Codex profile and trusted parent directories. Check for local or inherited instruction overrides, alternate Skill copies, and symlinks in the config, Skill, and policy paths. Before opening the new Codex session, run the installed read helper’s `github-read backend preflight` from that checkout in a trusted terminal. Proceed only after policy verification succeeds, then start a new Codex session rooted at the approved checkout. Keep that checkout pinned and dedicated to triage, with the checkpoint as its routine local change. Read community branches and PRs through GitHub as data. Use the approved checkout for Skill instructions, policy, references and scripts.

Use the separately reviewed [trusted GitHub read helper](contribution-github-reads.md) and its fixed backend commands. Invoke `$contribution-manager triage` for routine dry runs. The report covers contribution types, review needs, sensitive changes, overlap, and proposed labels. Repeat from the same trusted checkout to compare against the locally recorded complete scan. A fresh worktree starts with a fresh baseline.

For approved live additions, use `$contribution-manager triage --apply`, a separately reviewed plan-capable [PR label helper](contribution-pr-labels.md), and one-time approval for each exact write. When the plan requires an operator decision on comments, confirm the exact plan digest after reviewing their context. A missing or older helper leaves the operational session in dry-run mode.

Develop and test the Skill in a separate feature checkout with fixtures and mocked writes. Review changes there before approving a revision for an operational checkout. Use the development checkout only for development, validation, and offline behavior exercises.

## Checking registered volume

From the repository root, run `python3 -B -m unittest discover -s tests -v` with requests, rdflib and PyYAML installed. These tests are offline. For a live read-only check use `python3 scripts/update_kg_sizes.py --dry-run`. It prints selected version IRIs, individual sizes, the catalog sum, metadata coverage and one-byte review candidates. It requires access to Databus and no MOSS credentials.

Compare the exact byte counts before rounding. Investigate ambiguous release labels, cardinality mismatches and incomplete endpoint responses before retrying. Failed computation prevents all size saves. MOSS saves entries individually: after a publication failure, inspect the failed entry and rerun to reconcile earlier successful saves. The catalog save runs last. A concurrent writer outside the shared GitHub workflow queue can still race a read/modify/save.

The metadata and size workflows and the distribution monitoring publish job share a GitHub Actions writer queue. The monitoring checks run outside that queue. GitHub allows up to 100 pending runs with `queue: max` and can cancel further arrivals. External applications and local publishers operate outside this queue. MOSS replaces whole entries and provides no cross-entry transaction in this workflow. An external concurrent edit between read and save can be overwritten.

A successful save requires HTTP 200 and MOSS’s JSON success message with the expected resource/module Turtle storage path. Redirects are rejected. If confirmation is lost or invalid, the service may already have stored the entry. Inspect it and rerun: equivalent graphs or owned values skip a repeat save. The frequency step attempts the remaining groups after an individual failure and reports failure at the end.

## Routine checks

**After a merged metadata change:**

1. Verify that the change appears on `main` under the expected KG directory.
2. Inspect the publication workflow outcome; look for requested Databus/MOSS publication and any updated YAML statuses/flags.
3. Verify the Databus group URI and relevant published version metadata.
4. Verify relevant MOSS values and the website entry.
5. If metadata differs across systems, investigate before triggering a rerun; external publication and YAML commits are not atomic.

**Weekly:** Review failed or suspicious daily-release checks, distribution URL errors, and any direct pull requests that may not have received automated checks. Review the hourly MOSS-enrichment workflow for repeated service errors.

**Monthly:** Inspect the candidate/published metadata snapshot, verify source coverage and checksum, and review release-notes accuracy. Check that GitHub release archive contents agree with the expected source revision.

## Safe local metadata checks

Use an isolated Python environment if preferred. For checks that do **not** publish to external services:

```bash
python3 -m pip install 'PyYAML>=6,<7'
python3 -B scripts/check_catalog.py
```

The command reuses the YAML exporter with a temporary output directory that it always removes, so there is no output path to choose or clean up. It makes no network requests and exits nonzero on failure. This confirms YAML parsing and directory/ID matching, but not all required metadata fields, URLs, or external service behavior. For scripts involving SPARQL/RDF, `requests` and `rdflib` are commonly required; check the specific script and workflow before running.

Avoid calling publisher or removal scripts directly during routine verification: they may mutate external systems.

## Troubleshooting guide

| Symptom | Check | Recovery principle |
| --- | --- | --- |
| New KG Issue does not generate PR | `new-kg` label, validation comment, workflow run, bot PR permissions | Correct the issue; rerun or investigate permissions; do not bypass review |
| Duplicate KG ID accepted | `validate_new_kg.py` currently checks `kgs/` rather than `knowledge-graphs/` | Fix validator; inspect for collisions before merging |
| Direct PR lacks validation result | No dedicated `pull_request` validation workflow currently configured | Manually validate YAML and structure; add PR CI as a future improvement |
| Dataset remains `pending`/`error` | URL HEAD status, redirects, publisher restrictions, network, `status` field | Correct or verify the URL; do not mark `active` without evidence |
| Databus publish fails | API key, account, Databus response, distribution checksum/size, endpoint availability | Restore access and fix metadata; rerun only after identifying partial publications |
| MOSS publish fails | `MOSS_KG_CATALOG`, endpoint, Turtle payload, service availability | Verify the recorded target matches the intended instance and reconcile state before rerun |
| Daily workflow is green but a KG did not update | Individual updater logs in `daily_check.py` output | Repair the KG-specific script; check source URLs; rerun with review |
| Monthly snapshot fails | Databus/MOSS availability, source coverage, export manifests, prior Release asset | Resolve source mismatch; start with manual dry run, do not fake a baseline |
| Website shows stale/missing entry | Databus and MOSS published metadata; frontend browser/API errors | Identify whether issue belongs to metadata pipeline or `kg-catalog-web` |

## Manual workflow dispatch

Use the **Actions** tab and select the existing workflow. Start with non-destructive checks. `monthly-metadata-release.yml` supports a dry-run option; publication or maintenance scripts generally do **not** provide a universal dry-run mode.

Never enable broad automated publication solely to test credentials. Use an isolated endpoint/test account where possible, or review the intended API calls before a manual run.

## Distribution monitoring

In **Monitor KG distribution downloads**, choose `access` or `integrity`. Leave `version` and `distribution` blank for the pilot, enter a Databus version IRI to target one release, or enter both to check one file. An older version can be targeted explicitly. Keep `dry_run` enabled to test the selection, build the Turtle report, and see the maintainer summary without writing to MOSS. An integrity dry run still downloads eligible files.

For a catalog-wide access dry run, select `mode=access`, enable `catalog_wide`, and leave `version` and `distribution` blank. Catalog-wide mode defaults to report-only. The publish job is skipped for catalog-wide dry runs even if `dry_run=false` is supplied. The Monday 04:17 UTC schedule publishes catalog-wide access observations through the existing MOSS job. The daily 05:47 UTC schedule publishes catalog-wide SHA-256 integrity observations. For a report-only integrity trial, set `mode=integrity`, enable `catalog_wide`, and leave the targets blank. Optionally supply a positive `integrity_dry_run_bytes` value no greater than the configured batch budget.

To run the scheduled integrity check on demand and publish to development MOSS, select `mode=integrity`, enable `catalog_wide`, and check **Publish catalog-wide integrity results to MOSS**. Leave `version`, `distribution`, and `integrity_dry_run_bytes` blank. This checkbox is off by default and controls catalog-wide publication independently of `dry_run`. The on-demand publication uses the daily schedule's selection, rotation, and configured limits.

The catalog-wide summary shows how many latest registered releases reconciled with YAML, how many distributions were active, checked or skipped, failures by registered download host and outcome, bytes read, and elapsed time. The access dry run uses the 1,024-byte probe and skips distributions whose YAML status is anything other than `active`. For catalog-wide integrity, the checker starts with eligible files that have no recorded integrity attempt, then processes least recently attempted files first. Attempts that failed still count for ordering. Access checks and skips leave the order unchanged. If an entry cannot be read, eligible files from that entry are skipped with a history-unavailable reason. Review byte and time deferrals separately from per-file limits, missing or inconsistent checksums, and unknown file sizes. The publisher validates catalog-wide artifacts offline and refuses to publish records marked report-only.

The default byte limits are 2,000,000,000 per integrity check and 10,000,000,000 per batch. Repository variables `KG_MONITOR_FILE_BYTES` and `KG_MONITOR_BATCH_BYTES` can override the defaults with positive integer byte counts. Access probes and bytes read during failed or incomplete transfers count against the batch. The [data contract](distribution-monitoring.md) explains how skips and interrupted transfers are reported.

The pilot and targeted Actions summaries flag completed checksum mismatches and unexpected access failures that recur in distinct runs for the same registration. Inspect the prior outcome and confirm the publisher's retention expectations before opening or reusing an issue for a missing historical file. The report remains a record of what was observed regardless of the follow-up.

If publication fails after the report was uploaded, **re-run only the failed publish job**. It retrieves the artifact by workflow run ID, verifies the recorded origin and report checksum, and preserves the observation IDs. After a target change, review queued reports before replaying them. Re-running all jobs performs new downloads and creates a new report. To inspect or validate a downloaded report offline, run `python3 scripts/publish_distribution_observations.py /path/to/observations.ttl`. Once an external write is approved, a maintainer can replay the same file with its adjacent `observations.moss-origin.json`, the matching `KG_CATALOG_MOSS_TARGET` and `--require-bound-report --publish`. Legacy reports without an origin record cannot be replayed to production. For an explicit custom staging origin, use `--endpoint` and its own `MOSS_STAGING_API_KEY`. Keep manual writes out of the workflow writer's active window.

## Download testing

For maintainers testing dataset availability, `scripts/download-all-kgs.sh` discovers KGs from Databus, invokes `databusclient`, and writes per-KG logs and a CSV report. It may download **very large** files and can require authentication for some distributions.

Example of a deliberately limited test:

```bash
MAX_KGS=2 PARALLEL_DOWNLOADS=2 \
  OUTPUT_DIR=/tmp/kg-catalog-download-test \
  bash scripts/download-all-kgs.sh
```

`MAX_KGS` limits the first KGs returned by the discovery order, not a named test selection. Additional controls include `GROUPS_FILE`, `MAX_SECONDS`, `DISCOVERY_TIMEOUT`, `PARALLEL_DOWNLOADS`, and `OUTPUT_DIR`. Consult the script before running against large sources. A local file named `scripts/vault-token.dat` is read automatically if present: keep it out of Git and secure its permissions. The repository does not currently include a `.gitignore`; adding exclusions for credentials and generated files is a high-priority maintenance improvement.

For ordinary catalog users, point to the [public download guide](https://kg-catalog.dbpedia.org/download.html).

## Recovery principles

- **GitHub metadata:** Restore an erroneous YAML change through a reviewed revert/fix PR, then republish affected records intentionally.
- **Databus/MOSS divergence:** Compare source YAML, Databus, and MOSS; determine which publication step failed. Do not assume a GitHub rerun automatically rolls back already published external metadata.
- **Monthly release failure:** Use the manual dry run to diagnose. Avoid publishing incomplete metadata or overwriting an earlier historical snapshot.
- **External dataset outage:** Contact the KG publisher or correct the distribution metadata; GitHub Actions cannot repair an external data server.

## Development issue notice

When creating a development issue, maintainers can include the following notice at the end of the issue description to guide potential contributors:

---

**Interested in contributing?**

We welcome new contributors and are happy to help you get started! Before commenting, please read our [Development Contribution Guidelines](https://github.com/dbpedia/kg-catalog/blob/main/CONTRIBUTING.md#contributing-to-development-issues). If you would like to work on this issue, please open a separate issue referencing this one and briefly describe your proposed approach.

## Known improvements to prioritize

1. Add a schema-backed **pull-request validation** workflow for every `knowledge-graphs/**/*.yaml` change.
2. Correct the duplicate-KG lookup path in `scripts/validate_new_kg.py`.
3. Decide and document the intended **production MOSS endpoint** (currently development URL is hardcoded in several scripts).
4. Add an appropriate `.gitignore` and clarify repository code/data licensing (the repository does not currently include a LICENSE file).
5. Add lightweight script tests/fixtures and documented expectations for checksum handling and external publication errors.
6. Define and test a rollback/reconciliation procedure for partial Databus/MOSS publication.

Track these as GitHub Issues rather than describing them as already implemented.
