#!/usr/bin/env python3
"""Compare a generated KG metadata.yaml with a hand-written reference record.

Usage:
    python scripts/compare_metadata.py GENERATED REFERENCE [--json]

The comparison is intentionally metadata-aware:

* artifacts are matched by ``artifact``;
* versions are matched by ``version``;
* distributions are matched by ``file``;
* ``domains`` and ``keywords`` are compared as sets;
* publication/operational fields are ignored: ``databus-publish``,
  ``moss-publish``, ``check-new-release``, ``internal_namespaces``,
  ``last-version-size``, and distribution ``status``;
* values present only in the generated file are reported as ``EXTRA`` and
  marked ``[INVENTED?]`` when they are download URLs, checksums, sizes,
  licenses, homepages, or endpoint URLs (including sensitive descendants of
  extra artifacts, versions, or SPARQL collections).

Exit codes:
    0  no differences
    1  differences found
    2  input or YAML error
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml


IGNORED_TOP_LEVEL = {
    "check-new-release",
    "databus-publish",
    "internal_namespaces",
    "last-version-size",
    "moss-publish",
}

IGNORED_DISTRIBUTION_FIELDS = {"status"}

SENSITIVE_PATH_PARTS = (
    "file",
    "sha256",
    "size",
    "url",
    "license",
    "homepage",
    "distributions[",
    "sparql[",
)

SENSITIVE_FIELD_NAMES = (
    "file",
    "sha256",
    "size",
    "url",
    "license",
    "homepage",
)

MISSING = object()


def validate_field_names(value: Any, path: str = "<root>") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError(f"Non-string YAML field name at {path}: {key!r}")
            validate_field_names(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            validate_field_names(child, f"{path}[{index}]")


def load_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Cannot read {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML in {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a YAML mapping")
    try:
        validate_field_names(data)
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    return data


def clean_text(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, str):
        return " ".join(value.split())
    return value


def display(value: Any, limit: int = 160) -> str:
    if value is MISSING:
        return "<missing>"
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    else:
        text = str(value)
    text = text.replace("\n", "\\n")
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def item_key(item: Any, key: str, index: int) -> str:
    if isinstance(item, dict):
        value = item.get(key)
        if value not in (None, ""):
            return str(value)
    return f"#{index + 1}"


def keyed(items: list[Any], key: str) -> dict[str, list[Any]]:
    result: dict[str, list[Any]] = {}
    for index, item in enumerate(items):
        result.setdefault(item_key(item, key, index), []).append(item)
    return result


def iter_occurrences(
    generated_map: dict[str, list[Any]],
    reference_map: dict[str, list[Any]],
    path_prefix: str,
):
    for key in sorted(set(generated_map) | set(reference_map)):
        generated_items = generated_map.get(key, [])
        reference_items = reference_map.get(key, [])
        total = max(len(generated_items), len(reference_items))
        for index in range(total):
            base_path = f"{path_prefix}[{key}]"
            path = base_path if total == 1 else f"{base_path}#{index + 1}"
            yield (
                path,
                generated_items[index] if index < len(generated_items) else MISSING,
                reference_items[index] if index < len(reference_items) else MISSING,
            )


def is_sensitive(path: str) -> bool:
    lowered = path.casefold()
    return any(part in lowered for part in SENSITIVE_PATH_PARTS)


def sensitive_descendant_paths(value: Any, base_path: str) -> list[str]:
    found: list[str] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                child_path = f"{path}.{key}"
                if not isinstance(child, (dict, list)) and any(
                    part in key.casefold() for part in SENSITIVE_FIELD_NAMES
                ):
                    found.append(child_path)
                else:
                    walk(child, child_path)
        elif isinstance(node, list):
            for index, child in enumerate(node):
                child_path = f"{path}[{index}]"
                if not isinstance(child, (dict, list)) and is_sensitive(child_path):
                    found.append(child_path)
                else:
                    walk(child, child_path)

    walk(value, base_path)
    return found


class Comparison:
    def __init__(self, generated_path: Path, reference_path: Path):
        self.generated_path = generated_path
        self.reference_path = reference_path
        self.results: list[dict[str, Any]] = []

    def add(
        self,
        section: str,
        path: str,
        status: str,
        generated: Any = MISSING,
        reference: Any = MISSING,
        note: str = "",
    ) -> None:
        if status == "EXTRA":
            if is_sensitive(path):
                note = (note + " [INVENTED?]").strip()
            else:
                sensitive_descendants = sensitive_descendant_paths(generated, path)
                if sensitive_descendants:
                    note = (
                        note
                        + " [INVENTED?] sensitive descendants: "
                        + ", ".join(sensitive_descendants)
                    ).strip()
        elif status == "CHANGED" and is_sensitive(path):
            note = (note + " [VERIFY]").strip()

        self.results.append(
            {
                "section": section,
                "path": path,
                "status": status,
                "generated": None if generated is MISSING else generated,
                "reference": None if reference is MISSING else reference,
                "generated_missing": generated is MISSING,
                "reference_missing": reference is MISSING,
                "note": note,
            }
        )

    def compare_scalar(self, section: str, path: str, generated: Any, reference: Any) -> None:
        if generated is MISSING and reference is MISSING:
            return
        if generated is MISSING:
            self.add(section, path, "MISSING", reference=reference)
            return
        if reference is MISSING:
            self.add(section, path, "EXTRA", generated=generated)
            return

        if clean_text(generated) == clean_text(reference):
            self.add(section, path, "MATCH", generated=generated, reference=reference)
        else:
            self.add(section, path, "CHANGED", generated=generated, reference=reference)

    def compare_set(
        self,
        section: str,
        path: str,
        generated: Any,
        reference: Any,
        *,
        casefold: bool = False,
    ) -> None:
        if generated is MISSING and reference is MISSING:
            return
        if generated is MISSING:
            self.add(section, path, "MISSING", reference=reference)
            return
        if reference is MISSING:
            self.add(section, path, "EXTRA", generated=generated)
            return
        if not isinstance(generated, list) or not isinstance(reference, list):
            self.add(
                section,
                path,
                "TYPE",
                generated=generated,
                reference=reference,
                note="expected YAML lists",
            )
            return

        def normalize(value: Any) -> str:
            text = str(value).strip()
            return text.casefold() if casefold else text

        generated_keys = {normalize(item): item for item in generated}
        reference_keys = {normalize(item): item for item in reference}

        missing = [reference_keys[key] for key in reference_keys if key not in generated_keys]
        extra = [generated_keys[key] for key in generated_keys if key not in reference_keys]

        if missing:
            self.add(section, f"{path}[]", "MISSING", reference=missing)
        if extra:
            self.add(section, f"{path}[]", "EXTRA", generated=extra)
        if not missing and not extra:
            self.add(section, path, "MATCH", generated=generated, reference=reference)

    def compare_mapping(
        self,
        section: str,
        path: str,
        generated: Any,
        reference: Any,
        *,
        handled: set[str],
    ) -> None:
        if not isinstance(generated, dict) or not isinstance(reference, dict):
            return

        for key in sorted(set(generated) - set(reference) - handled):
            self.add(section, f"{path}.{key}", "EXTRA", generated=generated[key])
        for key in sorted(set(reference) - set(generated) - handled):
            self.add(section, f"{path}.{key}", "MISSING", reference=reference[key])
        for key in sorted((set(generated) & set(reference)) - handled):
            self.compare_scalar(
                section,
                f"{path}.{key}",
                generated[key],
                reference[key],
            )

    def compare_sparql(self, generated: Any, reference: Any) -> None:
        section = "SPARQL"
        if generated is MISSING and reference is MISSING:
            return
        if generated is MISSING:
            self.add(section, "sparql", "MISSING", reference=reference)
            return
        if reference is MISSING:
            self.add(section, "sparql", "EXTRA", generated=generated)
            return
        if not isinstance(generated, list) or not isinstance(reference, list):
            self.add(
                section,
                "sparql",
                "TYPE",
                generated=generated,
                reference=reference,
                note="expected YAML lists",
            )
            return

        generated_map = keyed(generated, "url")
        reference_map = keyed(reference, "url")
        for path, generated_item, reference_item in iter_occurrences(
            generated_map, reference_map, "sparql"
        ):
            if generated_item is MISSING:
                self.add(section, path, "MISSING", reference=reference_item)
                continue
            if reference_item is MISSING:
                self.add(section, path, "EXTRA", generated=generated_item)
                continue

            if not isinstance(generated_item, dict) or not isinstance(reference_item, dict):
                self.add(section, path, "TYPE", generated=generated_item, reference=reference_item)
                continue

            for field in ("name", "url", "ui"):
                self.compare_scalar(
                    section,
                    f"{path}.{field}",
                    generated_item.get(field, MISSING),
                    reference_item.get(field, MISSING),
                )
            self.compare_mapping(
                section,
                path,
                generated_item,
                reference_item,
                handled={"name", "url", "ui"},
            )

    def compare_artifacts(self, generated: Any, reference: Any) -> None:
        section = "Artifacts"
        if generated is MISSING and reference is MISSING:
            return
        if generated is MISSING:
            self.add(section, "artifacts", "MISSING", reference=reference)
            return
        if reference is MISSING:
            self.add(section, "artifacts", "EXTRA", generated=generated)
            return
        if not isinstance(generated, list) or not isinstance(reference, list):
            self.add(
                section,
                "artifacts",
                "TYPE",
                generated=generated,
                reference=reference,
                note="expected YAML lists",
            )
            return

        generated_map = keyed(generated, "artifact")
        reference_map = keyed(reference, "artifact")
        for path, generated_item, reference_item in iter_occurrences(
            generated_map, reference_map, "artifacts"
        ):
            if generated_item is MISSING:
                self.add(section, path, "MISSING", reference=reference_item)
                continue
            if reference_item is MISSING:
                self.add(section, path, "EXTRA", generated=generated_item)
                continue

            if not isinstance(generated_item, dict) or not isinstance(reference_item, dict):
                self.add(section, path, "TYPE", generated=generated_item, reference=reference_item)
                continue

            for field in ("artifact", "title", "abstract", "description"):
                self.compare_scalar(
                    section,
                    f"{path}.{field}",
                    generated_item.get(field, MISSING),
                    reference_item.get(field, MISSING),
                )

            self.compare_versions(
                section,
                f"{path}.versions",
                generated_item.get("versions", MISSING),
                reference_item.get("versions", MISSING),
            )
            self.compare_mapping(
                section,
                path,
                generated_item,
                reference_item,
                handled={"artifact", "title", "abstract", "description", "versions"},
            )

    def compare_versions(
        self,
        section: str,
        path: str,
        generated: Any,
        reference: Any,
    ) -> None:
        if generated is MISSING and reference is MISSING:
            return
        if generated is MISSING:
            self.add(section, path, "MISSING", reference=reference)
            return
        if reference is MISSING:
            self.add(section, path, "EXTRA", generated=generated)
            return
        if not isinstance(generated, list) or not isinstance(reference, list):
            self.add(section, path, "TYPE", generated=generated, reference=reference)
            return

        generated_map = keyed(generated, "version")
        reference_map = keyed(reference, "version")
        for version_path, generated_item, reference_item in iter_occurrences(
            generated_map, reference_map, path
        ):
            if generated_item is MISSING:
                self.add(section, version_path, "MISSING", reference=reference_item)
                continue
            if reference_item is MISSING:
                self.add(section, version_path, "EXTRA", generated=generated_item)
                continue

            if not isinstance(generated_item, dict) or not isinstance(reference_item, dict):
                self.add(section, version_path, "TYPE", generated=generated_item, reference=reference_item)
                continue

            for field in ("version", "title", "license", "abstract", "description"):
                self.compare_scalar(
                    section,
                    f"{version_path}.{field}",
                    generated_item.get(field, MISSING),
                    reference_item.get(field, MISSING),
                )

            self.compare_distributions(
                section,
                f"{version_path}.distributions",
                generated_item.get("distributions", MISSING),
                reference_item.get("distributions", MISSING),
            )
            self.compare_mapping(
                section,
                version_path,
                generated_item,
                reference_item,
                handled={"version", "title", "license", "abstract", "description", "distributions"},
            )

    def compare_distributions(
        self,
        section: str,
        path: str,
        generated: Any,
        reference: Any,
    ) -> None:
        if generated is MISSING and reference is MISSING:
            return
        if generated is MISSING:
            self.add(section, path, "MISSING", reference=reference)
            return
        if reference is MISSING:
            self.add(section, path, "EXTRA", generated=generated)
            return
        if not isinstance(generated, list) or not isinstance(reference, list):
            self.add(section, path, "TYPE", generated=generated, reference=reference)
            return

        generated_map = keyed(generated, "file")
        reference_map = keyed(reference, "file")
        for distribution_path, generated_item, reference_item in iter_occurrences(
            generated_map, reference_map, path
        ):
            if generated_item is MISSING:
                self.add(section, distribution_path, "MISSING", reference=reference_item)
                continue
            if reference_item is MISSING:
                self.add(section, distribution_path, "EXTRA", generated=generated_item)
                continue

            if not isinstance(generated_item, dict) or not isinstance(reference_item, dict):
                self.add(section, distribution_path, "TYPE", generated=generated_item, reference=reference_item)
                continue

            for field in ("file", "format", "compression", "sha256", "size"):
                self.compare_scalar(
                    section,
                    f"{distribution_path}.{field}",
                    generated_item.get(field, MISSING),
                    reference_item.get(field, MISSING),
                )

            self.compare_mapping(
                section,
                distribution_path,
                generated_item,
                reference_item,
                handled={"file", "format", "compression", "sha256", "size"}
                | IGNORED_DISTRIBUTION_FIELDS,
            )

    def compare(self, generated: dict[str, Any], reference: dict[str, Any]) -> None:
        validate_field_names(generated, "generated")
        validate_field_names(reference, "reference")
        generated_keys = set(generated) - IGNORED_TOP_LEVEL
        reference_keys = set(reference) - IGNORED_TOP_LEVEL

        for key in sorted(generated_keys | reference_keys):
            path = key
            if key == "artifacts":
                self.compare_artifacts(generated.get(key, MISSING), reference.get(key, MISSING))
            elif key == "sparql":
                self.compare_sparql(generated.get(key, MISSING), reference.get(key, MISSING))
            elif key in {"domains", "keywords"}:
                self.compare_set(
                    "Top-level",
                    path,
                    generated.get(key, MISSING),
                    reference.get(key, MISSING),
                    casefold=key == "keywords",
                )
            else:
                self.compare_scalar(
                    "Top-level",
                    path,
                    generated.get(key, MISSING),
                    reference.get(key, MISSING),
                )

            if key == "abstract":
                generated_abstract = generated.get(key, MISSING)
                reference_abstract = reference.get(key, MISSING)
                if isinstance(generated_abstract, str) and isinstance(reference_abstract, str):
                    self.add(
                        "Top-level",
                        "abstract.length",
                        "MATCH" if len(generated_abstract) == len(reference_abstract) else "CHANGED",
                        generated=len(generated_abstract),
                        reference=len(reference_abstract),
                        note=(
                            f"generated {len(generated_abstract)} / "
                            f"reference {len(reference_abstract)} characters"
                            + ("; generated exceeds 300" if len(generated_abstract) > 300 else "")
                        ),
                    )

    def summary(self) -> Counter:
        return Counter(result["status"] for result in self.results)


def print_text(comparison: Comparison) -> None:
    print(f"Generated: {comparison.generated_path}")
    print(f"Reference: {comparison.reference_path}")
    print()

    current_section = None
    for result in comparison.results:
        if result["section"] != current_section:
            current_section = result["section"]
            print(f"== {current_section} ==")

        line = f"{result['status']:<8} {result['path']}"
        if result["note"]:
            line += f"  ({result['note']})"
        print(line)

        if result["status"] != "MATCH":
            if not result["generated_missing"]:
                print(f"         generated: {display(result['generated'])}")
            if not result["reference_missing"]:
                print(f"         reference: {display(result['reference'])}")
    print()

    counts = comparison.summary()
    total = sum(counts.values())
    differences = total - counts.get("MATCH", 0)
    print(
        "Summary: "
        + ", ".join(f"{status}={counts[status]}" for status in sorted(counts))
        + f"; differences={differences}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("generated", type=Path, help="Generated metadata.yaml")
    parser.add_argument("reference", type=Path, help="Hand-written reference metadata.yaml")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    args = parser.parse_args()

    try:
        generated = load_yaml(args.generated)
        reference = load_yaml(args.reference)
        comparison = Comparison(args.generated, args.reference)
        comparison.compare(generated, reference)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(
            json.dumps(
                {
                    "generated": str(args.generated),
                    "reference": str(args.reference),
                    "results": comparison.results,
                    "summary": dict(comparison.summary()),
                },
                indent=2,
                ensure_ascii=False,
                default=str,
            )
        )
    else:
        print_text(comparison)

    return 0 if comparison.summary().get("MATCH", 0) == len(comparison.results) else 1


if __name__ == "__main__":
    sys.exit(main())
