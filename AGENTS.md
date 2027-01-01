# DBpedia KG Catalog

This repository (`dbpedia/kg-catalog`) maintains submitted KG metadata. GitHub Actions publish reviewed records to Databus and MOSS for the separate `dbpedia/kg-catalog-web` frontend. Keep processing in repository scripts and GitHub Actions. Dataset providers host the files.

## Metadata and code

- Treat `knowledge-graphs/<kg-id>/metadata.yaml` as the primary source of truth. Match the YAML `id` to the directory name and follow `docs/metadata-model.md`.
- Append releases under the relevant artifact. Preserve historical versions, distribution URLs, licenses, sizes, and checksums even when files become inaccessible. Registration and publication establish a metadata record. Current download availability requires separate evidence. The URL checker skips distributions already marked `active`.
- `databus-publish` and `moss-publish` independently request publication or republication. Successful publishers clear their flag. A false flag conveys no current publication status.
- Keep KG-specific release checkers beside their YAML and reference them through `check-new-release`. Shared Python utilities belong in `scripts/`, submission forms in `.github/ISSUE_TEMPLATE/`, and automation in `.github/workflows/`. Reuse the affected workflow’s Python version and dependencies.

## Development and validation

Follow `CONTRIBUTING.md`. From the repository root, use Python 3 with PyYAML 6.x (install in a virtual environment with `python3 -m pip install 'PyYAML>=6,<7'` if needed). Check YAML syntax and directory IDs offline with `python3 -B scripts/check_catalog.py`. It reuses the exporter, writes to its own temporary directory, removes it on success and failure, leaves the repository untouched, and exits nonzero on any problem. Run the unit tests with `python3 -B -m unittest discover -s tests -v` (requires `PyYAML`, `requests` and `rdflib`).

Review field semantics and historical continuity separately. Issue-form validation runs on labeled Issue events. Direct YAML pull requests lack equivalent CI validation. Test checker and publisher changes on copied records with external writes mocked, including legacy records with missing fields.

## Publication and frontend coordination

- Databus publishes group, artifact, version, and distribution metadata. MOSS supplies KG-level enrichment, including derived size and update frequency. Coordinate identifier, RDF predicate, metadata meaning, and statistics changes with the frontend. Agree on version coverage, availability evidence, byte units, and treatment of missing sizes before changing either producer or consumer.
- In MOSS, `publish_to_moss_http.py` owns the YAML mapping listed in `docs/metadata-model.md`, `update_kg_sizes.py` owns the computed group and catalog `dcat:byteSize`, and `update_kg_update_frequency.py` owns group `moss:updatesLast180Days`. Read the existing entry, change only owned statements, and preserve shared or annotated blank nodes. Use the shared MOSS save helper for authenticated writes.
- A push to `main` touching `knowledge-graphs/**/*.yaml` triggers `check_and_publish.yml`. It checks URLs, processes flagged records across the catalog, and writes YAML updates back. The daily checker can dispatch this workflow. After partial failure, inspect both services and the YAML before retrying.
- Monthly GitHub Releases contain metadata snapshots. Manual snapshot runs default to `publish: false` for artifact review. Obtain explicit approval before triggering production publication through a qualifying merge, workflow dispatch, live publisher, or GitHub Release. See `docs/automation.md`, `docs/operations.md`, and `docs/releases.md`.

## Issue-driven development workflow

- Inspect the relevant code and documentation. Confirm the intended behavior, acceptance criteria, scope, and affected repositories. Complete small, well-defined tasks autonomously once the user approves the scope.
- For issue-driven work, agree on the implementation plan and verification steps. Draft a new issue when needed and obtain approval before creating it.
- Proceed with routine edits, checks, fixes, and local handoffs within the approved implementation scope. When the user explicitly requests a step-by-step workflow, describe each major milestone and its verification steps, then obtain approval before starting it. Follow all enforced sandbox and execution permissions. Prefer the personal read-only helper when available for reads that would otherwise require execution approval. Use the standard repository tools when it is unavailable.
- Use the designated feature branch or create a descriptive one. Preserve uncommitted work. Cross-link issues and pull requests for changes spanning repositories and identify dependencies.
- At kickoff, the user may authorize commits, pushes to a designated feature branch, creation and updates of draft pull requests, and progress or handoff comments on a designated GitHub issue. That authorization covers the agreed scope and needs no further conversational approval. Ask before taking any of those actions that the user has yet to authorize. Obtain explicit approval before marking a draft pull request ready for review unless the user already authorized that transition.
- Prefer authorized GitHub issue comments for progress and handoffs. Preserve the original issue requirements. When pausing, provide a concise handoff with the current state, verification evidence, remaining tasks, and exact resume point. Include branch names, uncommitted work, skipped checks, and blockers when relevant. Record the handoff locally when posting is outside the authorized scope.
- Run the relevant repository checks before opening or updating a draft pull request. Include the behavior change, linked issues, verification results, and remaining limitations.
- Obtain explicit approval before merging a pull request, closing an issue, pushing directly to the default branch, force-pushing, deleting a branch, dispatching or rerunning a remote workflow, triggering a deployment or publication, including production data publication and production releases, performing destructive operations, making security changes, or materially expanding scope.

### Review and completion after opening a draft pull request

- Review the full PR diff against the issue’s acceptance criteria and repository guidance. Check for defects, regressions, unintended changes, and missing requirements.
- Run relevant checks and report what passed, what failed, and what was skipped, with reasons for skipped checks.
- Provide manual testing instructions with the startup commands, local URL, test cases, and expected results. If the change has no local application to start, explain how to test the affected workflow locally.
- Pause for user testing and feedback when the agreed review calls for it. Resolve feedback within the approved scope and repeat the relevant verification.
- Before requesting merge approval, summarize readiness, identify unresolved problems, and explain whether merging will trigger deployment or publication.
- When merging triggers deployment or publication, confirm that the approval explicitly covers that effect.
- After deployment, verify the live feature against the issue’s acceptance criteria and report the results. An issue is ready for closure only after the agreed completion conditions are met.
