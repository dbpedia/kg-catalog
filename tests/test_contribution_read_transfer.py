from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
import stat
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
queue = module("queue", ".agents/skills/contribution-manager/scripts/queue_snapshot.py")


class TransferTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / reader.CAPTURE_DIRECTORY
        for target, name, value in ((reader, "CODEX", self.root),
                                    (queue, "CAPTURE_DIRECTORY", self.directory)):
            override = patch.object(target, name, value)
            override.start()
            self.addCleanup(override.stop)

    def publish(self, payload=None):
        output = io.StringIO()
        with patch.object(reader, "collect", side_effect=payload or self.evidence), redirect_stdout(output):
            reader.capture_read("pr-review", 16)
        receipt = json.loads(output.getvalue())
        self.assertEqual(set(receipt), {"capture_id"})
        return receipt["capture_id"]

    def evidence(self, api, operation, number, capture_id):
        self.assertFalse((self.directory / (capture_id + ".frame")).exists())
        now = time.time_ns()
        return {"capture_id": capture_id, "acquired_start": now, "acquired_end": now,
                "data": {"fixture": "x" * (208 * 1024)}, "gaps": []}

    def test_large_capture_verified_without_acknowledgements(self):
        receipt = self.publish()
        frame = self.directory / (receipt + ".frame")
        self.assertGreaterEqual(frame.stat().st_size, 208 * 1024)
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(frame.stat().st_mode), 0o600)
        self.assertEqual(list(self.directory.iterdir()), [frame])
        result = queue.read_result(None, reader.BACKEND, "pr-review", 16, receipt)
        self.assertEqual(result["data"]["fixture"], "x" * (208 * 1024))
        for bad in (frame.read_bytes()[:-10], frame.read_bytes().replace(b"xxx", b"yxx", 1)):
            frame.write_bytes(bad)
            with self.assertRaises(ValueError):
                queue.read_result(None, reader.BACKEND, "pr-review", 16, receipt)

    def test_pending_or_failed_capture_is_never_readable_as_complete(self):
        def fail(api, operation, number, capture_id):
            self.assertTrue((self.directory / (capture_id + ".pending")).is_file())
            with self.assertRaises(FileNotFoundError):
                queue.read_result(None, reader.BACKEND, operation, number, capture_id)
            raise reader.ReadError("collection interrupted")
        with self.assertRaises(reader.ReadError):
            self.publish(fail)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_rejects_directory_symlink_and_insecure_mode_before_collection(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.directory.symlink_to(elsewhere)
        with patch.object(reader, "collect") as collect, self.assertRaises(OSError):
            reader.capture_read("scan", None)
        collect.assert_not_called()
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.directory.unlink()
        self.directory.mkdir(mode=0o755)
        with self.assertRaises(reader.ReadError):
            reader.capture_read("scan", None)

    def test_exclusive_publication_rejects_existing_file_and_symlinks(self):
        self.directory.mkdir(mode=0o700)
        victim = self.root / "victim"
        victim.write_bytes(b"untouched")
        receipt = "a" * 32
        frame = self.directory / (receipt + ".frame")
        pending = self.directory / (receipt + ".pending")
        pending.symlink_to(victim)
        with patch.object(reader.os, "urandom", return_value=bytes.fromhex(receipt)):
            with self.assertRaises(FileExistsError):
                self.publish()
            pending.unlink()
            frame.symlink_to(victim)
            with self.assertRaises(reader.ReadError):
                self.publish()
            frame.unlink()

            def race(*args):
                result = self.evidence(*args)
                frame.symlink_to(victim)
                return result

            with self.assertRaises(FileExistsError):
                self.publish(race)
        with self.assertRaises(OSError):
            queue.read_result(None, reader.BACKEND, "pr-review", 16, receipt)
        with self.assertRaises(ValueError):
            queue.read_capture("../victim")
        self.assertTrue(frame.is_symlink())
        self.assertFalse(pending.exists())
        self.assertEqual(victim.read_bytes(), b"untouched")

    def test_retention_reclaims_only_expired_managed_files_and_caps_reservations(self):
        self.directory.mkdir(mode=0o700)
        expired = self.directory / ("a" * 32 + ".pending")
        expired.write_text("partial")
        unrelated = self.directory / "unrelated"
        unrelated.write_text("keep")
        past = time.time() - reader.CAPTURE_TTL - 10
        os.utime(expired, (past, past))
        os.utime(unrelated, (past, past))
        with patch.object(reader, "CAPTURE_LIMIT", 1):
            self.publish()
            with self.assertRaises(reader.ReadError):
                self.publish()
        self.assertFalse(expired.exists())
        self.assertEqual(unrelated.read_text(), "keep")

    def test_stale_evidence_and_incomplete_scan_preserve_checkpoint(self):
        def capture_scan(api, operation, number, capture_id):
            now = time.time_ns()
            return {"capture_id": capture_id, "scan_id": capture_id,
                    "acquired_start": now, "acquired_end": now,
                    "data": {"prs": [[]], "labels": []}, "gaps": []}
        checkpoint = self.root / "checkpoint"
        with patch.object(queue, "CHECKPOINT", checkpoint), patch.object(reader, "collect", side_effect=capture_scan), redirect_stdout(io.StringIO()) as output:
            reader.capture_read("scan", None)
            receipt = json.loads(output.getvalue())["capture_id"]
            queue.record_scan(None, reader.BACKEND, record=True, capture_id=receipt)
            before = checkpoint.read_bytes()
            output.seek(0)
            output.truncate()
            with patch.object(reader, "collect", side_effect=lambda *args: {
                    **capture_scan(*args), "data": None, "gaps": [{"area": "scan"}]}):
                reader.capture_read("scan", None)
            incomplete = json.loads(output.getvalue())["capture_id"]
            with self.assertRaises(ValueError):
                queue.record_scan(None, reader.BACKEND, record=True, capture_id=incomplete)
            self.assertEqual(checkpoint.read_bytes(), before)
            future = time.time_ns() + 901 * 10**9
            with patch.object(queue.time, "time_ns", return_value=future), self.assertRaises(ValueError):
                queue.read_result(None, reader.BACKEND, "scan", expected_capture=receipt)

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
