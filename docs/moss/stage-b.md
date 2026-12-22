# Issue #149 production MOSS canary

This is a one-off check before migrating the catalog. The normal publication,
monitoring and release workflows stay on development MOSS.
[Migration issue](https://github.com/dbpedia/kg-catalog/issues/149)

## Before any production write

- Approve the exact feature revision and the single-entry lifecycle dispatch,
  including its DELETE. Use the lifecycle run to verify the production key's
  create and delete permissions before the full Stage B run. The test uses the
  catalog's current `POST /api/v1/save-entry` route. Upstream marks that route
  deprecated and documents `POST /entries`. Record any contract mismatch and
  reconcile an uncertain write before retrying.
  [MOSS API specification](https://github.com/dbpedia/databus-moss-server/blob/main/openapi.yaml)
- Ensure the canary IRIs are unregistered in Databus and absent from the source
  YAML. The runner checks the MOSS module descriptors, entry and raw content
  absence, and the named and default graphs. It stops on pre-existing data.
- Reserve the synthetic resource/module pairs for the duration of the relevant run.
  MOSS replaces complete entries and the API used here provides no conditional write.
  An external writer acting between the final read and save is outside the Actions queue.
- Keep the production key in GitHub Secrets. The workflow supplies
  `MOSS_KG_CATALOG_PROD` only to the approved write step. Use a reviewed branch of
  the catalog repository. Do not copy the secret into a fork or a local shell.

## Run the feature branch

GitHub requires the workflow path to exist on the default branch before it can
receive `workflow_dispatch`. Pushing the new file only to the feature branch
does not register it. Review and authorize a small, separate registration change
on `main` when ready. Its entire diff should be this one new file at
`.github/workflows/moss-stage-b.yml`:

```yaml
name: Production MOSS Stage B canary
on:
  workflow_dispatch:
    inputs:
      reviewed_sha:
        description: Full reviewed feature commit SHA (required for publication)
        type: string
        required: false
      publish:
        description: Run the approved production MOSS writes
        type: boolean
        default: false
      lifecycle_only:
        description: Create, verify and delete just the approved KG test entry
        type: boolean
        default: false
permissions: {}
jobs:
  registered:
    runs-on: ubuntu-latest
    steps:
      - run: echo "Registration only. Select the reviewed feature branch for testing."
```

Dispatching the default-branch version only prints that message for any
input values. The version at the selected feature ref contains the actual job.
Keep the reader, fixtures, runner, tests and canary workflow implementation on
the feature branch. Write runs use the catalog writer queue. Offline-only runs
use a separate concurrency group.
[GitHub dispatch requirements](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)

After separate authorization to publish the reviewed feature revision and
dispatch the run, select the feature branch in Actions. First leave **publish**
unchecked to validate fixtures and run mocked tests on the hosted runner.
Use **lifecycle_only** with **publish** checked for the single-entry test below.
Reserve a separate approval and dispatch for the full Stage B run, with
**publish** checked and **lifecycle_only** unchecked. Every live dispatch
requires the complete approved feature commit in **reviewed_sha**.
A mismatch fails before checkout.
If the registration change has not been approved, keep this workflow local.

## Single-entry API lifecycle test

Run this before the full Stage B test. The only target is
`https://databus.dbpedia.org/kg-catalog-api-test/issue-149-stage-b-kg` in
`kg-metadata`. It reuses `tests/fixtures/moss-stage-b/kg.ttl` (keyword
`issue-149-stage-b-v1`). The controlled run verifies that the production key can create and delete
the entry. Reserve it against concurrent changes for the duration of the test.

1. Select the reviewed feature revision in Actions. Check **publish** and
   **lifecycle_only**, and provide the full **reviewed_sha**. This mode skips
   the full three-entry canary and Chromium steps.
2. The runner checks the module, confirms the exact entry is absent via
   entry/raw GET and SPARQL, and publishes it using the existing
   `POST /api/v1/save-entry` helper. It requires the expected acknowledgement.
3. It reads back both entry and raw Turtle and checks SPARQL in the named
   and default graphs. Immediately before deletion it repeats both Turtle
   reads and compares the complete application graph with the fixture.
4. It makes one authenticated DELETE request to
   `/entries/databus.dbpedia.org/kg-catalog-api-test/issue-149-stage-b-kg/kg-metadata`
   and requires HTTP 204. Both POST and DELETE use the Actions secret only on
   the fixed production HTTPS origin with redirects disabled.
5. It confirms the entry and raw content are absent and polls for the test
   data to disappear from both SPARQL graph scopes, for up to five minutes.

Any collision, unexpected payload, unacknowledged save or failed verification
stops the run. There is no automatic DELETE on failure and no DELETE retry.
For an ambiguous POST or DELETE, inspect the stored and indexed state before
any retry or manual cleanup. A delayed index can still contain the test
statements after storage is gone.

## Expected entries

All resource IRIs begin with `https://databus.dbpedia.org/`. The rest of the IRI
forms the path in the table. The runner saves only these pairs.

| Resource path | Module | Last expected revision |
| --- | --- | --- |
| `kg-catalog-api-test/issue-149-stage-b-kg` | `kg-metadata` | Keyword `issue-149-stage-b-v2`, size `4096`, frequency `2`, and the original synthetic description |
| `kg-catalog-api-test/issue-149-stage-b-total` | `kg-catalog-metadata` | Size `8192` |
| `knowledge-graph-catalog/issue-149-stage-b-monitor` | `distribution-monitoring` | Two synthetic observations, readable access and an integrity timeout |

The first two entries are outside catalog discovery. The third is inside the
prefix required by the monitoring publisher but has no `databus:Group` type and
no Databus registration. The monthly exporter and website listings exclude it.
The test total uses its own subject. The homepage selects the real catalog
account's size and the updater calculates sizes from the Databus inventory.
A global diagnostic that asks whether any monitoring observation exists may see
the synthetic history until cleanup.

After each save the runner checks direct and raw Turtle reads and polls both
SPARQL graph scopes for the exact revision for up to five minutes. It compares
catalog discovery and the real catalog total before and after the run. The two
monitoring fixtures exercise the real validation, merge and replay code. The
full flow can be rehearsed offline with
`python -m unittest discover -s tests -p test_moss_stage_b.py -v`.

## Browser verification

After publication the workflow runs `scripts/verify_moss_canary_browser.py` in
a separate secret-free step. Chromium loads the public catalog origin and reads
the canaries with anonymous SPARQL GETs. It checks revision v2, both metrics,
the aggregate, the exact distribution, observation IDs, outcomes and UTC times,
and both completion markers. A missing row, stale value, unexpected comparison,
browser timeout or CORS failure fails the step. Preserve the entries until a
failed readback has been investigated. The runner's `--browser-queries` option
prints the four queries offline for troubleshooting.

## Authorized cleanup

Upstream documents `DELETE /entries/{path}` with `write-entries` permission
and an HTTP 204 response. Its implementation deletes both the entry header
and stored content. The single-entry lifecycle run verifies the deployed delete permission and
SPARQL index removal before the full Stage B run.
[API specification](https://github.com/dbpedia/databus-moss-server/blob/main/openapi.yaml) · [Entry deletion implementation](https://github.com/dbpedia/databus-moss-server/blob/main/src/main/java/org/dbpedia/moss/entries/EntriesResource.java)

The full Stage B run performs no automatic deletion. After browser verification, the
authorized operator reconciles the run log with direct and raw reads, including
any save that may have succeeded without an acknowledgement. Compare each
entry to the expected canary RDF for the completed step. If anything differs,
pause for the MOSS maintainer. With explicit cleanup approval, the authorized
operator deletes only the exact entries the run created:

- `/entries/databus.dbpedia.org/kg-catalog-api-test/issue-149-stage-b-kg/kg-metadata`
- `/entries/databus.dbpedia.org/kg-catalog-api-test/issue-149-stage-b-total/kg-catalog-metadata`
- `/entries/databus.dbpedia.org/knowledge-graph-catalog/issue-149-stage-b-monitor/distribution-monitoring`

Use an authorized MOSS context with `write-entries`. Never delete a module.
Verify missing entry responses and raw content 404s, then check that the named
graphs and test statements and observation IDs are absent from SPARQL. If
storage is empty but the index still returns data, ask the maintainer to clear
or refresh the exact test graphs. Record that verification and the Actions run
in #149 before marking Stage B complete.

## Separate cleanup workflow

The cleanup branch `ops/issue-149-stage-b-cleanup` adds
`.github/workflows/moss-stage-b-cleanup.yml`. It reuses the full Stage B
fixtures and accepts only their three exact **final** graphs. It checks each
module descriptor, the direct Turtle entry's generated resource/module/content
links, and the complete direct and raw application graphs. It checks all three
before any DELETE, then repeats the checks of identity and content for each
entry immediately before deleting it. Only the DELETE step sees
`MOSS_KG_CATALOG_PROD`. No URL, resource or RDF can be passed as an input.

GitHub registers manual workflows by path on the default branch. Before
dispatch is possible, separately review and merge an inert registration file
at `.github/workflows/moss-stage-b-cleanup.yml` on `main`. Its complete contents
should be:

```yaml
name: Production MOSS Stage B cleanup
on:
  workflow_dispatch:
    inputs:
      reviewed_sha:
        description: Full reviewed cleanup branch commit SHA
        type: string
        required: true
      delete:
        description: Delete the three verified Stage B entries
        type: boolean
        default: false
permissions: {}
jobs:
  registered:
    runs-on: ubuntu-latest
    steps:
      - run: echo "Registration only. Select the reviewed cleanup branch."
```

After a successful full Stage B run, dispatch this workflow on the separately
reviewed cleanup branch. Supply its full commit SHA as `reviewed_sha` and leave
`delete` unchecked. This dry run makes anonymous GET requests to validate the
three existing entries and performs no deletion. If it passes, dispatch again
at the same SHA with `delete` checked after explicit approval. The workflow
uses the shared writer queue. Keep the three entries reserved against external
writes until both verification and cleanup finish.

The workflow requires HTTP 204 for each DELETE and verifies the entry and raw
content are absent. It waits up to five minutes after each acknowledgement
for absence in the named and default SPARQL graph scopes, including both
monitoring observation IDs. On any failure, it stops before the next delete.
A partially completed Stage B run or a partially completed cleanup needs
operator reconciliation. Do not retry an uncertain DELETE. Record both run
URLs and the verification evidence in #149.
