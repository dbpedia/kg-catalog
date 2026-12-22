"""Resolve a catalog MOSS target, without accessing credentials or the network."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

DEVELOPMENT_ORIGIN = "https://moss.dev.dbpedia.link"
PRODUCTION_ORIGIN = "https://moss.mods.dbpedia.org"
ORIGINS = {"development": DEVELOPMENT_ORIGIN, "production": PRODUCTION_ORIGIN}


def moss_target():
    target = os.environ.get("KG_CATALOG_MOSS_TARGET") or "development"
    if target not in ORIGINS:
        raise ValueError("KG_CATALOG_MOSS_TARGET must be development or production")
    return target


def moss_origin():
    return ORIGINS[moss_target()]


def report_origin_file(report):
    return report.with_suffix(".moss-origin.json")


def bind_report_origin(report, origin):
    record = {"origin": origin, "sha256": sha256(report.read_bytes()).hexdigest()}
    report_origin_file(report).write_text(json.dumps(record) + "\n", encoding="utf-8")


def read_moss_report(report, origin, *, required=False):
    """Return the exact report bytes validated against the saved origin record."""
    try:
        recorded = json.loads(report_origin_file(report).read_text(encoding="utf-8"))
    except FileNotFoundError:
        if required or origin == PRODUCTION_ORIGIN:
            raise ValueError("Monitoring report has no recorded MOSS origin") from None
        return report.read_bytes()
    if not isinstance(recorded, dict) or recorded.get("origin") != origin:
        raise ValueError("Monitoring report was collected for a different MOSS origin")
    payload = report.read_bytes()
    if recorded.get("sha256") != sha256(payload).hexdigest():
        raise ValueError("Monitoring report does not match its saved MOSS origin record")
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Require a matching origin for this report")
    args = parser.parse_args()
    target = moss_target()
    if args.report is not None:
        read_moss_report(args.report, ORIGINS[target], required=True)
    print(f"target={target}")


if __name__ == "__main__":
    main()
