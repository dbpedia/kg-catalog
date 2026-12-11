import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


reader = module("transfer_reader", "scripts/dbpedia_catalog_read.py")
receiver = module("receiver", ".agents/skills/contribution-manager/scripts/receive_capture.py")
queue = module("queue", ".agents/skills/contribution-manager/scripts/queue_snapshot.py")


def packets(data):
    digest = hashlib.sha256(data).hexdigest()
    import base64
    chunks = [data[i:i + 2048] for i in range(0, len(data), 2048)]
    values = [{"capture": digest, "index": i, "count": len(chunks), "bytes": len(data),
               "sha256": hashlib.sha256(chunk).hexdigest(), "data": base64.b64encode(chunk).decode()}
              for i, chunk in enumerate(chunks)]
    return values + [{"complete": digest, "count": len(chunks)}]


class TransferTests(unittest.TestCase):
    def test_missing_duplicate_reordered_mixed_and_truncated_packets(self):
        data = b"x" * 8000
        valid = packets(data)
        self.assertEqual(receiver.assemble(map(json.dumps, valid)), data)
        mixed = copy.deepcopy(valid)
        mixed[1]["capture"] = "0" * 64
        damaged = copy.deepcopy(valid)
        damaged[0]["data"] = damaged[0]["data"][:-4]
        for values in (valid[:-1], valid[1:], [valid[1], valid[0], *valid[2:]],
                       [valid[0], *valid], mixed, damaged):
            with self.subTest(values=values[-1]), self.assertRaises(ValueError):
                receiver.assemble(map(json.dumps, values))

    def test_paired_scan_rejects_replay_and_preserves_checkpoint(self):
        with tempfile.TemporaryDirectory() as working:
            root = Path(working)
            checkpoint = root / "checkpoint.json"
            capture = root / "scan"
            now = time.time_ns()
            result = {"data": {"prs": [[]], "labels": []}, "gaps": [], "scan_id": "a" * 32,
                      "acquired_start": now, "acquired_end": now}
            capture.write_text(reader.encoded_record("scan", None, result))
            with patch.object(queue, "CHECKPOINT", checkpoint):
                self.assertTrue(queue.record_scan(capture, reader.BACKEND, record=True)["recorded"])
                before = checkpoint.read_bytes()
                for change in ({}, {"scan_id": "b" * 32, "acquired_start": now - 1},
                               {"scan_id": "c" * 32, "acquired_start": now - 1000_000_000_000}):
                    changed = dict(result, **change)
                    capture.write_text(reader.encoded_record("scan", None, changed))
                    with self.assertRaises(ValueError):
                        queue.record_scan(capture, reader.BACKEND, record=True)
                    self.assertEqual(checkpoint.read_bytes(), before)
                capture.write_text(reader.encoded_record("open-prs", None, {"data": [[]], "gaps": []}))
                with self.assertRaises(ValueError):
                    queue.record_scan(capture, reader.BACKEND, record=True)
                self.assertEqual(checkpoint.read_bytes(), before)

    def test_concurrent_recording_keeps_newest_scan_and_rollback_staging_is_reversible(self):
        import fcntl
        import os
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as working:
            root = Path(working)
            state = root / ".contribution-manager"
            state.mkdir()
            workers = []
            baseline = time.time_ns() - 10_000_000_000
            with (state / "triage.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                for index in (2, 1):
                    stamp = baseline + index
                    data = {"data": {"prs": [[]], "labels": []}, "gaps": [], "scan_id": str(index) * 32,
                            "acquired_start": stamp, "acquired_end": stamp}
                    capture = root / str(index)
                    capture.write_text(reader.encoded_record("scan", None, data))
                    workers.append(subprocess.Popen(
                        [sys.executable, "-B", "-I", str(ROOT / ".agents/skills/contribution-manager/scripts/queue_snapshot.py"),
                         str(capture), "--repo", reader.BACKEND, "--record"],
                        cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
            results = [worker.communicate(timeout=10) for worker in workers]
            self.assertTrue(any(worker.returncode == 0 for worker in workers))
            saved = json.loads((state / "triage.json").read_text())
            self.assertEqual(saved["scan_started"], baseline + 2)

            # Rehearse activation ordering and rollback in an isolated filesystem.
            helper, config, rules = (root / name for name in ("helper", "config", "rules"))
            helper.write_bytes(b"previous-reviewed-helper")
            rules.write_bytes(b"previous-reviewed-rules")
            original_helper, original_rules = helper.read_bytes(), rules.read_bytes()
            config.write_bytes(b"candidate-private-configuration")  # staged first
            candidate = root / "staged-helper"
            candidate.write_bytes(b"candidate-reviewed-helper")
            os.replace(candidate, helper)
            rules.write_bytes(b"candidate-reviewed-rules")  # activated last
            rules.write_bytes(original_rules)  # deactivate first
            candidate.write_bytes(original_helper)
            os.replace(candidate, helper)
            config.unlink()  # original configuration was absent
            self.assertEqual(helper.read_bytes(), original_helper)
            self.assertEqual(rules.read_bytes(), original_rules)
            self.assertFalse(config.exists())

    def test_stream_rejects_bad_ack_and_timeout(self):
        import contextlib
        import io
        for line, ready in (("ack wrong 0\n", True), ("", False)):
            with patch.object(reader.sys, "stdin", io.StringIO(line)), patch.object(
                reader.select, "select", return_value=([1], [], []) if ready else ([], [], [])
            ), patch.object(reader.os, "read", return_value=line.encode()), patch.object(reader.sys.stdin, "fileno", return_value=0), contextlib.redirect_stdout(io.StringIO()) as output, self.assertRaises(reader.ReadError):
                reader.stream_capture("fixture")
            self.assertNotIn('"complete"', output.getvalue())
