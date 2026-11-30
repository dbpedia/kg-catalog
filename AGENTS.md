# DBpedia KG Catalog

This repository (`dbpedia/kg-catalog`) maintains submitted KG metadata. GitHub Actions publish reviewed records to Databus and MOSS for the separate `dbpedia/kg-catalog-web` frontend. Keep processing in repository scripts and GitHub Actions. Dataset providers host the files.

## Metadata and code

- Treat `knowledge-graphs/<kg-id>/metadata.yaml` as the primary source of truth. Match the YAML `id` to the directory name and follow `docs/metadata-model.md`.
- Append releases under the relevant artifact. Preserve historical versions, distribution URLs, licenses, sizes, and checksums even when files become inaccessible. Registration and publication establish a metadata record. Current download availability requires separate evidence. The URL checker skips distributions already marked `active`.
- `databus-publish` and `moss-publish` independently request publication or republication. Successful publishers clear their flag. A false flag conveys no current publication status.
- Keep KG-specific release checkers beside their YAML and reference them through `check-new-release`. Shared Python utilities belong in `scripts/`, submission forms in `.github/ISSUE_TEMPLATE/`, and automation in `.github/workflows/`. Reuse the affected workflow’s Python version and dependencies.

## Development and validation

Follow `CONTRIBUTING.md`. From the repository root, use Python 3 with PyYAML 6.x (install in a virtual environment with `python3 -m pip install 'PyYAML>=6,<7'` if needed). Check YAML syntax and directory IDs with the exporter. It replaces its output directory, so use a disposable path and clean it up on exit.

```sh
(
  check_dir=$(mktemp -d) || exit 1
  trap 'rm -rf -- "$check_dir"' EXIT
  python3 scripts/export_yaml_catalog.py --repo . --output "$check_dir/export" --no-zip
)
```

Review field semantics and historical continuity separately. Issue-form validation runs on labeled Issue events. Direct YAML pull requests lack equivalent CI validation. Test checker and publisher changes on copied records with external writes mocked, including legacy records with missing fields.

## Publication and frontend coordination

- Databus publishes group, artifact, version, and distribution metadata. MOSS supplies KG-level enrichment, including derived size and update frequency. Coordinate identifier, RDF predicate, metadata meaning, and statistics changes with the frontend. Agree on version coverage, availability evidence, byte units, and treatment of missing sizes before changing either producer or consumer.
- In MOSS, `publish_to_moss_http.py` owns the YAML mapping listed in `docs/metadata-model.md`, `update_kg_sizes.py` owns the computed group and catalog `dcat:byteSize`, and `update_kg_update_frequency.py` owns group `moss:updatesLast180Days`. Read the existing entry, change only owned statements, and preserve shared or annotated blank nodes. Use the shared MOSS save helper for authenticated writes.
- A push to `main` touching `knowledge-graphs/**/*.yaml` triggers `check_and_publish.yml`. It checks URLs, processes flagged records across the catalog, and writes YAML updates back. The daily checker can dispatch this workflow. After partial failure, inspect both services and the YAML before retrying.
- Monthly GitHub Releases contain metadata snapshots. Manual snapshot runs default to `publish: false` for artifact review. Obtain explicit approval before triggering production publication through a qualifying merge, workflow dispatch, live publisher, or GitHub Release. See `docs/automation.md`, `docs/operations.md`, and `docs/releases.md`.
