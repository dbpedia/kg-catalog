"""Track changes to open pull requests without storing their titles or bodies."""

import argparse
import fcntl
import hashlib
import json
import re
from pathlib import Path
import tempfile
import time


CHECKPOINT = Path(".contribution-manager/triage.json")
FIELDS = ("head", "base", "draft", "description_digest")
FRAME = re.compile(rb"dbpedia-catalog-read-v1 ([1-9][0-9]{0,6}) ([a-f0-9]{64})")
MAX_FRAME_BYTES = 2 * 1024 * 1024 + 128
OPERATIONS = ("scan", "open-prs", "labels", "closed-prs", "pr-evidence", "pr-changes", "pr-review", "issue-context",
              "catalog-context", "path-history")


def read_result(path, repository, operation, number=None, expected_capture=None):
    with path.open("rb") as source:
        raw = source.read(MAX_FRAME_BYTES + 1)
    if len(raw) > MAX_FRAME_BYTES:
        raise ValueError("read result exceeds the size limit")
    header, separator, body = raw.partition(b"\n")
    match = FRAME.fullmatch(header)
    # Some tool transports strip the final newline from stdout.
    if body.endswith(b"\n"):
        body = body[:-1]
    if (not separator or not match or len(body) != int(match[1])
            or hashlib.sha256(body).hexdigest().encode("ascii") != match[2]):
        raise ValueError("read result is incomplete or failed integrity verification")
    record = json.loads(body)
    if (record["schema"] != 1 or record["repository"] != repository
            or record["operation"] != operation or record["number"] != number
            or "data" not in record or not isinstance(record["gaps"], list)):
        raise ValueError("read result does not match the requested repository or operation")
    if operation in ("pr-evidence", "pr-changes", "pr-review", "issue-context", "catalog-context", "path-history"):
        if (not re.fullmatch(r"[a-f0-9]{32}", record.get("capture_id", ""))
                or type(record.get("acquired_start")) is not int or type(record.get("acquired_end")) is not int
                or not 0 < record["acquired_start"] <= record["acquired_end"]):
            raise ValueError("missing acquisition evidence")
        fresh_scan(record)
        if expected_capture is None or expected_capture != record["capture_id"]:
            raise ValueError("numbered evidence requires the expected capture identity")
    return record


def inventories(scan_path, repository):
    scan = read_result(scan_path, repository, "scan")
    if scan["gaps"]:
        raise ValueError("required inventories are incomplete")
    if (not re.fullmatch(r"[a-f0-9]{32}", scan["scan_id"])
            or type(scan["acquired_start"]) is not int or type(scan["acquired_end"]) is not int
            or not 0 < scan["acquired_start"] <= scan["acquired_end"]):
        raise ValueError("invalid scan identity or time")
    labels = scan["data"]["labels"]
    names = [entry["name"] for entry in labels]
    identities = [entry["node_id"] for entry in labels]
    if (any(not isinstance(value, str) or not value for value in names + identities)
            or len(set(names)) != len(names) or len(set(identities)) != len(identities)):
        raise ValueError("label inventory contains invalid or repeated identities")
    current = snapshot(scan["data"]["prs"], repository, require_digest=True)
    return current, scan


def fresh_scan(scan, previous=None):
    now = time.time_ns()
    if scan["acquired_end"] > now + 5_000_000_000 or now - scan["acquired_start"] > 900_000_000_000:
        raise ValueError("stale scan")
    if previous is not None and (scan["acquired_start"] <= previous.get("scan_started", 0)
                                 or scan["scan_id"] == previous.get("scan_id")):
        raise ValueError("scan was already recorded or predates the checkpoint")


def record_scan(scan_path, repository, record=False):
    # Re-open and verify inside the lock. A failure leaves the checkpoint intact.
    if not record:
        current, scan = inventories(scan_path, repository)
        previous, invalid = load(CHECKPOINT, repository)
        fresh_scan(scan, previous)
        return {**activity(current, previous), "invalid_checkpoint": invalid}
    CHECKPOINT.parent.mkdir(exist_ok=True)
    with CHECKPOINT.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current, scan = inventories(scan_path, repository)
        previous, invalid = load(CHECKPOINT, repository)
        fresh_scan(scan, previous)
        changes = {**activity(current, previous), "invalid_checkpoint": invalid}
        save(CHECKPOINT, {**current, "scan_started": scan["acquired_start"], "scan_id": scan["scan_id"]})
        return {**changes, "recorded": True}


def snapshot(pages, repository, *, require_digest=False):
    if not isinstance(pages, list) or not pages or not all(isinstance(page, list) for page in pages):
        raise ValueError("expected paginated GitHub PR results (gh api --paginate --slurp)")

    records = {}
    for page in pages:
        for pr in page:
            if pr["state"] != "open" or pr["base"]["repo"]["full_name"].lower() != repository:
                raise ValueError("snapshot includes a closed PR or the wrong repository")
            number = pr["number"]
            if type(number) is not int or number < 1 or str(number) in records:
                raise ValueError("snapshot contains an invalid or repeated PR number")
            digest = pr.get("description_digest")
            if digest is None and not require_digest:
                description = json.dumps([pr["title"], pr["body"] or ""], ensure_ascii=False)
                digest = hashlib.sha256(description.encode("utf-8")).hexdigest()
            if (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
                    or type(pr["draft"]) is not bool or not isinstance(pr["base"]["ref"], str)
                    or not isinstance(pr["head"]["sha"], str)):
                raise ValueError("snapshot contains invalid pull request evidence")
            records[str(number)] = {
                "head": pr["head"]["sha"],
                "base": pr["base"]["ref"],
                "draft": pr["draft"],
                "description_digest": digest,
            }
    return {"repository": repository, "pull_requests": records}


def activity(current, previous):
    if previous is None:
        return {"baseline_available": False, "first_seen": [], "changed": {}}
    if current["repository"] != previous["repository"]:
        raise ValueError("checkpoint belongs to a different repository")

    before = previous["pull_requests"]
    first_seen = []
    changed = {}
    for number, record in current["pull_requests"].items():
        if number not in before:
            first_seen.append(number)
            continue
        fields = [field for field in FIELDS if before[number][field] != record[field]]
        if fields:
            changed[number] = fields
    return {"baseline_available": True, "first_seen": first_seen, "changed": changed}


def load(checkpoint, repository):
    try:
        previous = json.loads(checkpoint.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, False
    except ValueError:
        return None, True
    if not isinstance(previous, dict) or previous.get("repository") != repository:
        return None, True
    started = previous.get("scan_started", 0)  # Existing checkpoints predate the scan timestamp.
    records = previous.get("pull_requests")
    if type(started) is not int or started < 0 or not isinstance(records, dict):
        return None, True
    for record in records.values():
        if (not isinstance(record, dict) or set(record) != set(FIELDS)
                or type(record["draft"]) is not bool
                or any(not isinstance(record[key], str) for key in ("head", "base", "description_digest"))):
            return None, True
    return previous, False


def save(checkpoint, current):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=checkpoint.parent, delete=False) as pending:
        path = Path(pending.name)
        try:
            json.dump(current, pending, indent=2)
            pending.write("\n")
            pending.close()
            path.replace(checkpoint)
        finally:
            path.unlink(missing_ok=True)


def compare(checkpoint, current, started, record=False):
    if started <= 0:
        raise ValueError("scan start must be a positive Unix timestamp in nanoseconds")
    if not record:
        previous, invalid = load(checkpoint, current["repository"])
        return {**activity(current, previous), "invalid_checkpoint": invalid}

    checkpoint.parent.mkdir(exist_ok=True)
    # Lock a separate, stable file so the lock survives replacement of the checkpoint.
    with checkpoint.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous, invalid = load(checkpoint, current["repository"])
        changes = {**activity(current, previous), "invalid_checkpoint": invalid}
        recorded = previous is None or started > previous.get("scan_started", 0)
        if recorded:
            save(checkpoint, {**current, "scan_started": started})
        return {**changes, "recorded": recorded}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="captured helper stdout")
    parser.add_argument("--repo", required=True, help="expected OWNER/REPO")


    parser.add_argument("--record", action="store_true", help="save a completed scan in the checkout")
    parser.add_argument("--verify-read", choices=OPERATIONS, help="verify one capture without updating the checkpoint")
    parser.add_argument("--capture-id", help="expected fresh numbered capture identity")
    parser.add_argument("--number", type=int, help="expected PR or issue number in a numbered capture")
    args = parser.parse_args()
    repository = args.repo.lower()
    try:
        if args.verify_read:
            if args.record:
                parser.error("--verify-read takes only a capture and its expected identity")
            record = read_result(args.snapshot, repository, args.verify_read, args.number, args.capture_id)
            result = {"verified_transport": True, "gap_count": len(record["gaps"]), "gaps": record["gaps"][:10]}
        else:
            if args.number is not None:
                parser.error("scan capture takes no number")
            result = record_scan(args.snapshot, repository, args.record)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        parser.exit(1, "Could not verify the trusted read or compare the triage checkpoint.\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
