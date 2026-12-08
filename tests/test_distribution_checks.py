from dataclasses import replace
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
import sys
from threading import Thread
import time
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import distribution_checks as checks
from distribution_inventory import Registration

DATA = b"example registered file\x00"
DIGEST = hashlib.sha256(DATA).hexdigest()


class FixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.requests.append((self.path, dict(self.headers)))
        try:
            self.server.routes[self.path](self)
        except (BrokenPipeError, ConnectionResetError):
            # The monitor closes early at a byte or time limit.
            pass


def reply(handler, code=200, data=DATA, **headers):
    headers.setdefault("Content-Length", str(len(data)))
    handler.send_response(code)
    for key, value in headers.items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(data)


def chunked(handler, chunks, *, complete=True, delay=0, trailers=b"\r\n"):
    handler.send_response(200)
    handler.send_header("Transfer-Encoding", "chunked")
    handler.end_headers()
    for chunk in chunks:
        handler.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
        handler.wfile.flush()
        if delay:
            time.sleep(delay)
    if complete:
        handler.wfile.write(b"0\r\n" + trailers)


class DownloadChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        cls.thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.server.routes = {}
        self.server.requests = []
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.limits = checks.CheckLimits(file_bytes=256, batch_bytes=1024, probe_bytes=8,
                                       socket_seconds=0.5, check_seconds=2,
                                       batch_seconds=10, publish_reserve_seconds=1)

    def file(self, path, **changes):
        return replace(Registration("urn:group", "urn:version", "urn:part", "urn:file",
                                    self.base + path, DIGEST, DIGEST, None, len(DATA)), **changes)

    def test_access_follows_redirects_and_bounds_ignored_range(self):
        self.server.routes = {
            "/start": lambda handler: reply(handler, 302, b"", Location="/download?format=rdf"),
            "/download?format=rdf": lambda handler: reply(handler, data=DATA * 100),
        }
        monitor = checks.DownloadChecks(self.limits)
        result = monitor.check_access(self.file("/start"))
        self.assertEqual((result.outcome, result.http_status, result.bytes_received), ("readable", 200, 8))
        self.assertEqual(monitor.bytes_received, 8)
        self.assertEqual([path for path, _ in self.server.requests], ["/start", "/download?format=rdf"])
        for _, headers in self.server.requests:
            self.assertEqual(headers["Range"], "bytes=0-7")
            self.assertEqual(headers["Accept-Encoding"], "identity")
            self.assertNotIn("Authorization", headers)

    def test_non_ascii_redirect_is_encoded_without_changing_the_registration(self):
        destination = "/caf%C3%A9.ttl?name=cr%C3%A8me&format=%2Frdf"
        self.server.routes = {
            "/start": lambda handler: reply(handler, 302, b"", Location="/café.ttl?name=crème&format=%2Frdf"),
            destination: reply,
        }
        file = self.file("/start")
        result = checks.DownloadChecks(self.limits).check_access(file)
        self.assertEqual((result.outcome, result.bytes_received), ("readable", self.limits.probe_bytes))
        self.assertEqual(result.registration, file)
        self.assertEqual([path for path, _ in self.server.requests], ["/start", destination])

    def test_range_response_validation_and_status_classification(self):
        self.server.routes = {
            "/ok": lambda handler: reply(handler, 206, DATA[:8], **{"Content-Range": "bytes 0-7/24"}),
            "/bad": lambda handler: reply(handler, 206, DATA[:8], **{"Content-Range": "bytes 3-10/24"}),
            "/html": lambda handler: reply(handler, 200, b"login", **{"Content-Type": "text/html"}),
            "/empty-file": lambda handler: reply(handler, 416, b"", **{"Content-Range": "bytes */0"}),
        }
        monitor = checks.DownloadChecks(self.limits)
        result = monitor.check_access(self.file("/ok"))
        self.assertEqual((result.outcome, result.bytes_received), ("readable", 8))
        self.assertEqual(monitor.check_access(self.file("/bad")).outcome, "unexpectedContent")
        self.assertEqual(monitor.check_access(self.file("/html")).outcome, "unexpectedContent")
        self.assertEqual(monitor.check_access(self.file("/empty-file", registered_bytes=0)).outcome, "readable")
        for code, expected in [(401, "restricted"), (403, "restricted"), (404, "notFound"),
                               (410, "notFound"), (429, "throttled"), (503, "httpError")]:
            with self.subTest(code=code):
                self.server.routes["/status"] = lambda handler: reply(handler, code)
                result = monitor.check_access(self.file("/status"))
                self.assertEqual((result.outcome, result.http_status, result.bytes_received), (expected, code, 0))

    def test_access_accepts_only_confirmed_empty_responses_for_zero_byte_files(self):
        def close_delimited(handler):
            handler.send_response(200)
            handler.end_headers()

        self.server.routes = {
            "/length": lambda handler: reply(handler, data=b""),
            "/chunked": lambda handler: chunked(handler, []),
            "/truncated": lambda handler: chunked(handler, [], trailers=b""),
            "/close-delimited": close_delimited,
        }
        for path, size, outcome in (
            ("/length", 0, "readable"),
            ("/chunked", 0, "readable"),
            ("/length", len(DATA), "unexpectedContent"),
            ("/chunked", len(DATA), "unexpectedContent"),
            ("/truncated", 0, "incompleteTransfer"),
            ("/close-delimited", 0, "unexpectedContent"),
        ):
            with self.subTest(path=path, size=size):
                monitor = checks.DownloadChecks(self.limits)
                result = monitor.check_access(self.file(path, registered_bytes=size))
                self.assertEqual((result.outcome, result.bytes_received), (outcome, 0))

    def test_counted_databus_redirect_and_redirect_loop_are_stopped(self):
        self.server.routes = {
            "/blocked": lambda handler: reply(handler, 307, DATA, Location=(
                "https://Databus.dbpedia.org./knowledge-graph-catalog/kg/core/1/file.ttl")),
            "/loop": lambda handler: reply(handler, 301, b"", Location="/loop"),
        }
        monitor = checks.DownloadChecks(self.limits)
        result = monitor.check_integrity(self.file("/blocked"))
        self.assertEqual((result.outcome, result.reason, result.bytes_received),
                         ("httpError", "databus-download-route", 0))
        self.assertEqual(monitor.check_access(self.file("/loop")).reason, "invalid-redirect")
        self.assertEqual(len(self.server.requests), checks.MAX_REDIRECTS + 2)

    def test_integrity_compares_complete_raw_bytes_and_rechecks_have_distinct_ids(self):
        raw = b"\x1f\x8b\x08\x00" + DATA
        expected = hashlib.sha256(raw).hexdigest()
        self.server.routes = {"/data": lambda handler: reply(
            handler, data=raw, **{"Content-Type": "application/gzip"})}
        monitor = checks.DownloadChecks(self.limits)
        file = self.file("/data", expected_sha256=expected, published_sha256=expected)
        match = monitor.check_integrity(file)
        mismatch = monitor.check_integrity(self.file("/data"))
        self.assertEqual((match.outcome, match.computed_sha256, match.bytes_received), ("match", expected, len(raw)))
        self.assertEqual((mismatch.outcome, mismatch.computed_sha256), ("mismatch", expected))
        self.assertNotEqual(match.observation_id, mismatch.observation_id)
        self.assertEqual(match.checked_at.utcoffset().total_seconds(), 0)
        self.assertTrue(all("Range" not in headers for _, headers in self.server.requests))

    def test_incomplete_content_length_and_chunked_response_charge_bytes_without_digest(self):
        self.server.routes = {
            "/short": lambda handler: reply(handler, data=DATA, **{"Content-Length": "26"}),
            "/broken": lambda handler: chunked(handler, [DATA], complete=False),
            "/good": lambda handler: chunked(handler, [DATA[:8], DATA[8:]]),
            "/partial": lambda handler: reply(handler, 206, DATA[:8], **{"Content-Range": "bytes 0-7/24"}),
        }
        monitor = checks.DownloadChecks(self.limits)
        for path in ["/short", "/broken", "/partial"]:
            with self.subTest(path=path):
                result = monitor.check_integrity(self.file(path))
                self.assertEqual((result.outcome, result.computed_sha256), ("incompleteTransfer", None))
        self.assertEqual(monitor.bytes_received, 2 * len(DATA))
        self.assertEqual(monitor.check_integrity(self.file("/good")).outcome, "match")
        self.assertEqual(monitor.bytes_received, 3 * len(DATA))

    def test_connection_close_requires_matching_registered_length(self):
        def close_delimited(handler):
            handler.send_response(200)
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(DATA)

        self.server.routes = {"/data": close_delimited}
        monitor = checks.DownloadChecks(self.limits)
        self.assertEqual(monitor.check_integrity(self.file("/data")).outcome, "match")
        incomplete = monitor.check_integrity(self.file("/data", registered_bytes=len(DATA) + 1))
        self.assertEqual((incomplete.outcome, incomplete.bytes_received, incomplete.computed_sha256),
                         ("incompleteTransfer", len(DATA), None))

    def test_exact_byte_budget_can_complete_a_framed_response(self):
        self.server.routes = {"/file": reply}
        monitor = checks.DownloadChecks(replace(self.limits, batch_bytes=len(DATA), file_bytes=len(DATA)))
        self.assertEqual(monitor.check_integrity(self.file("/file")).outcome, "match")
        self.assertEqual(monitor.bytes_left, 0)
        self.assertEqual(monitor.check_integrity(self.file("/file")).reason, "batch-byte-limit")
        self.assertEqual(len(self.server.requests), 1)

    def test_chunk_ending_at_file_or_batch_limit_uses_only_framing_to_confirm_completion(self):
        self.server.routes = {
            "/complete": lambda handler: chunked(handler, [DATA[:8], DATA[8:]],
                                                  trailers=b"X-Finished: yes\r\n\r\n"),
            "/longer": lambda handler: chunked(handler, [DATA, b"more"]),
            "/truncated": lambda handler: chunked(handler, [DATA], complete=False),
            "/truncated-trailer": lambda handler: chunked(handler, [DATA], trailers=b"X-Finished: yes\r\n"),
        }
        size = len(DATA)
        for file_limit, batch_limit, reason in ((size, size * 2, "file-byte-limit"),
                                               (size * 2, size, "batch-byte-limit")):
            limits = replace(self.limits, file_bytes=file_limit, batch_bytes=batch_limit)
            for path, expected in (
                ("/complete", ("match", None, DIGEST)),
                ("/longer", ("incompleteTransfer", reason, None)),
                ("/truncated", ("incompleteTransfer", "truncated-response", None)),
                ("/truncated-trailer", ("incompleteTransfer", "truncated-response", None)),
            ):
                with self.subTest(path=path, limit=reason):
                    monitor = checks.DownloadChecks(limits)
                    result = monitor.check_integrity(self.file(path))
                    self.assertEqual((result.outcome, result.reason, result.computed_sha256), expected)
                    self.assertEqual(result.bytes_received, size)
                    self.assertEqual(monitor.bytes_received, size)

    def test_invalid_chunk_size_is_rejected_before_payload_read(self):
        headers = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        for size_line in (b"-1\r\n", b"+1\r\n", b"not-hex\r\n"):
            with self.subTest(size_line=size_line):
                stream = Mock(wraps=BytesIO(headers + size_line))
                socket = Mock()
                socket.makefile.return_value = stream
                with checks.CheckedHTTPResponse(socket) as response:
                    response.begin()
                    with self.assertRaises(checks.InvalidChunkFraming):
                        response.read1(self.limits.probe_bytes)
                stream.read1.assert_not_called()

    def test_malformed_chunk_delimiter_preserves_bytes_already_read(self):
        def malformed(handler):
            handler.send_response(200)
            handler.send_header("Transfer-Encoding", "chunked")
            handler.end_headers()
            handler.wfile.write(b"3\r\nabc\n\n")

        self.server.routes = {"/malformed": malformed}
        for kind in ("access", "integrity"):
            with self.subTest(kind=kind):
                monitor = checks.DownloadChecks(self.limits)
                check = monitor.check_access if kind == "access" else monitor.check_integrity
                result = check(self.file("/malformed"))
                self.assertEqual((result.outcome, result.reason, result.bytes_received, result.computed_sha256),
                                 ("incompleteTransfer", "invalid-framing", 3, None))
                self.assertEqual(monitor.bytes_received, 3)

    def test_known_file_and_batch_caps_and_unexpected_larger_response(self):
        self.server.routes = {
            "/sized": lambda handler: reply(handler, data=DATA),
            "/chunked": lambda handler: chunked(handler, [b"x" * 100]),
            "/larger": lambda handler: reply(handler, data=b"x" * 100),
        }
        limits = replace(self.limits, file_bytes=32, batch_bytes=40)
        monitor = checks.DownloadChecks(limits)
        result = monitor.check_integrity(self.file("/larger"))
        self.assertEqual((result.outcome, result.reason, result.bytes_received),
                         ("incompleteTransfer", "file-byte-limit", 0))
        result = monitor.check_integrity(self.file("/chunked"))
        self.assertEqual((result.outcome, result.reason, result.bytes_received),
                         ("incompleteTransfer", "file-byte-limit", 32))
        skip = monitor.check_integrity(self.file("/sized"))
        self.assertIsInstance(skip, checks.CheckSkip)
        self.assertEqual(skip.reason, "batch-byte-limit")
        self.assertEqual(monitor.check_access(self.file("/sized")).bytes_received, 8)
        self.assertEqual(monitor.check_access(self.file("/sized")).reason, "batch-byte-limit")
        self.assertEqual(monitor.bytes_received, 40)
        self.assertEqual([path for path, _ in self.server.requests], ["/larger", "/chunked", "/sized"])

    def test_unreliable_size_and_missing_checksum_make_full_check_ineligible(self):
        self.server.routes = {"/file": reply}
        monitor = checks.DownloadChecks(self.limits)
        for file, reason in [
            (self.file("/file", expected_sha256=None), "missing-expected-checksum"),
            (self.file("/file", checksum_issue="checksum-metadata-disagreement"), "checksum-metadata-disagreement"),
            (self.file("/file", registered_bytes=None), "unknown-file-size"),
            (self.file("/file", registered_bytes=1000), "file-byte-limit"),
        ]:
            with self.subTest(reason=reason):
                result = monitor.check_integrity(file)
                self.assertIsInstance(result, checks.CheckSkip)
                self.assertEqual(result.reason, reason)
        self.assertEqual(self.server.requests, [])
        self.assertEqual(monitor.check_access(self.file("/file", registered_bytes=None)).outcome, "readable")

    def test_deadline_interrupts_progress_and_keeps_bytes_already_received(self):
        self.server.routes = {
            "/slow": lambda handler: chunked(handler, [b"byte"] * 40, delay=0.03),
        }
        monitor = checks.DownloadChecks(replace(self.limits, check_seconds=0.25))
        result = monitor.check_integrity(self.file("/slow"))
        self.assertEqual((result.outcome, result.computed_sha256), ("timeout", None))
        self.assertGreater(result.bytes_received, 0)
        self.assertLess(result.bytes_received, 160)
        self.assertEqual(monitor.bytes_received, result.bytes_received)
        with patch.object(checks, "monotonic", return_value=monitor.ends_at):
            result = monitor.check_access(self.file("/slow"))
        self.assertIsInstance(result, checks.CheckSkip)
        self.assertEqual(result.reason, "batch-time-limit")
        self.assertEqual(len(self.server.requests), 1)


if __name__ == "__main__":
    unittest.main()
