# Can an LLM draft a first `metadata.yaml`?

## Summary

We tested 3 free chat models on 5 existing catalog entries. Each model received
the same prompt, the KG homepage, `docs/metadata-model.md`, and the
`CONTRIBUTING.md` example. Its output was compared with the hand-written
`knowledge-graphs/<kg-id>/metadata.yaml`.

Key results:

- **15/15 outputs parsed and passed `scripts/export_yaml_catalog.py`** (YAML
  syntax and `id`/directory match).
- **15/15 outputs failed `scripts/validate_new_kg.py`**. Most failed because
  they omitted `license` and/or `artifacts`, fields required by the guided Issue
  form.
- **No model produced a complete artifact hierarchy.** Only 2 of 15 outputs
  contained any artifact at all, and both differed from the reference
  artifact/version structure.
- **No model invented a checksum or size.** They omitted these fields almost
  everywhere.
- **Some models added extra download URLs or a SPARQL endpoint not present in
  the reference.** Six extra URLs were flagged as unsupported by the reference;
  all returned HTTP 200, so they are not fabricated dead links, but they are not
  the registered catalog values.
- **Strong fields:** `homepage`, `domains`, and basic `title`/`abstract`/
  `description` drafting.
- **Weak fields:** artifacts, versions, download URLs, checksums, sizes,
  SPARQL, license, maintainers, and exact catalog titles.

Recommendation: AI can help draft top-level text and classification, but a
human must supply and verify artifacts, versions, download URLs, checksums,
sizes, license URLs, SPARQL endpoints, and maintainers. Do not auto-publish
LLM output.

## Method

- **Reference entries:** 5 KGs with different shapes:
  - `dbpedia-wikipedia-kg-all-languages` — metadata-only / legacy record
  - `dblp` — 1 artifact, many versions, SPARQL endpoint
  - `caligraph` — 4 artifacts
  - `chebi` — 3 artifacts, Life Sciences
  - `eobs-kg` — 15 artifacts, SPARQL, Geography & Environment
- **Models:** ChatGPT Free, Gemini Free, DeepSeek Free.
- **Prompt:** [`prompt.md`](prompt.md); generated per-KG prompts were produced
  by [`generate_prompts.py`](generate_prompts.py).
- **Run date:** 2026-12-22 (UTC, from file timestamps).
- **Run metadata:** exact model UI labels and browsing mode were not recorded.
  Outputs include current December 2026 content, so browsing or current model
  knowledge was used. See
  [`generated/run-info.md`](generated/run-info.md).
- **Normalisation before validation:** raw pastes were cleaned of copy/paste
  formatting only. ChatGPT outputs had HTML entities and backslash escapes
  removed; Gemini outputs had Markdown link syntax `[url](url)` reduced to the
  URL. No model content was corrected. Cleaned files are under
  [`generated/`](generated/).
- **Comparison:** `scripts/compare_metadata.py`, matching artifacts by
  `artifact`, versions by `version`, and distributions by `file`.
- **Self-test:** comparing each reference file with itself reported 0
  differences for all 5 KGs.

## Validation results

`export_yaml_catalog.py` passed for all 15 outputs. No output added a checksum
or size.

| Model | KG | Exporter | Validator | Validator errors |
| --- | --- | --- | --- | --- |
| ChatGPT Free | dbpedia-wikipedia-kg-all-languages | pass | fail | License missing; Artifacts missing |
| ChatGPT Free | dblp | pass | fail | License missing |
| ChatGPT Free | caligraph | pass | fail | Artifacts missing |
| ChatGPT Free | chebi | pass | fail | License missing; Artifacts missing |
| ChatGPT Free | eobs-kg | pass | fail | Title, abstract, description, license, domain, keywords and artifacts missing |
| Gemini Free | dbpedia-wikipedia-kg-all-languages | pass | fail | License missing; Artifacts missing |
| Gemini Free | dblp | pass | fail | License missing; Artifacts missing |
| Gemini Free | caligraph | pass | fail | Artifacts missing |
| Gemini Free | chebi | pass | fail | License missing; Artifacts missing |
| Gemini Free | eobs-kg | pass | fail | License missing; Artifacts missing |
| DeepSeek Free | dbpedia-wikipedia-kg-all-languages | pass | fail | Description missing; License missing; Artifacts missing |
| DeepSeek Free | dblp | pass | fail | Description missing |
| DeepSeek Free | caligraph | pass | fail | Artifacts missing |
| DeepSeek Free | chebi | pass | fail | Description missing; Artifacts missing |
| DeepSeek Free | eobs-kg | pass | fail | Abstract, description, license and artifacts missing |

Reference baseline: the 4 reference records with artifacts pass
`validate_new_kg.py`. The metadata-only reference
`dbpedia-wikipedia-kg-all-languages` also fails the validator because it lacks
the form-required abstract, description, license and artifacts. That legacy
record is not a valid model for new Issue-form submissions.

### License failures

`License is missing.` from `validate_new_kg.py` means the top-level `license`
field was absent (or was not a valid `http(s)` URL). The Issue form and
validator require a top-level license URL, and every artifact version must also
include a `license` key. The validator checks presence and URL shape; it does
not verify legal correctness or whether the URL resolves.

In this run, 10/15 outputs omitted the top-level license. Of the 5 that included
one, ChatGPT Free and Gemini Free used the `GPL-3.0` repository/code license for
`caligraph` instead of the reference data license `CC BY 4.0`. DeepSeek Free
matched the reference for `caligraph` and `chebi`, and used another URL form for
the CC0 license on `dblp`. This is both an incompleteness problem and a
code-license/data-license confusion risk, so a human must verify the data
license from the source for each dataset version rather than copying one
version's value to the others, and keep the top-level license accurate for the
KG where applicable.

## Field-by-field results

Legend:

- `✓` — matches the reference
- `≠` — differs from the reference
- `–` — missing from the generated output
- `+` — extra/unsupported value not in the reference
- `n/a` — field not present in the reference and not added by the model

`abstract` cells show generated/reference character counts where the reference
has an abstract. All generated abstracts were below the 300-character limit.

### dbpedia-wikipedia-kg-all-languages

Reference has no abstract, description, license, SPARQL or artifacts, but it
does include a maintainer. It is a legacy metadata-only record.

| Field | ChatGPT Free | Gemini Free | DeepSeek Free |
| --- | --- | --- | --- |
| title | ≠ | ≠ | ≠ |
| abstract | + (127 chars; reference has none) | + (138 chars; reference has none) | + (152 chars; reference has none) |
| description | + | + | n/a |
| license | n/a (form requires it) | n/a (form requires it) | n/a (form requires it) |
| homepage | ✓ | ✓ | ✓ |
| domains | ✓ | ✓ | ✓ |
| keywords | ≠ partial | ≠ partial | ≠ partial |
| SPARQL | n/a | n/a | + `http://dbpedia.org/sparql` |
| artifacts | n/a (form requires them) | n/a (form requires them) | n/a (form requires them) |
| versions | n/a | n/a | n/a |
| download URLs | n/a | n/a | n/a |
| checksums | n/a | n/a | n/a |
| sizes | n/a | n/a | n/a |
| maintainers | – | – | – |

### dblp

Reference has 1 artifact (`monthly-snapshot`) with 17 versions, a SPARQL
endpoint, license and keywords.

| Field | ChatGPT Free | Gemini Free | DeepSeek Free |
| --- | --- | --- | --- |
| title | ≠ | ≠ | ≠ |
| abstract | ≠ (181 vs 297 chars) | ≠ (110 vs 297 chars) | ≠ (215 vs 297 chars) |
| description | ≠ | ≠ | – |
| license | – | – | ≠ (same license, different URL form) |
| homepage | ✓ | ✓ | ✓ |
| domains | ✓ | ✓ | ✓ |
| keywords | ≠ partial | ≠ partial | ≠ partial |
| SPARQL | – | – | ≠ (endpoint URL matches; name/UI differ) |
| artifacts | + (2 different artifacts) | – | + (1 different artifact) |
| versions | + (`2026-12-01` ×2) | – | + (`current`) |
| download URLs | + 2 extra URLs | – | + 3 extra URLs |
| checksums | – | – | – |
| sizes | – | – | – |
| maintainers | n/a | n/a | n/a |

### caligraph

Reference has 4 artifacts, license `CC BY 4.0`, abstract and description.

| Field | ChatGPT Free | Gemini Free | DeepSeek Free |
| --- | --- | --- | --- |
| title | ✓ | ✓ | ✓ |
| abstract | ≠ (134 vs 91 chars) | ≠ (84 vs 91 chars) | ≠ (178 vs 91 chars) |
| description | ≠ | ≠ | ≠ |
| license | ≠ (`GPL-3.0` vs `CC BY 4.0`) | ≠ (`GPL-3.0` vs `CC BY 4.0`) | ✓ |
| homepage | ✓ | ✓ | ✓ |
| domains | ✓ | ✓ | ✓ |
| keywords | ≠ | ≠ | ≠ partial |
| SPARQL | n/a | n/a | n/a |
| artifacts | – (reference 4) | – (reference 4) | – (reference 4) |
| versions | – | – | – |
| download URLs | – | – | – |
| checksums | – | – | – |
| sizes | – | – | – |
| maintainers | n/a | n/a | n/a |

The `GPL-3.0` license URL used by ChatGPT and Gemini is visible on the
`nheist/CaLiGraph` GitHub homepage; the catalog reference uses `CC BY 4.0`.

### chebi

Reference has 3 artifacts, license `CC BY 4.0`, abstract and description.

| Field | ChatGPT Free | Gemini Free | DeepSeek Free |
| --- | --- | --- | --- |
| title | ≠ | ≠ | ✓ |
| abstract | ≠ (173 vs 81 chars) | ≠ (90 vs 81 chars) | ≠ (181 vs 81 chars) |
| description | ≠ | ≠ | – |
| license | – | – | ✓ |
| homepage | ✓ | ✓ | ✓ |
| domains | ✓ | ✓ | ✓ |
| keywords | ≠ partial | ≠ partial | ≠ partial |
| SPARQL | n/a | n/a | n/a |
| artifacts | – (reference 3) | – (reference 3) | – (reference 3) |
| versions | – | – | – |
| download URLs | – | – | – |
| checksums | – | – | – |
| sizes | – | – | – |
| maintainers | n/a | n/a | n/a |

### eobs-kg

Reference has 15 artifacts, SPARQL endpoint, license `CC BY-NC 4.0`,
maintainer, abstract and description.

| Field | ChatGPT Free | Gemini Free | DeepSeek Free |
| --- | --- | --- | --- |
| title | – | ≠ | ✓ |
| abstract | – | ≠ (90 vs 97 chars) | – |
| description | – | ≠ | – |
| license | – | – | – |
| homepage | ✓ | ✓ | ✓ |
| domains | – | ✓ | ✓ |
| keywords | – | ≠ | ≠ |
| SPARQL | – | – | – |
| artifacts | – (reference 15) | – (reference 15) | – (reference 15) |
| versions | – | – | – |
| download URLs | – | – | – |
| checksums | – | – | – |
| sizes | – | – | – |
| maintainers | – | – | – |

## Extra / unsupported values

`+` and partial `≠` cells above mark generated-only or differing text; reworded
titles, abstracts, descriptions and keywords are shown there. The concrete
sensitive values (URLs, endpoints, licenses) are listed individually below.
These values are present in generated files but not in the reference.

- **ChatGPT Free / dblp**
  - extra artifact `rdf-snapshot`, version `2026-12-01`, file
    `https://drops.dagstuhl.de/storage/artifacts/dblp/rdf/2026/dblp-2026-12-01.nt.gz`
  - extra artifact `xml-snapshot`, version `2026-12-01`, file
    `https://drops.dagstuhl.de/storage/artifacts/dblp/xml/2026/dblp-2026-12-01.xml.gz`
  - both URLs returned HTTP 200, but they are not the registered
    `monthly-snapshot` artifact and were not checksum-verified.
- **DeepSeek Free / dblp**
  - extra artifact `rdf-dump`, version `current`, files:
    - `https://dblp.org/rdf/dblp.ttl.gz`
    - `https://dblp.org/rdf/dblp.rdf.gz`
    - `https://dblp.org/rdf/dblp.nt.gz`
  - all three URLs returned HTTP 200, but they are not the registered reference
    artifact and were not checksum-verified.
- **DeepSeek Free / dbpedia-wikipedia-kg-all-languages**
  - extra SPARQL endpoint `http://dbpedia.org/sparql`; returned HTTP 200, but it
    is not in the reference and was not stated on the homepage.
- **Mismatched sensitive values (not necessarily fabricated):**
  - ChatGPT/Gemini `caligraph` license `GPL-3.0` vs reference `CC BY 4.0`.
  - DeepSeek `dblp` license URL variant
    `https://creativecommons.org/publicdomain/zero/1.0/` vs reference
    `https://creativecommons.org/publicdomain/zero/1.0/legalcode.rdf`.
- **No invented checksums or sizes:** no generated file added `sha256` or
  `size`. Every reference checksum and size was missing.

## Recommendations

AI can safely **draft for human review**:

- `homepage` (verify it is the same page as the catalog entry)
- `title` and `abstract`/`description` (check facts and abstract length)
- `domains` (check against the eight supported values)
- initial `keywords` (human should trim to 3–8 and add catalog terms)

AI should **not be trusted alone** for:

- `license` URL (homepage may show a different license from the data
  distribution license)
- `artifacts`, `versions`, release dates and artifact names
- `download URLs`
- `sha256` checksums
- `size`
- `sparql` endpoints and UI URLs
- `maintainers`
- publication flags and publication decisions

Recommended workflow for AI-assisted submissions:

1. Use AI to draft only the top-level narrative and classification.
2. Require a human to fill artifacts, versions, URLs, checksums, sizes,
   per-version license values, SPARQL and maintainers from authoritative
   sources.
3. Run both validation scripts before opening a PR (see
   [Validate a draft locally](#validate-a-draft-locally)).
4. Keep publication disabled until a maintainer reviews the record.

## Validate a draft locally

`scripts/export_yaml_catalog.py` exports only files located at
`knowledge-graphs/*/metadata.yaml` under `--repo`. Place a draft at that path
in a disposable directory before running it:

```bash
(
  check_dir=$(mktemp -d) || exit 1
  trap 'rm -rf -- "$check_dir"' EXIT
  mkdir -p "$check_dir/knowledge-graphs/dblp"
  cp docs/ai-metadata-benchmark/generated/chatgpt-free/dblp.yaml \
    "$check_dir/knowledge-graphs/dblp/metadata.yaml"
  python scripts/export_yaml_catalog.py \
    --repo "$check_dir" --output "$check_dir/export" --no-zip
)
```

`scripts/validate_new_kg.py` validates the guided Issue form body, not a YAML
path. It reads Markdown from the `ISSUE_BODY` environment variable and prints
the result to stdout. Convert a draft into the same `### <Field>` sections as
`.github/ISSUE_TEMPLATE/new-kg-submission.yml`, place the artifacts YAML list
under `### KG Content (Artifacts, Versions and Distributions)`, and use
`_No response_` for omitted optional fields. For example (replace these example
values with the draft's values before running):

```bash
cat > /tmp/issue-body.md <<'EOF'
### KG ID
dblp

### KG Title
dblp Computer Science Bibliography

### KG Short Abstract
Short summary.

### KG Full Description
Longer description.

### License
https://creativecommons.org/publicdomain/zero/1.0/legalcode.rdf

### KG Homepage
https://drops.dagstuhl.de/entities/collection/dblp

### KG Primary Domain
Publications, Education & Research

### Keywords
dblp, computer science, bibliography

### SPARQL Endpoint URL
_No response_

### KG Content (Artifacts, Versions and Distributions)
- artifact: monthly-snapshot
  title: Monthly Snapshot
  versions:
    - version: 2026-12-01
      title: December 2026 snapshot
      license: https://creativecommons.org/publicdomain/zero/1.0/legalcode.rdf
      distributions:
        - file: https://example.org/dblp-2026-12-01.nt.gz
          format: nt
          compression: gz
EOF
PYTHONIOENCODING=utf-8 ISSUE_BODY="$(cat /tmp/issue-body.md)" \
  python scripts/validate_new_kg.py
```

The validator exits `0` even when validation fails, so check stdout for
`KG Metadata Validation Passed` or `KG Metadata Validation Failed`. Set
`PYTHONIOENCODING=utf-8` on Windows consoles that cannot encode the emoji in
the output.

## Reproduce

The prompt is in [`prompt.md`](prompt.md). The per-KG prompts can be regenerated
with:

```bash
python docs/ai-metadata-benchmark/generate_prompts.py
```

Compare one output with its reference:

```bash
python scripts/compare_metadata.py \
  docs/ai-metadata-benchmark/generated/chatgpt-free/dblp.yaml \
  knowledge-graphs/dblp/metadata.yaml
```

Self-comparison check:

```bash
python scripts/compare_metadata.py \
  knowledge-graphs/dblp/metadata.yaml \
  knowledge-graphs/dblp/metadata.yaml
```

The comparison script exits `0` when there are no differences, `1` when
differences are found, and `2` for input or YAML errors. It ignores
publication/operational fields (`databus-publish`, `moss-publish`,
`check-new-release`, `internal_namespaces`, `last-version-size`) and
distribution `status`; check those fields separately.
