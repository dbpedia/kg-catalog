"""Resolve exact Databus distributions against a catalog YAML registration."""

from collections import defaultdict
from dataclasses import dataclass
import re

from rdflib import URIRef

from update_kg_sizes import CATALOG, complete_rows, term


FIELDS = "group artifact version label distribution file url sha256"


@dataclass(frozen=True)
class Registration:
    group: str
    version: str
    distribution: str
    file: str
    url: str
    published_sha256: str | None
    expected_sha256: str | None
    checksum_issue: str | None
    registered_bytes: int | None = None
    active: bool = False


def read_releases(versions):
    """Fetch metadata only. Keep incomplete distribution rows visible to the caller."""
    requested = set(versions)
    if not requested:
        return {}
    values = " ".join(URIRef(version).n3() for version in sorted(requested))
    query = f"""
SELECT DISTINCT {' '.join('?' + field for field in FIELDS.split())} WHERE {{
  VALUES ?version {{ {values} }}
  ?version a db:Version .
  OPTIONAL {{ ?version db:group ?group }}
  OPTIONAL {{ ?version db:artifact ?artifact }}
  OPTIONAL {{ ?version dct:hasVersion ?label }}
  OPTIONAL {{
    ?version dcat:distribution ?distribution .
    OPTIONAL {{ ?distribution db:file ?file }}
    OPTIONAL {{ ?distribution dcat:downloadURL ?url }}
    OPTIONAL {{ ?distribution db:sha256sum ?sha256 }}
  }}
}}"""
    by_version = defaultdict(list)
    for row in complete_rows(query, FIELDS):
        by_version[term(row, "version", "uri")].append(row)
    if by_version.keys() != requested:
        raise ValueError("Databus did not return exactly the requested releases")
    return dict(by_version)


def _belongs_to_version(uri, version, separator):
    base, _, suffix = uri.rpartition(separator)
    return base == version and bool(suffix)


def _valid_sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value) is not None


def _checksum_issue(expected, published):
    if expected is None:
        return "missing-expected-checksum"
    if not _valid_sha256(expected):
        return "invalid-expected-checksum"
    if published is None:
        return "missing-published-checksum"
    if not _valid_sha256(published):
        return "invalid-published-checksum"
    if expected.lower() != published.lower():
        return "checksum-metadata-disagreement"
    return None


class MissingYamlRegistration(ValueError):
    pass


def reconcile_version(metadata, version, rows):
    """Join a single published release to YAML without guessing file identities."""
    group = f"{CATALOG}/{metadata['id']}"
    if metadata.get("databus-account") != CATALOG.rsplit("/", 1)[1]:
        raise ValueError(f"YAML account does not match the catalog: {group}")
    artifact_uri = version.rpartition("/")[0]
    artifacts = [artifact for artifact in metadata.get("artifacts", [])
                 if f"{group}/{artifact['artifact'].replace(' ', '-')}" == artifact_uri]
    if not artifacts:
        raise MissingYamlRegistration("No matching artifact in YAML")
    if len(artifacts) != 1:
        raise ValueError(f"Expected exactly one YAML artifact for {version}")
    candidates = [release for release in artifacts[0].get("versions", [])
                  if f"{artifact_uri}/{str(release['version']).replace(' ', '-')}" == version]
    if not candidates:
        raise MissingYamlRegistration("No matching release in YAML")
    if len(candidates) != 1:
        raise ValueError(f"Expected exactly one YAML release for {version}")
    release = candidates[0]
    label = str(release["version"])
    yaml_by_url = {}
    for distribution in release.get("distributions", []):
        url = distribution.get("file")
        if not isinstance(url, str) or not url or url in yaml_by_url:
            raise ValueError(f"Missing or ambiguous YAML provider URL for {version}")
        yaml_by_url[url] = distribution

    registrations = []
    parts, files, urls = set(), set(), set()
    for row in rows:
        fields = ("group", "artifact", "version", "label", "distribution", "file", "url")
        if any(field not in row for field in fields):
            raise ValueError(f"Incomplete Databus distribution metadata for {version}")
        if (term(row, "group", "uri"), term(row, "artifact", "uri"), term(row, "version", "uri"),
                term(row, "label", "literal")) != (group, artifact_uri, version, label):
            raise ValueError(f"Inconsistent Databus release membership for {version}")
        part, file, url = (term(row, field, "uri") for field in ("distribution", "file", "url"))
        if not (_belongs_to_version(part, version, "#") and _belongs_to_version(file, version, "/")):
            raise ValueError(f"Databus distribution or file is outside {version}")
        if part in parts or file in files or url in urls:
            raise ValueError(f"Ambiguous Databus distribution mapping for {version}")
        if url not in yaml_by_url:
            raise ValueError(f"Published provider URL has no YAML match for {version}")
        published = term(row, "sha256", "literal") if "sha256" in row else None
        expected = yaml_by_url[url].get("sha256")
        size = yaml_by_url[url].get("size")
        # The publisher uses one byte as its fallback for an unknown file size.
        registered_bytes = size if type(size) is int and size >= 0 and size != 1 else None
        registrations.append(Registration(
            group, version, part, file, url,
            published.lower() if _valid_sha256(published) else published,
            expected.lower() if _valid_sha256(expected) else None,
            _checksum_issue(expected, published),
            registered_bytes, yaml_by_url[url].get("status") == "active",
        ))
        parts.add(part)
        files.add(file)
        urls.add(url)
    if not registrations or urls != yaml_by_url.keys():
        raise ValueError(f"Published distributions do not cover the YAML release {version}")
    return registrations
