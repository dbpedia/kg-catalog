# KG Catalog MOSS migration

The tool seeds the approved 100 resource/module pairs in
[migration-scope.json](migration-scope.json). It reads development and production
at their fixed origins and leaves the active catalog configuration alone.
The approval to implement this tool does not authorize an apply.
[Issue #149](https://github.com/dbpedia/kg-catalog/issues/149)

## Scope and exceptions

Keep both exceptions in the backup. The catalog GND is
`https://databus.dbpedia.org/knowledge-graph-catalog/gnd`, which is in the
approved seed. The old `https://databus.dbpedia.org/deutsche-natbib/gnd` and
the synthetic `monitoring-fixture-issue-115` group are backup-only. The first
is outside the current account and the second has no current YAML record.
The anonymous Databus membership check on December 22, 2026 returned only
the canonical GND among these three IRIs.

Backup scope is the catalog storage tree in the three modules, all reviewed
resource/module pairs including absences, and both explicit exceptions. It
does not scan unrelated accounts. An entry newly discovered inside the
catalog scope is backed up and marked `unreviewed`; updating the 100-entry
seed scope requires review.

## Back up and review the plan

Install the repository's existing `requests` and `rdflib` dependencies.
Provide a new backup directory and the full Git SHA of the reviewed source
metadata. These commands require no MOSS key.

```sh
python3 scripts/migrate_moss_catalog.py capture /path/to/backup --source-revision <full-git-sha>
python3 scripts/migrate_moss_catalog.py plan /path/to/backup > /path/to/plan.json
python3 scripts/migrate_moss_catalog.py delta /path/to/backup /path/to/new-backup > /path/to/delta.json
```

`capture` uses anonymous GETs. It compares catalog storage listings with
SPARQL named-graph discovery, then checks each entry's generated identity
and complete direct and raw RDF. It records both origins, module
descriptors, original HTTP bodies, indexed RDF, statuses, triple and observation
counts, and checksums. It compares each present entry to the indexed named
graph and checks its statements in the default graph. SPARQL JSON preserves
node identifiers that can collapse to `<>` in the Turtle response. The index
can also serialize equivalent typed values differently and assign generated
IRIs to blank nodes. The tool allows these variations only in index
verification, with locally generated IRIs checked against the stored graph
structure. The stored RDF comparison and copy retain the original RDF terms.
If the stored and indexed graphs still differ, the backup preserves both and
the plan lists the divergence. Resolve it before applying the copy.

Keep `manifest.json`, `manifest.sha256`, both evidence directories and any
journal together. Store a separate copy of the reviewed manifest digest.
The manifest is sealed after both captures succeed and their files and
directories have been synced to storage. If it is absent
or fails verification, preserve the incomplete output for diagnosis and
capture again in a new directory. Development stays operational during
capture, so the pair is a record of what was read over an interval.

`plan` verifies every archived checksum and rechecks the module descriptors,
entry identity, raw graphs, named-graph evidence, and confirmed absences before
emitting a manifest SHA and one action per entry. Review `create`,
`already-matches` and `backup-only`
entries. `conflict`, `source-missing`, `unreviewed`,
`observation-id-conflict` and `serialization-conflict` block apply.
`delta` compares two sealed backups
using RDF graph equality, so different serialization or blank-node labels
alone do not count as data changes.

## Apply only after separate authorization

Reconcile a fresh delta before a write window. Use a manually approved
GitHub Actions job to run the reviewed commit on a dedicated Linux runner
with persistent, access-controlled storage for the sealed backup and journal.
The journal must survive cancellation or runner loss. Keep the production key
in Actions Secrets. The migration job should use the existing
`kg-catalog-moss-writers` concurrency group with `queue: max`.

Before enabling writes, check that no other production job is queued or
running and have the MOSS maintainer and operators reserve the approved
production entries for this job. Pause any external writers, manual saves,
and jobs outside the shared queue that can touch those entries. Development
stays active. Hold the reservation through final verification or until an
ambiguous write is reconciled. MOSS save replaces an entry and offers no
conditional create in this workflow. The Actions queue covers participating
jobs in this repository. The local journal lock covers a single backup
directory. Both depend on the production write reservation to prevent other
clients from writing between the last read and save.

In the separately approved execution environment, supply
`MOSS_KG_CATALOG_PROD` only to the write command. Use the reviewed manifest
SHA from `plan`.

```sh
python3 scripts/migrate_moss_catalog.py apply /path/to/backup --confirm-manifest <reviewed-manifest-sha256>
```

The runner checks both inventories for unreviewed entries and then rereads
source and destination for each approved entry. It
skips a graph that already matches and verifies the index. It creates a
missing destination only after confirming absence from storage and the
named graph, with a final storage read immediately before journaling the
save intent. It refuses to overwrite an existing different graph. Source
changes since backup stop the copy. A changed source graph against a
previously seeded production graph is a conflict for a separately
reviewed reconciliation. No publication flags or monitoring observation
IDs are rewritten.

Each create logs and flushes `save-started` before the shared MOSS save,
then records acknowledgement and verifies direct, raw and indexed RDF.
The index gets up to five minutes after storage readback. A verified
rerun against equivalent graphs issues no saves. Reads and saves refuse
redirects. The tool sends the production key only to the fixed production
write origin.

After apply, capture both origins again and review `delta`. Verify all 100
destination graphs against the reviewed source graphs. Run the existing
production catalog-size, KG-size and monitoring queries as consumer checks.
Compare their values and observation IDs with the reviewed snapshot. Record
the manifest SHA, journal and query results in the handoff.

## Recovery, deltas and rollback

- After interruption, keep the same sealed backup and `journal.jsonl`.
  Inspect the failed entry and any earlier successes. On resumption, any
  recorded save is first checked against the sealed graph. A development
  change can stop further creates after that verification. If the save acknowledgement was
  lost, the journal marks the match `verified-after-uncertain-save`.
  Treat ownership of that entry as unresolved for rollback. An earlier save attempt followed
  by absence is unresolved and blocks an automatic retry, even if the
  server may never have received it. A damaged or incomplete journal blocks
  resumption. Preserve the journal and evidence across new captures. An operator
  must reconcile the write with MOSS before approving any new attempt.
- Keep capturing and comparing deltas while development serves traffic.
  Review additions, removals and changed source graphs alongside current
  production state. Do not remove destination data because it disappeared
  from source. Before cutover, drain queued writers and reports, coordinate
  a brief writer pause, and verify a final reconciled baseline.
- To roll back, use the pre-apply destination backup and journal. Obtain
  separate approval and a production write reservation that covers live RDF
  comparison, removal or restoration, and storage and SPARQL verification.
  Compare the live graph again immediately before the authorized action. If
  the reservation lapses, stop and reacquire it before checking again.
  Preserve external edits
  and stop on discrepancies. Establish creation from an absent destination
  baseline and the journal. Resolve any lost acknowledgement independently
  before considering deletion. A migration-created entry may be deleted
  only by its exact resource/module pair. Verify storage and both graph
  scopes again. The tool has no restore or delete mode.
- If the service was already cut over, stop production writes, preserve
  and reconcile post-cutover changes, restore development routing after
  approval, and verify it before resuming normal operation.
