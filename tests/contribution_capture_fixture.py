"""Publish a large synthetic capture using the candidate writer, without GitHub."""

import argparse
import json
from pathlib import Path
import runpy
import tempfile
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slow", action="store_true", help="delay publication by 35 seconds")
    parser.add_argument("--verify", nargs=2, metavar=("FIXTURE_ROOT", "RECEIPT"))
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if args.verify:
        fixture, receipt = args.verify
        directory = Path(fixture)
        if directory.parent != Path("/private/tmp") or not directory.name.startswith("kg-capture-fixture-"):
            parser.error("use the fixture directory printed by this script")
        verifier = runpy.run_path(str(root / ".agents/skills/contribution-manager/scripts/queue_snapshot.py"))
        read_result = verifier["read_result"]
        read_result.__globals__["CAPTURE_DIRECTORY"] = directory / "dbpedia-catalog-captures"
        result = read_result(None, "dbpedia/kg-catalog", "pr-review", 16, receipt, wait=True)
        if result["gaps"] or result["data"]["fixture"] != "x" * (208 * 1024):
            parser.error("fixture evidence did not match")
        print("Verified 208 KiB of fixture evidence, including receipt, age, frame length and SHA-256.")
        return
    reader = runpy.run_path(str(root / "scripts/dbpedia_catalog_read.py"))
    capture_read = reader["capture_read"]
    directory = Path(tempfile.mkdtemp(prefix="kg-capture-fixture-", dir="/private/tmp"))

    def collect(api, action, number, capture_id):
        started = time.time_ns()
        if args.slow:
            time.sleep(35)
        return {
            "capture_id": capture_id, "acquired_start": started, "acquired_end": time.time_ns(),
            "data": {"fixture": "x" * (208 * 1024)}, "gaps": [],
        }

    capture_read.__globals__.update(CODEX=directory, collect=collect)
    print(json.dumps({"fixture_root": str(directory)}), flush=True)
    capture_read("pr-review", 16)


if __name__ == "__main__":
    main()
