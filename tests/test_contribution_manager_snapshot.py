import copy
import importlib.util
import json
from pathlib import Path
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
            queue_snapshot.save(checkpoint, current)
            self.assertNotIn(pr["body"], checkpoint.read_text())
            self.assertNotIn(pr["title"], checkpoint.read_text())
            self.assertEqual(json.loads(checkpoint.read_text()), current)
            empty = queue_snapshot.snapshot([[]], REPOSITORY)
            queue_snapshot.save(checkpoint, empty)
            self.assertEqual(json.loads(checkpoint.read_text()), empty)
            self.assertEqual(list(checkpoint.parent.iterdir()), [checkpoint])
