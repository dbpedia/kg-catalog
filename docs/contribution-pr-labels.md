# PR label helper

The [helper](../scripts/contribution_pr_labels.py) supports two commands. `plan` reads GitHub and prints evidence for review. `add` rechecks that evidence and can add existing labels. Both commands require a separately reviewed installation outside writable worktrees. Use the [operational checkout instructions](operations.md#triaging-community-pull-requests) before opening Codex.

## What the helper enforces

- It uses fixed GitHub operations for `github.com/dbpedia/kg-catalog` and resolves the number through the PR endpoint. It requires an open, ready PR targeting `main`, an external association, a GitHub `User` account, and a fork owned by that account. The caller supplies no command, endpoint, credential, or GitHub flags.
- The SHA-256 plan digest covers the PR identity and open and draft state, the PR-reported base and head SHAs, the live `main` ref SHA, title and body, complete textual file evidence, labels and reviewer requests, issue and review comments, submitted and pending reviews, timeline events, the authenticated GitHub account ID, and the requested label names and active node IDs. The helper holds PRs with missing or truncated patch evidence, including files GitHub cannot represent as text. It checks the PR and live branch ref before and after collecting the evidence.
- It holds known maintainer dispositions, conflicting type labels, and additions previously removed in the timeline. For `status: needs-review`, it holds existing status labels, human or team review requests, and submitted or dismissed reviews from potentially human third parties. Third-party human comments, including comments from accounts with unknown roles or deleted user records, require an additional confirmation of the exact digest.
- It submits only missing approved names by node ID using `addLabelsToLabelable`. It reads back label identities and relevant evidence and reports a race or unverifiable outcome for manual follow-up. It makes no automatic retry or rollback and never removes labels. A repeated request with all names present is a no-op.

The Skill and operator still judge the primary type, sensitive changes, actual contributor identity, comments and other contextual maintainer decisions, catalog state, and overlaps with other PRs. The account and fork check is a conservative heuristic. It can miss automation run under human accounts, repository-specific maintainer designations, and nonstandard contributor provenance. Hold unknown or conflicting identities. Treat third-party comments as potentially relevant and decline status confirmation while a decision is unresolved or ambiguous.

GitHub provides no atomic state precondition for this label mutation. A revision, review, disposition, or label inventory can change after the final check. Readback detects differences visible through the API, except for the expected label additions and their events, and the general update timestamp. Readback cannot establish the exact ordering of changes, detect transient or delayed state, or distinguish an identical addition by the same authenticated account. Review races manually.

## Installation and authorization

The installed helper supports POSIX hosts with `/usr/bin/python3` 3.7 or newer. Use Python 3.11 or newer for the checkpoint and backend test suite. Use a current GitHub CLI with `gh api --paginate --slurp` support. KGC validation used GitHub CLI 2.106.1.

The helper derives the account home from the operating-system account record. It uses `~/.local/bin/gh`, configuration under `~/.config/gh`, and `~/.codex` as the working directory. Before installation and live use, confirm the executable, configuration, working directory, and installation path and their parent directories resolve to trusted, operator-controlled locations outside writable worktrees. Keep the GitHub identity scoped to the backend and able to label its PRs. The helper's label boundary applies to its own command, while the credential's capabilities are determined by GitHub.

Obtain the exact reviewed commit and the helper SHA-256 from the independent review. After explicit installation approval, run the following in the approved checkout for a first install. For an existing installation, obtain separate approval for replacement and verify the replacement with the same commit, source checksum, and installed checksum checks.

```sh
(
  set -eu
  umask 077
  reviewed_commit=REVIEWED_FULL_COMMIT_SHA
  expected_sha256=REVIEWED_HELPER_SHA256
  helper_dir="$HOME/.codex/bin"
  helper="$helper_dir/dbpedia-catalog-pr-labels"

  test "$(git rev-parse HEAD)" = "$reviewed_commit"
  digest=$(git show "$reviewed_commit:scripts/contribution_pr_labels.py" | shasum -a 256)
  test "${digest%% *}" = "$expected_sha256"
  digest=$(shasum -a 256 scripts/contribution_pr_labels.py)
  test "${digest%% *}" = "$expected_sha256"

  mkdir -p "$helper_dir"
  if [ -e "$helper" ] || [ -L "$helper" ]; then
    echo "Existing helper requires separately approved replacement." >&2
    exit 1
  fi
  install -m 0500 scripts/contribution_pr_labels.py "$helper"
  digest=$(shasum -a 256 "$helper")
  test "${digest%% *}" = "$expected_sha256"
  ls -ld "$helper_dir" "$helper"
)
```

Record the installed checksum and confirm operator ownership and permissions. If using `sha256sum`, substitute it for each `shasum -a 256`. Quote each label containing spaces.

## Applying a reviewed plan

```sh
~/.codex/bin/dbpedia-catalog-pr-labels plan PR_NUMBER TYPE_LABEL 'status: needs-review'
~/.codex/bin/dbpedia-catalog-pr-labels add PR_NUMBER PLAN_DIGEST TYPE_LABEL 'status: needs-review' --confirm-status CONFIRMED_PLAN_DIGEST
```

Use the selected type labels and desired additions, including any selected types already present. Review the exact plan returned by `plan`. Its evidence includes untrusted PR text and may contain sensitive values. Keep it local and quote only the necessary, sanitized context in the triage report.

Supply `--confirm-status` only when the plan requires it, and only with the full plan digest explicitly confirmed by the operator after reviewing relevant comments. Decline or defer if the comments leave any decision unresolved. The helper checks the digest. The operator and per-invocation approval establish who authorized its use. A fresh digest requires fresh confirmation if flagged.

Request one-time execution approval for each exact live `add` command, naming its PR and label additions. Leave the reusable prefix unset. A stale plan requires fresh triage. A detected race or unverifiable readback requires manual maintainer review before further action. Label creation requires separate authorization.
