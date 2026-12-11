"""Track changes to open pull requests without storing their titles or bodies."""

import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import tempfile


CHECKPOINT = Path(".contribution-manager/triage.json")
FIELDS = ("head", "base", "draft", "description_digest")


def snapshot(pages, repository):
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
            description = json.dumps([pr["title"], pr["body"] or ""], ensure_ascii=False)
            records[str(number)] = {
                "head": pr["head"]["sha"],
                "base": pr["base"]["ref"],
                "draft": pr["draft"],
                "description_digest": hashlib.sha256(description.encode("utf-8")).hexdigest(),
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
    parser.add_argument("snapshot", type=Path, help="complete JSON file from GitHub PR pagination")
    parser.add_argument("--repo", required=True, help="expected OWNER/REPO")
    parser.add_argument("--scan-started", required=True, type=int, help="Unix nanoseconds before fetching PRs")
    parser.add_argument("--record", action="store_true", help="save a completed scan in the checkout")
    args = parser.parse_args()
    try:
        current = snapshot(json.loads(args.snapshot.read_text(encoding="utf-8")), args.repo.lower())
        changes = compare(CHECKPOINT, current, args.scan_started, args.record)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.exit(1, f"Could not compare or record the triage checkpoint: {error}\n")
    print(json.dumps(changes, indent=2))


if __name__ == "__main__":
    main()
