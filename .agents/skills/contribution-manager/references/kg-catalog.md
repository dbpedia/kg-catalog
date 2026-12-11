# DBpedia KG Catalog backend profile

Target `github.com/dbpedia/kg-catalog` explicitly in every GitHub operation. Keep the triage procedure independent of catalog paths and label names so another repository can later supply its own profile.

## Determine contribution origin

- GitHub account type and established app or bot identity take precedence over author association. The backend's submission workflow creates same-repository `new-kg-<issue-number>` PRs through `github-actions[bot]`. Report those PRs as automated, even when the linked issue came from the community. Use them as overlap candidates. A title, branch naming pattern, or contributor claim alone cannot establish automation.
- Use verified owner or maintainer identity, repository permissions where visible, and association plus repository provenance for maintainer PRs. A fork alone proves neither external nor internal origin. Organization membership and collaborator association alone can be inconclusive. An explicit maintainer designation for this repository resolves that uncertainty.
- Human contributors with `CONTRIBUTOR`, `FIRST_TIME_CONTRIBUTOR`, `FIRST_TIMER`, or `NONE` associations and corroborating provenance such as a contributor-owned or contributor-affiliated fork are generally external. Mark uncertain authorship for manual classification. Exclude maintainer, automated, and uncertain-origin PRs from writes.

The [submission workflow](../../../../.github/workflows/validate-new-kg.yml) and [PR #65](https://github.com/dbpedia/kg-catalog/pull/65) show the automated intake route.

## Contribution types and label policy

Determine purpose from the PR and its patch. For KG changes, compare `knowledge-graphs/<kg-id>/metadata.yaml` against the PR base and the current catalog. Distinguish an added catalog record from a renamed record or a stale branch that adds an already registered KG. A PR can extend metadata for a pending registration when it targets the registration branch. Report that dependency.

| Type and proposed GitHub label | Evidence | Inventory on 2026-12-11 |
| --- | --- | --- |
| `new-kg` | Registers a previously unregistered KG, usually by adding its canonical metadata file. | Existing, eligible |
| `kg-metadata-update` | Extends or refreshes an existing KG's metadata, releases, artifacts, or distributions. | Existing, eligible |
| `kg-metadata-correction` | Corrects an identifiable mistake in an existing KG record, such as a false license or incorrect URL. | Existing, eligible |
| `bug` | Fixes defective behavior in scripts, validation, publication, or automation. | Existing, eligible |
| `enhancement` | Adds or extends backend functionality, including importers, notifications, and release checkers. | Existing, eligible |
| `documentation` | Improves instructions, guides, or form wording as a contribution in its own right. | Existing, eligible |

Assign one primary type when the evidence supports it. Add a secondary type for an independently meaningful change. Supporting tests, submission-form text, or instructions usually follow the primary change. Publication flags alone do not determine the type. KG removals, renames, unexplained bulk changes, or mixed changes without a clear primary go to manual classification.

| Additional proposed label | Intended use | Inventory on 2026-12-11 |
| --- | --- | --- |
| `community-contribution` | Confidently identified external PR. | Existing, eligible |
| `status: needs-review` | Ready community PR awaiting a maintainer's technical review, subject to the review-state rules. | Existing, eligible |

The eight labels above form the approved allowlist. Intersect it with the live [repository labels](https://github.com/dbpedia/kg-catalog/labels). Label creation requires separate authorization.

| Label introduced for triage | Description | Color |
| --- | --- | --- |
| `kg-metadata-update` | Extends or refreshes an existing KG record, including releases, artifacts, and distributions. | `#0969DA` |
| `community-contribution` | Identifies a pull request with confidently established external human origin. | `#8250DF` |
| `status: needs-review` | Identifies a ready community pull request waiting for maintainer technical review. | `#D4A72C` |

Existing `duplicate` is a maintainer disposition. Report suspected overlap with evidence and PR links. Preserve `done`, `done - keep open to validate if all is good`, `duplicate`, `invalid`, `wontfix`, and any explicit maintainer-selected state.

## Sensitive change indicators

Check original and new paths for renames and deletions. Use relevant changed hunks to detect operations that live outside conventional paths. A single PR can match several areas.

| Area | Evidence to flag |
| --- | --- |
| GitHub Actions | Any change under `.github/workflows/`, local actions, or workflow entry points and triggers. |
| Production publication or deletion | Changes to Databus or MOSS publishers, shared save helpers, `remove_group.py`, `remove_version.py`, release publication, publication flags, or call sites that can write or delete production data. |
| Credentials and security configuration | Secret or credential handling, authentication, token or permission scopes, workflow permission settings, or access-control and security configuration. Describe the type and location without exposing values. |
| Dependencies | Changes to dependency manifests or lockfiles, runtime or test package pins, or dependency install commands and versions in workflows or scripts. |
| AGENTS.md and Skills | Changes to an `AGENTS.md`, `SKILL.md`, skill support files, `.agents/skills/`, or configuration that changes Codex instructions or tool access. |
| External webhooks and external-input processing | New or changed outbound webhooks, parsers or validators for external submissions or RDF, and processing or retrieval of contributor-controlled files, URLs, SPARQL endpoints, or payloads. |

Report these as routing signals based on paths and patch text. Leave security findings and technical verification to a maintainer review.

## History behind the taxonomy

The six types cover the observed contribution purposes. Keep releases and artifact extensions under metadata updates. A contribution can also enable new automation, as in the [SSTIM release update](https://github.com/dbpedia/kg-catalog/pull/53). Software changes to a submission form or release checker can use bug or enhancement. These cases do not require new categories.

- [LiLa registration](https://github.com/dbpedia/kg-catalog/pull/103) and [YAGO release extension](https://github.com/dbpedia/kg-catalog/pull/97) illustrate new registration versus existing metadata updates.
- The [GND metadata changes](https://github.com/dbpedia/kg-catalog/pull/76) show how corrections and release changes can accompany each other.
- The [validator crash fix](https://github.com/dbpedia/kg-catalog/pull/114), [RDF import feature](https://github.com/dbpedia/kg-catalog/pull/86), and [Kaggle guide](https://github.com/dbpedia/kg-catalog/pull/85) illustrate bug, enhancement, and documentation.
- The [QUDT metadata update](https://github.com/dbpedia/kg-catalog/pull/99) and [automated QUDT registration](https://github.com/dbpedia/kg-catalog/pull/65) target the same record. Report their relationship as overlap, with the update and the registration retaining their distinct purposes.
