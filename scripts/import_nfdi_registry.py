#!/usr/bin/env python3
"""Read the NFDI KG Registry and prepare reviewable catalog candidates.

The default operation prints JSON. Draft creation requires a separate file of
human reviewed mappings and writes only new files in a staging directory.
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import yaml

ENDPOINT = "https://sparql.kgi.services.base4nfdi.de/api/"
DOMAINS = {
    "Cross-domain", "Geography & Environment", "Government & Public Sector",
    "Life Sciences & Health", "Economy, Industry & Infrastructure",
    "Publications, Education & Research", "Media, Culture & Entertainment",
    "Linguistics, Social & Digital Knowledge Systems",
}
QUERY = """PREFIX dcat: <http://www.w3.org/ns/dcat#>
PREFIX dct: <http://purl.org/dc/terms/>
SELECT DISTINCT ?dataset ?title ?description ?landing ?license ?download ?access
WHERE {
  ?dataset a dcat:Dataset ; dct:title ?title .
  OPTIONAL { ?dataset dct:description ?description }
  OPTIONAL { ?dataset dcat:landingPage ?landing }
  OPTIONAL { ?dataset dct:license ?license }
  OPTIONAL {
    ?dataset dcat:distribution ?distribution .
    OPTIONAL { ?distribution dcat:downloadURL ?download }
    OPTIONAL { ?distribution dcat:accessURL ?access }
  }
}
ORDER BY ?dataset ?title
"""
FORMATS = {"ttl", "nt", "nq", "rdf", "trig", "ntriples", "nquads"}
COMPRESSIONS = {"gz", "bz2", "zip", "xz", "zst"}


def http_url(value):
    if not isinstance(value, str):
        return False
    parts = urlsplit(value)
    return parts.scheme in {"http", "https"} and bool(parts.netloc) and not parts.username


def fetch_rows():
    url = ENDPOINT + "?" + urlencode({"query": QUERY, "format": "application/sparql-results+json"})
    request = Request(url, headers={"Accept": "application/sparql-results+json",
                                    "User-Agent": "DBpedia-KG-Catalog-Registry-Importer/1.0"})
    with urlopen(request, timeout=30) as response:
        data = response.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024:
        raise ValueError("Registry response exceeded 16 MiB")
    rows = json.loads(data)["results"]["bindings"]
    if not isinstance(rows, list):
        raise ValueError("Invalid SPARQL response")
    return rows


def collect_candidates(rows):
    candidates = {}
    for row in rows:
        source = row.get("dataset", {}).get("value")
        if not http_url(source):
            continue
        item = candidates.setdefault(source, defaultdict(set))
        for field in ("title", "description", "landing", "license", "download", "access"):
            value = row.get(field, {}).get("value")
            if value:
                item[field].add(value)
        # Preserve language tags for deterministic English preference.
        title = row.get("title", {})
        if title.get("value") and title.get("xml:lang", "").lower().split("-")[0] == "en":
            item["english_title"].add(title["value"])
    return {source: {key: sorted(values) for key, values in sorted(item.items())}
            for source, item in sorted(candidates.items())}


def normalized(value):
    return re.sub(r"[^a-z0-9]+", "", str(value).lower())


def catalog_index(repo):
    catalog = repo / "knowledge-graphs"
    if not catalog.is_dir():
        raise ValueError(f"Catalog directory not found: {catalog}")
    index = []
    for path in sorted(catalog.glob("*/metadata.yaml")):
        record = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError(f"Invalid catalog record: {path}")
        index.append((record.get("id", path.parent.name), record.get("title", ""),
                      record.get("homepage", "")))
    return index


def add_matches(candidates, index):
    for item in candidates.values():
        titles = {normalized(v) for v in item.get("title", []) if normalized(v)}
        pages = {v.rstrip("/") for v in item.get("landing", []) if http_url(v)}
        item["possible_catalog_matches"] = [
            kg_id for kg_id, title, homepage in index
            if (title and normalized(title) in titles) or
               (isinstance(homepage, str) and homepage.rstrip("/") in pages)
        ]
    return candidates


def infer_distribution(url):
    """Only infer well known file suffixes on explicit download URLs."""
    if not http_url(url):
        return None
    name = urlsplit(url).path.lower().rsplit("/", 1)[-1]
    parts = name.split(".")
    compression = parts[-1] if len(parts) >= 3 and parts[-1] in COMPRESSIONS else None
    if compression:
        parts.pop()
    if len(parts) < 2 or parts[-1] not in FORMATS:
        return None
    result = {"file": url, "format": parts[-1], "status": "pending"}
    if compression:
        result["compression"] = compression
    return result


def make_drafts(candidates, reviews, existing_ids):
    if not isinstance(reviews, list):
        raise ValueError("Review file must contain a list of mappings")
    drafts = {}
    for review in reviews:
        if not isinstance(review, dict):
            raise ValueError("Each review must be a mapping")
        source = review.get("source")
        if source not in candidates:
            raise ValueError(f"Unknown registry source: {source}")
        kg_id = review.get("id", "")
        if not isinstance(kg_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", kg_id):
            raise ValueError("A valid lowercase KG ID is required")
        if kg_id in existing_ids or kg_id in drafts:
            raise ValueError(f"KG ID already exists: {kg_id}")
        candidate = candidates[source]
        domains = review.get("domains")
        if not isinstance(domains, list) or not domains or any(d not in DOMAINS for d in domains):
            raise ValueError(f"Choose supported domains for {kg_id}")
        license_url = review.get("license")
        homepage = review.get("homepage") or next(iter(candidate.get("landing", [])), "")
        if not http_url(license_url) or not http_url(homepage):
            raise ValueError(f"Verified license and homepage URLs required for {kg_id}")
        title = review.get("title") or next(iter(candidate.get("english_title") or candidate.get("title", [])), "")
        description = review.get("description") or next(iter(candidate.get("description", [])), "")
        keywords = review.get("keywords")
        version = review.get("version")
        if not isinstance(title, str) or not title.strip() or not isinstance(description, str) or not description.strip():
            raise ValueError(f"Title and description required for {kg_id}")
        if not isinstance(keywords, list) or not keywords or not all(isinstance(k, str) and k.strip() for k in keywords):
            raise ValueError(f"Reviewed keywords required for {kg_id}")
        if not isinstance(version, str) or not version.strip():
            raise ValueError(f"Reviewed version required for {kg_id}")
        distributions = []
        declared = review.get("distributions")
        if declared is not None:
            if not isinstance(declared, list) or not declared:
                raise ValueError(f"Provide reviewed distributions for {kg_id}")
            for dist in declared:
                if not isinstance(dist, dict) or not http_url(dist.get("file")) or dist.get("format") not in FORMATS:
                    raise ValueError(f"Invalid reviewed distribution for {kg_id}")
                entry = {"file": dist["file"], "format": dist["format"], "status": "pending"}
                if "compression" in dist:
                    if dist["compression"] not in COMPRESSIONS:
                        raise ValueError(f"Invalid compression for {kg_id}")
                    entry["compression"] = dist["compression"]
                if "sha256" in dist:
                    if not isinstance(dist["sha256"], str) or not re.fullmatch(r"[0-9a-fA-F]{64}", dist["sha256"]):
                        raise ValueError(f"Invalid SHA-256 for {kg_id}")
                    entry["sha256"] = dist["sha256"].lower()
                if "size" in dist:
                    if type(dist["size"]) is not int or dist["size"] < 0:
                        raise ValueError(f"Invalid byte size for {kg_id}")
                    entry["size"] = dist["size"]
                distributions.append(entry)
        else:
            downloads = review.get("downloads")
            if not isinstance(downloads, list) or not downloads:
                raise ValueError(f"Select reviewed downloads or distributions for {kg_id}")
            for url in dict.fromkeys(downloads):
                dist = infer_distribution(url)
                if url not in candidate.get("download", []) or not dist:
                    raise ValueError(f"Unrecognized registry download for {kg_id}: {url}")
                distributions.append(dist)
        drafts[kg_id] = {
            "databus-account": "knowledge-graph-catalog", "id": kg_id, "title": title,
            "abstract": description[:300], "description": description + "\n\nRegistry source: " + source,
            "license": license_url,
            "homepage": homepage, "domains": domains, "keywords": keywords,
            "moss-publish": False, "databus-publish": False,
            "artifacts": [{"artifact": "data", "title": title, "versions": [
                {"version": version, "title": version, "license": license_url,
                 "distributions": distributions}]}],
        }
    return drafts


def write_drafts(output, drafts, repo):
    output = output.resolve()
    source = (repo / "knowledge-graphs").resolve()
    if output == source or source in output.parents:
        raise ValueError("Stage drafts outside knowledge-graphs for review")
    targets = []
    for kg_id, record in drafts.items():
        target = output / kg_id / "metadata.yaml"
        if target.is_symlink():
            raise ValueError("A draft already exists; choose a new staging directory")
        target = target.resolve()
        if output not in target.parents or target == source or source in target.parents:
            raise ValueError("Draft targets must stay inside the staging directory and outside knowledge-graphs")
        targets.append((target, record))
    if any(path.exists() for path, _ in targets):
        raise ValueError("A draft already exists; choose a new staging directory")
    for path, record in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            yaml.safe_dump(record, stream, sort_keys=False, allow_unicode=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--reviewed", type=Path, help="YAML list of reviewed source mappings")
    parser.add_argument("--draft-dir", type=Path, help="Staging directory for new YAML drafts")
    args = parser.parse_args()
    if bool(args.reviewed) != bool(args.draft_dir):
        parser.error("--reviewed and --draft-dir must be supplied together")
    try:
        index = catalog_index(args.repo)
        candidates = add_matches(collect_candidates(fetch_rows()), index)
        if args.reviewed:
            reviews = yaml.safe_load(args.reviewed.read_text(encoding="utf-8"))
            drafts = make_drafts(candidates, reviews, {row[0] for row in index})
            write_drafts(args.draft_dir, drafts, args.repo)
            print(f"Staged {len(drafts)} drafts in {args.draft_dir}", file=sys.stderr)
        else:
            print(json.dumps(candidates, indent=2, ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as error:
        print(f"Registry import failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
