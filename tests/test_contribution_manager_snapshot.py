import copy
import fcntl
import hashlib
import time
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / ".agents/skills/contribution-manager/scripts/queue_snapshot.py"
)
SPEC = importlib.util.spec_from_file_location("queue_snapshot", SCRIPT)
queue_snapshot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(queue_snapshot)

REPOSITORY = "dbpedia/kg-catalog"


def frame(operation, data, *, number=None, gaps=()):
    record = {"schema": 1, "repository": REPOSITORY, "operation": operation,
              "number": number, "data": data, "gaps": list(gaps)}
    if number is not None:
        record.update(capture_id="a" * 32, acquired_start=time.time_ns(), acquired_end=time.time_ns())
    body = json.dumps(record, ensure_ascii=True).encode("ascii")
    return f"dbpedia-catalog-read-v1 {len(body)} {hashlib.sha256(body).hexdigest()}\n".encode() + body + b"\n"


def open_inventory(number):
    pr = pull_request(number)
    digest = queue_snapshot.snapshot([[pr]], REPOSITORY)["pull_requests"][str(number)]["description_digest"]
    return frame("open-prs", [[{**pr, "description_digest": digest}]])


def pull_request(number):
    return {
        "number": number,
        "state": "open",
        "title": "Extend a KG",
        "body": "Adds a release.",
        "head": {"sha": "first-head"},
        "base": {"ref": "main", "repo": {"full_name": REPOSITORY}},
        "draft": False,
        "labels": [],
        "updated_at": "2026-12-10T12:00:00Z",
    }


class QueueSnapshotTest(unittest.TestCase):
    def test_first_scan_and_empty_queue(self):
        first = queue_snapshot.snapshot([[pull_request(1)]], REPOSITORY)
        self.assertFalse(queue_snapshot.activity(first, None)["baseline_available"])
        self.assertEqual(queue_snapshot.snapshot([[]], REPOSITORY)["pull_requests"], {})

    def test_compares_all_pages_and_material_fields(self):
        original = pull_request(1)
        previous = queue_snapshot.snapshot([[original, pull_request(2)]], REPOSITORY)
        revised = copy.deepcopy(original)
        revised["head"]["sha"] = "new-head"
        revised["base"]["ref"] = "release"
        revised["draft"] = True
        revised["body"] = "Extended scope."
        current = queue_snapshot.snapshot([[revised], [pull_request(3)]], REPOSITORY)
        changes = queue_snapshot.activity(current, previous)
        self.assertEqual(changes["first_seen"], ["3"])
        self.assertEqual(changes["changed"], {"1": ["head", "base", "draft", "description_digest"]})

    def test_label_and_timestamp_changes_do_not_requeue(self):
        pr = pull_request(1)
        previous = queue_snapshot.snapshot([[pr]], REPOSITORY)
        pr["labels"] = [{"name": "kg-metadata-update"}]
        pr["updated_at"] = "2026-12-11T12:00:00Z"
        current = queue_snapshot.snapshot([[pr]], REPOSITORY)
        self.assertEqual(queue_snapshot.activity(current, previous)["changed"], {})

    def test_rejects_mismatched_closed_and_repeated_pull_requests(self):
        pr = pull_request(1)
        with self.assertRaises(ValueError):
            queue_snapshot.snapshot([[pr]], "dbpedia/kg-catalog-web")
        with self.assertRaises(ValueError):
            queue_snapshot.snapshot([[pr], [pr]], REPOSITORY)
        pr["state"] = "closed"
        with self.assertRaises(ValueError):
            queue_snapshot.snapshot([[pr]], REPOSITORY)

    def test_record_omits_raw_text_and_replaces_old_state(self):
        pr = pull_request(1)
        current = queue_snapshot.snapshot([[pr]], REPOSITORY)
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "state" / "triage.json"
            self.assertTrue(queue_snapshot.compare(checkpoint, current, 1, record=True)["recorded"])
            text = checkpoint.read_text()
            self.assertNotIn(pr["body"], text)
            self.assertNotIn(pr["title"], text)
            self.assertEqual(json.loads(text), {**current, "scan_started": 1})
            empty = queue_snapshot.snapshot([[]], REPOSITORY)
            self.assertTrue(queue_snapshot.compare(checkpoint, empty, 2, record=True)["recorded"])
            self.assertEqual(json.loads(checkpoint.read_text()), {**empty, "scan_started": 2})
            self.assertEqual(sorted(path.name for path in checkpoint.parent.iterdir()),
                             ["triage.json", "triage.lock"])

    def test_invalid_checkpoint_is_recoverable_only_when_recording(self):
        current = queue_snapshot.snapshot([[pull_request(1)]], REPOSITORY)
        invalid_examples = (
            "{",
            json.dumps({"repository": REPOSITORY, "pull_requests": {"1": {}}}),
            json.dumps({"repository": REPOSITORY, "pull_requests": {}, "scan_started": "tomorrow"}),
        )
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "triage.json"
            for invalid in invalid_examples:
                with self.subTest(invalid=invalid):
                    checkpoint.write_text(invalid)
                    result = queue_snapshot.compare(checkpoint, current, 1)
                    self.assertTrue(result["invalid_checkpoint"])
                    self.assertFalse(result["baseline_available"])
                    self.assertEqual(checkpoint.read_text(), invalid)
                    result = queue_snapshot.compare(checkpoint, current, 1, record=True)
                    self.assertTrue(result["invalid_checkpoint"])
                    self.assertTrue(result["recorded"])
                    result = queue_snapshot.compare(checkpoint, current, 2)
                    self.assertFalse(result["invalid_checkpoint"])
                    self.assertTrue(result["baseline_available"])

    def test_prior_format_is_read_and_upgraded(self):
        current = queue_snapshot.snapshot([[pull_request(1)]], REPOSITORY)
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "triage.json"
            checkpoint.write_text(json.dumps(current))
            result = queue_snapshot.compare(checkpoint, current, 10, record=True)
            self.assertTrue(result["baseline_available"])
            self.assertTrue(result["recorded"])
            self.assertEqual(json.loads(checkpoint.read_text()), {**current, "scan_started": 10})

    def test_numbered_capture_proves_transport_not_evidence_completeness(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "evidence"
            gap = {"area": "patch", "index": 0}
            path.write_bytes(frame("pr-evidence", {"pr": 2}, number=2, gaps=[gap]).rstrip(b"\n"))
            self.assertEqual(queue_snapshot.read_result(path, REPOSITORY, "pr-evidence", 2, "a" * 32)["gaps"], [gap])
            with self.assertRaises(ValueError):
                queue_snapshot.read_result(path, REPOSITORY, "pr-evidence", 3)
            with self.assertRaises(ValueError):
                queue_snapshot.read_result(path, "other/project", "pr-evidence", 2)
            altered = path.read_bytes().replace(b'"pr": 2', b'"pr": 3')
            path.write_bytes(altered)
            with self.assertRaises(ValueError):
                queue_snapshot.read_result(path, REPOSITORY, "pr-evidence", 2)
