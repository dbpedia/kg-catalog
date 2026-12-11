# Trusted GitHub reads for contribution triage

The versioned [read helper](../scripts/dbpedia_catalog_read.py) is the candidate source for the installed `dbpedia-catalog` command. Run the installed copy from a verified checkout and use [the triage procedure](../.agents/skills/contribution-manager/references/triage.md). The [label-write helper](contribution-pr-labels.md) has its own installation and approvals.

## Candidate setup and review

Develop in a separate checkout with mocked GitHub responses. Independently review the helper source, tests, and [candidate rule](examples/contribution-triage.rules). Record the reviewed merged Git commit and the SHA-256 of the helper source. After merge and separate installation approval, prepare a [fresh detached operational checkout](operations.md#triaging-community-pull-requests) and confirm the installed checksum matches the reviewed source. Install the helper at the operator-controlled absolute path outside writable worktrees with operator ownership and mode `0500`. Verify the installed executable, its parents, the fixed GitHub CLI and its config, and the checkout root and parents. Use an account that can read the required backend evidence.

The helper derives the account home from the system account record. It uses `~/.local/bin/gh`, `~/.config/gh`, and `~/.codex`. It reads `~/.codex/dbpedia-catalog-read.json` from the operator-owned configuration directory. Prepare that regular file with mode `0600` using this example and replace all placeholders locally.

```json
{
  "legacy_checkouts": ["/ABSOLUTE/ORIGINAL/BACKEND", "/ABSOLUTE/ORIGINAL/WEB"],
  "triage_checkout": "/ABSOLUTE/APPROVED/CONTRIBUTION-TRIAGE",
  "triage_commit": "FULL_REVIEWED_COMMIT_SHA"
}
```

Use the two existing legacy checkout roots. The triage root must be canonical, disjoint from the legacy roots, and detached at the configured full SHA with the original backend as its origin. The new verbs require that exact working directory. Legacy GitHub and SPARQL operations keep their existing command and checkout restrictions. Verify clean policy files, inherited instructions, and trusted directory ownership during setup before starting Codex.

Keep the existing rules. Review the rendered additional rule with `codex execpolicy check` before activating it. It applies to the installed helper, the `github-read backend` prefix, and the enumerated verbs. Extra arguments can still match the prefix, so the helper checks complete argument shape before opening its config or running a subprocess. Keep the executable, configuration, and rules outside writable worktrees. Never run a copy from PR evidence or add a permission for a shell wrapper, interpreter, or raw GitHub CLI. Open a fresh Codex session after approved activation. Keep the previous reviewed helper and rules available for rollback.

## Read and capture contract

Call the absolute installed helper directly with `github-read backend` and an operation below. Numbered operations take one verified decimal PR or issue number. Use a direct non-PTY invocation. After validating the checkout and reserving a file, the helper prints a single JSON receipt containing a 32-character capture ID. The receipt can arrive while collection is still running.

| Operation | Evidence |
| --- | --- |
| `preflight` | Verify root, detached revision, backend origin, and policy files before opening the operational Codex session. |
| `scan` | Paired complete open-PR and label inventories, one random scan identity, and acquisition start/end times. Each inventory is retrieved twice and differences hold the scan. |
| `open-prs`, `labels` | Independently reconciled inventories for targeted refreshes. The checkpoint consumes the paired scan. |
| `closed-prs` | Compact history index. Request it only when discovery needs it. |
| `pr-evidence NUMBER` | PR detail, patches, discussion, reviews, timeline decisions and relationships, and catalog context. |
| `pr-changes NUMBER` | PR detail and changed files for relevant historical comparisons. |
| `pr-review NUMBER` | Current PR detail and discussion without requesting patches. |
| `issue-context NUMBER` | Linked backend issue and discussion. |
| `catalog-context NUMBER` | Canonical KG records at the PR base and live main. |
| `path-history NUMBER` | Commit identities for exact changed paths. Patch verification is skipped, and patch text is omitted from output. |

The helper creates owner-only files in the fixed operator-owned directory `~/.codex/dbpedia-catalog-captures`. The directory must have mode `0700` and files use mode `0600`. It publishes each complete frame atomically without overwriting an existing file. Reservations and captures share a limit of 128 entries. Later reads reclaim expired managed files after 15 minutes. A full directory rejects new collection until a slot expires. The command accepts no output path or user-supplied filename.

Take the receipt from the command output and pass its validated ID to the sandboxed verifier. The verifier waits up to 120 seconds for atomic publication. It verifies the frame length, digest, operation, repository, receipt and acquisition age. The verified capture is `~/.codex/dbpedia-catalog-captures/<ID>.frame`. Read only the portions needed for triage from that file after verification. A verified transport with evidence gaps still holds dependent decisions. If the file never appears or fails verification, treat the read as incomplete.

```sh
python3 -B -I .agents/skills/contribution-manager/scripts/queue_snapshot.py \
  --repo dbpedia/kg-catalog --capture-id ID --wait --verify-read pr-review --number PR_NUMBER
```

For a paired scan, omit `--verify-read` and `--number` to compare against the checkpoint. To record a completed scan, use its same receipt with `--record` in place of `--wait`.

Each collection permits at most 64 API requests, 4 MiB per API response, 8 MiB cumulative response bytes, 90 seconds of API runtime, 128 KiB per catalog blob, and 2 MiB of framed output. Pagination uses fixed GET requests with internally generated page numbers. Inventory reconciliation runs twice with bounded failure, avoiding unbounded retries. Two identical observations cannot prove an atomic GitHub snapshot. Fresh eligibility still requires the separate label helper's current plan and write checks.

The paired scan must be recorded within 15 minutes. Its acquisition start must follow the prior checkpoint's scan start. Recording validates the capture inside the checkpoint lock and rejects replayed identities, stale acquisition times, unpaired inventories, and damaged frames. Historical checkpoint schemas remain readable.

## Activation and rollback

Prepare the complete candidate set before activation. Independently review and record the source commit, helper checksum, rendered rule diff, and machine-local configuration. Verify that legacy roots reproduce the current installed roots and all tool paths and parent directories are operator-controlled.

1. After merge and separate installation approval, stage the private configuration first. Verify it and test the candidate's legacy backend, web, and SPARQL dispatch with mocks before replacing the installed helper.
2. Keep the previous helper, configuration state (including an absent config), and rule contents together as the rollback set. Stage the reviewed helper beside its destination and atomically replace it only after checksum and ownership verification.
3. Before opening Codex in the new operational worktree, invoke installed `github-read backend preflight` from a regular trusted terminal. This verifies the Skill tree, AGENTS.md, helper source, and expected regular Git blob types against the pinned revision. Missing, dirty, additional, and symlink-substituted policy files reject preflight. Existing parent/inherited-instruction and installed-executable integrity checks in the operating guide still apply. The operational policy must remain protected for the session.
4. Verify representative legacy backend, web, and SPARQL reads under their existing rules. Activate the additional reviewed rule last and open a fresh Codex session. Exercise file capture and a dry run with writes disabled in the interactive CLI with the normal operator profile.
5. On failed rollout, deactivate the added rule first, atomically restore the prior helper and its configuration state, restore the previous rule set, and restart Codex. Verify the same legacy reads. Never combine a rollback executable with a candidate rule or an unrelated config.

A missing candidate configuration deliberately stops candidate reads. Staging configuration before replacing the executable preserves the legacy entry points. Tests exercise dispatch compatibility, failed candidate admission, and restoration to a legacy fixture. Rollout and live network verification require separate operator approval.

The triage HTTP client obtains its credential once per invocation through the fixed `gh auth token --hostname github.com` command. It then uses fixed HTTPS GETs with system certificate validation, disabled proxy inheritance, and redirects refused, including redirects to another GitHub repository. Credentials remain in process memory. Legacy commands retain their existing GitHub CLI behavior. A numeric pagination route is admitted only after the fixed backend repository endpoint verifies its ID. Malformed or ambiguous Link fields stop collection. An HTTP rate-limit response holds evidence and requires a later fresh acquisition.

Preflight rejects checkout-local `AGENTS.override.md`, `.codex`, and alternate `.agents/skills` entries. Git verification disables executable filesystem monitoring and hooks explicitly. Operator checks of the trusted profile, inherited instruction sources, Git metadata, and parent directories remain part of activation before starting Codex.

All published evidence includes an immutable capture ID and acquisition interval. Supply the helper receipt to verification. Captures expire after 15 minutes. This detects accidental reuse and age, while the trusted tool provenance establishes authenticity. Account for all PRs before recording a scan. If review exceeds the expiry, acquire a fresh paired scan, compare membership and material revisions, revisit changed PRs, and record only the reconciled fresh scan. Expiry never extends an old scan or replaces a checkpoint on failure.

The file-list API inherently returns patches. Identity-only reads discard them immediately and skip patch validation. Historical discussions and patches remain targeted. The cumulative byte limit is enforced during each response, including the remaining allowance, and serialization stops at the output limit. JSON object memory is bounded indirectly by the response budget, with interpreter overhead above the wire byte count.
