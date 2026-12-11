# PR label helper

The command-line entry point in [contribution_pr_labels.py](../scripts/contribution_pr_labels.py) allows live execution only from the protected installation path. The repository copy can be tested offline.

## Scope of the operation

The helper accepts a PR number, the head SHA and `updated_at` from the refreshed triage plan, and a list of approved labels. GitHub reads and writes target `github.com/dbpedia/kg-catalog`. The caller cannot supply a repository, host, command, query, credential, or additional GitHub flags.

The preflight resolves the target through the PR endpoint and checks the returned repository and number, open and ready state, revision, and external authorship. The helper requires a human account with an external association and an author-owned fork. Other community provenance can be reported for manual handling. It checks active label IDs from the repository inventory, prior removals, disposition and type conflicts, and review activity when adding `status: needs-review`. The agent still interprets classification, sensitive changes, contributor identity, and contextual maintainer decisions during triage. The helper does not read the checkpoint.

The only mutation is GitHub GraphQL `addLabelsToLabelable` with the node ID resolved from the verified PR and the live IDs of approved labels still missing. Existing labels are preserved. The helper rereads the PR whether the response succeeds or is uncertain. If labels are still missing or verification fails, stop. A fresh triage plan under the original authorization can retry only the additions still needed, using the new revision evidence. The read and mutation are separate operations, so a change can race the final check.

## Installation and authorization

Use a POSIX host with `/usr/bin/python3` and an authenticated GitHub CLI at `~/.local/bin/gh`. The helper derives the account home from the operating system account record. It uses `~/.config/gh` for GitHub CLI configuration and runs the CLI from `~/.codex`. Confirm that the executable, configuration, working directory, and installation path resolve to trusted locations outside writable worktrees. If your installation uses different trusted paths, review the path changes before installing.

After separate installation approval, run the following from the backend checkout for a first install. Keep any existing installation in place until its replacement has been separately reviewed and approved.

```sh
(
  set -eu
  umask 077
  helper_dir="$HOME/.codex/bin"
  helper="$helper_dir/dbpedia-catalog-pr-labels"
  mkdir -p "$helper_dir"
  if [ -e "$helper" ] || [ -L "$helper" ]; then
    echo "An installation already exists. Review it before replacing it." >&2
    exit 1
  fi
  install -m 0500 scripts/contribution_pr_labels.py "$helper"
  cmp scripts/contribution_pr_labels.py "$helper"
  ls -ld "$helper_dir" "$helper"
  shasum -a 256 "$helper"
)
```

Record the checksum and confirm the directory and helper are owned by the operator. Restrict write access to the directory and keep the helper read/execute-only during routine use. Use `sha256sum` if `shasum` is unavailable.

From the backend checkout, run `$contribution-manager triage` in Codex to inspect proposed additions. For an explicitly authorized apply run, use one argument per label and quote names that contain spaces.

```sh
~/.codex/bin/dbpedia-catalog-pr-labels add PR_NUMBER HEAD_SHA UPDATED_AT LABEL
```

Verify the installed checksum against the reviewed copy. Use the GitHub identity with permission to label PRs in the backend repository. If the sandbox requires escalation, request one-time approval for each exact invocation with a justification naming the PR and labels. Leave the reusable prefix unset. Label creation requires separate authorization.
