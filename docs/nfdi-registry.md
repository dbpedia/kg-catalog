# Import candidates from the NFDI KG Registry

The importer reads the [NFDI registry](https://kgi.services.base4nfdi.de/kg_registry/)
SPARQL endpoint and produces a JSON inventory for review. It compares titles
and landing pages with existing catalog records to flag possible duplicates.
These matches are suggestions and cannot establish identity on their own.

Install PyYAML in a virtual environment and run from the repository root.

```sh
python3 -m pip install 'PyYAML>=6,<7'
python3 scripts/import_nfdi_registry.py > /tmp/nfdi-candidates.json
```

Review the source URI, description, landing pages, download and access URLs,
and possible catalog matches. An access URL can be a service or a web page.
The importer does not treat it as an RDF file.

To stage a new record, prepare a YAML list of reviewed mappings. Each mapping
requires `source`, `id`, `domains`, `license`, `keywords`, `version`, and
`downloads` or `distributions`. Supply `homepage`, `title`, or `description` to
override registry values when needed. The `downloads` option selects URLs from
the inventory and recognizes RDF and compression suffixes. Use `distributions`
for direct file URLs verified with the provider, including when the registry
links to a landing page. Each distribution requires `file` and `format` and may
include `compression`, `sha256`, and `size` in bytes. Select files belonging to
the same release.
Confirm the license, version, and domain against the provider before staging.
Supported domains are listed in the [metadata model](metadata-model.md#supported-domains).

```yaml
# Replace every value with information verified for the selected registry entry.
- source: http://kgi.services.base4nfdi.de/entity/REPLACE
  id: replace-with-new-id
  domains: [Cross-domain]
  license: https://example.org/verified-license
  keywords: [rdf, knowledge graph, example]
  version: '2026-12-01'
  distributions:
    - file: https://example.org/verified-release.ttl.gz
      format: ttl
      compression: gz
```

```sh
python3 scripts/import_nfdi_registry.py --reviewed reviewed.yaml --draft-dir /tmp/nfdi-drafts
```

Review the staged YAML and compare it with the provider before submitting a
catalog pull request. Drafts retain the registry source in the description,
mark distributions pending, and leave both publication flags false. The tool
refuses existing IDs and existing draft files. It does not update catalog
records, fetch dataset payloads, or publish to external services. Reconcile
possible duplicates manually before selecting a new ID.
