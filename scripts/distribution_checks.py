"""Bounded anonymous HTTP checks for exact catalog registrations."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import http.client
import math
import re
import signal
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit
from uuid import uuid4

from distribution_inventory import Registration


USER_AGENT = "kg-catalog-distribution-monitor/1.0 (https://github.com/dbpedia/kg-catalog)"
READ_SIZE = 64 * 1024
MAX_CHUNK_LINE = 64 * 1024
MAX_REDIRECTS = 5
DATABUS_HOSTS = {"databus.dbpedia.org", "databus.dev.dbpedia.link"}


@dataclass(frozen=True)
class CheckLimits:
    file_bytes: int = 2_000_000_000
    batch_bytes: int = 10_000_000_000
    probe_bytes: int = 1024
    socket_seconds: float = 15
    check_seconds: float = 15 * 60
    batch_seconds: float = 50 * 60
    publish_reserve_seconds: float = 60

    def __post_init__(self):
        if any(type(n) is not int or n <= 0 for n in (self.file_bytes, self.batch_bytes, self.probe_bytes)):
            raise ValueError("Byte limits must be positive integers")
        times = (self.socket_seconds, self.check_seconds, self.batch_seconds, self.publish_reserve_seconds)
        if (not all(math.isfinite(seconds) for seconds in times)
                or min(self.socket_seconds, self.check_seconds) <= 0
                or not 0 <= self.publish_reserve_seconds < self.batch_seconds):
            raise ValueError("Invalid check or batch time limits")


@dataclass(frozen=True)
class CheckResult:
    registration: Registration
    check_type: str
    observation_id: str
    checked_at: datetime
    outcome: str
    http_status: int | None
    bytes_received: int
    computed_sha256: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class CheckSkip:
    registration: Registration
    check_type: str
    decided_at: datetime
    reason: str


@dataclass
class Transfer:
    http_status: int | None = None
    bytes_received: int = 0


class CheckDeadline(Exception):
    pass


class InvalidChunkFraming(http.client.HTTPException):
    pass


class CheckedHTTPResponse(http.client.HTTPResponse):
    """Validate chunk framing before http.client uses it to read body bytes."""

    def _read_chunk_line(self):
        line = self.fp.readline(MAX_CHUNK_LINE + 1)
        if not line:
            raise http.client.IncompleteRead(b"")
        if len(line) > MAX_CHUNK_LINE or not line.endswith(b"\r\n"):
            raise InvalidChunkFraming
        return line

    def _read_next_chunk_size(self):
        line = self._read_chunk_line()
        size = re.fullmatch(rb"([0-9A-Fa-f]+)(?:[ \t]*;[^\r\n]*)?\r\n", line)
        if not size:
            raise InvalidChunkFraming
        return int(size[1], 16)

    def _get_chunk_left(self):
        if self.chunk_left == 0:
            if self._safe_read(2) != b"\r\n":
                raise InvalidChunkFraming
            self.chunk_left = None
        return super()._get_chunk_left()

    def _read_and_discard_trailer(self):
        while self._read_chunk_line() != b"\r\n":
            pass

    def read_chunk_end(self):
        """Consume framing only and report whether it ends the body."""
        return self._get_chunk_left() is None


def _deadline_expired(_signum, _frame):
    raise CheckDeadline


@contextmanager
def _deadline(seconds):
    """Bound the whole HTTP attempt, including DNS, headers and trickling bodies."""
    # Checks run sequentially in the main thread of the Linux runner.
    if signal.getitimer(signal.ITIMER_REAL) != (0, 0):
        raise RuntimeError("The distribution monitor requires an unused process timer")
    previous = signal.signal(signal.SIGALRM, _deadline_expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, max(seconds, 1e-6))
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _content_length(response):
    raw = response.headers.get_all("Content-Length", [])
    if not raw:
        return None
    if len(raw) != 1 or not re.fullmatch(r"[0-9]{1,20}", raw[0]):
        raise ValueError("Invalid Content-Length")
    return int(raw[0])


def _length(response):
    length = _content_length(response)
    encodings = response.headers.get_all("Transfer-Encoding", [])
    if encodings and (length is not None or len(encodings) != 1 or encodings[0].lower() != "chunked"):
        raise ValueError("Ambiguous transfer framing")
    return length


def _looks_like_html(data):
    return data.lstrip().lower().startswith((b"<html", b"<!doctype html"))


def _http_error(status):
    if status in {401, 403, 407, 451}:
        return "restricted"
    if status in {404, 410}:
        return "notFound"
    if status == 429:
        return "throttled"
    return "httpError"


class DownloadChecks:
    """Run sequential checks with one shared byte and time budget."""

    def __init__(self, limits=CheckLimits()):
        self.limits = limits
        self.bytes_received = 0
        self.ends_at = monotonic() + limits.batch_seconds - limits.publish_reserve_seconds

    @property
    def bytes_left(self):
        return self.limits.batch_bytes - self.bytes_received

    @staticmethod
    def _read(response, count, transfer):
        data = response.read1(min(count, READ_SIZE))
        transfer.bytes_received += len(data)
        return data

    def check_access(self, registration):
        return self._run(registration, "access")

    def check_integrity(self, registration):
        return self._run(registration, "integrity")

    def integrity_exclusion(self, registration):
        """Check registered prerequisites independently of the remaining batch budget."""
        if registration.checksum_issue or registration.expected_sha256 is None:
            return registration.checksum_issue or "missing-expected-checksum"
        if registration.registered_bytes is None:
            return "unknown-file-size"
        if registration.registered_bytes > self.limits.file_bytes:
            return "file-byte-limit"
        return None

    def _skip_reason(self, registration, kind, seconds_left):
        if seconds_left <= 0:
            return "batch-time-limit"
        if kind == "integrity":
            exclusion = self.integrity_exclusion(registration)
            if exclusion:
                return exclusion
            if registration.registered_bytes > self.bytes_left:
                return "batch-byte-limit"
        if self.bytes_left <= 0:
            return "batch-byte-limit"
        return None

    def _run(self, registration, kind):
        seconds_left = self.ends_at - monotonic()
        reason = self._skip_reason(registration, kind, seconds_left)
        if reason:
            return CheckSkip(registration, kind, datetime.now(timezone.utc), reason)

        transfer = Transfer()
        observation_id = uuid4().urn
        try:
            with _deadline(min(seconds_left, self.limits.check_seconds)):
                outcome, reason, digest = self._request(registration, kind, transfer)
        except (TimeoutError, CheckDeadline):
            outcome, reason, digest = "timeout", None, None
        except http.client.IncompleteRead:
            outcome, reason, digest = "incompleteTransfer", "truncated-response", None
        except InvalidChunkFraming:
            outcome, reason, digest = "incompleteTransfer", "invalid-framing", None
        except UnicodeError:
            outcome, reason, digest = "httpError", "invalid-download-url", None
        except (OSError, http.client.HTTPException):
            if transfer.http_status in {200, 206}:
                outcome, reason, digest = "incompleteTransfer", "transfer-error", None
            else:
                outcome, reason, digest = "networkError", None, None
        self.bytes_received += transfer.bytes_received
        return CheckResult(registration, kind, observation_id, datetime.now(timezone.utc),
                           outcome, transfer.http_status, transfer.bytes_received, digest, reason)

    def _request(self, registration, kind, transfer):
        url = registration.url
        headers = {"Accept-Encoding": "identity", "Connection": "close", "User-Agent": USER_AGENT}
        probe = min(self.limits.probe_bytes, self.bytes_left) if kind == "access" else None
        if probe:
            headers["Range"] = f"bytes=0-{probe - 1}"

        for hop in range(MAX_REDIRECTS + 1):
            try:
                target = urlsplit(url)
                host, port = target.hostname, target.port
            except ValueError:
                return "httpError", "invalid-download-url", None
            if target.scheme not in {"http", "https"} or not host or target.username is not None:
                return "httpError", "invalid-download-url", None
            if host.rstrip(".") in DATABUS_HOSTS:
                return "httpError", "databus-download-route", None
            path = target.path or "/"
            if target.query:
                path += "?" + target.query
            if not path.isascii():
                path = quote(path, safe="/?:@!$&'()*+,;=%[]")
            connection = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
            with closing(connection(host, port, timeout=self.limits.socket_seconds)) as conn:
                conn.response_class = CheckedHTTPResponse
                transfer.http_status = None
                conn.request("GET", path, headers=headers)
                with conn.getresponse() as response:
                    transfer.http_status = response.status
                    if response.status not in {301, 302, 303, 307, 308}:
                        return self._handle_response(response, registration, probe, transfer)
                    location = response.getheader("Location")
                    if not location or hop == MAX_REDIRECTS:
                        return "httpError", "invalid-redirect", None
                    try:
                        url = urljoin(url, location)
                    except ValueError:
                        return "httpError", "invalid-redirect", None
        raise AssertionError("Unreachable redirect loop exit")

    def _handle_response(self, response, registration, probe, transfer):
        status = response.status
        content_range = response.getheader("Content-Range", "")
        if (probe is not None and status == 416 and content_range == "bytes */0"
                and registration.registered_bytes == 0):
            return "readable", None, None
        if status not in {200, 206}:
            return _http_error(status), None, None
        if probe is None and (status == 206 or content_range):
            return "incompleteTransfer", "partial-response", None
        if (response.getheader("Content-Encoding", "identity").lower() != "identity"
                or response.headers.get_content_type() in {"text/html", "application/xhtml+xml"}):
            return "unexpectedContent", None, None
        try:
            length = _length(response)
        except ValueError:
            return "incompleteTransfer", "invalid-framing", None
        if probe is not None:
            return self._probe(response, content_range, length, probe, registration, transfer)
        return self._integrity(response, length, registration, transfer)

    def _probe(self, response, content_range, length, probe, registration, transfer):
        if response.status == 206:
            match = re.fullmatch(r"bytes 0-([0-9]{1,20})/([0-9]{1,20}|\*)", content_range)
            if not match:
                return "unexpectedContent", "invalid-content-range", None
            end, total = match.groups()
            wanted = int(end) + 1
            if wanted > probe or (total != "*" and wanted > int(total)) or length not in {None, wanted}:
                return "unexpectedContent", "invalid-content-range", None
        else:
            wanted = min(probe, length) if length is not None else probe
        data = bytearray()
        while len(data) < wanted:
            chunk = self._read(response, wanted - len(data), transfer)
            if not chunk:
                break
            data.extend(chunk)
        if len(data) < wanted and (length is not None or response.status == 206):
            return "incompleteTransfer", "truncated-response", None
        # A chunked read returns empty only after the final chunk and trailers.
        expected_empty = registration.registered_bytes == 0 and (length == 0 or response.chunked)
        if _looks_like_html(data) or (not data and not expected_empty):
            return "unexpectedContent", None, None
        return "readable", None, None

    def _integrity(self, response, length, registration, transfer):
        cap = min(self.limits.file_bytes, self.bytes_left)
        limit_reason = "file-byte-limit" if cap == self.limits.file_bytes else "batch-byte-limit"
        if length is not None and length > cap:
            return "incompleteTransfer", limit_reason, None

        digest = hashlib.sha256()
        prefix = bytearray()
        while length is None or transfer.bytes_received < length:
            remaining = cap - transfer.bytes_received
            if remaining <= 0:
                if remaining == 0 and response.chunked and response.read_chunk_end():
                    break
                return "incompleteTransfer", limit_reason, None
            chunk = self._read(response, remaining if length is None else min(
                remaining, length - transfer.bytes_received), transfer)
            if not chunk:
                break
            if len(prefix) < 64:
                prefix.extend(chunk[:64 - len(prefix)])
                if _looks_like_html(prefix):
                    return "unexpectedContent", None, None
            digest.update(chunk)

        expected_length = length
        if length is None and not response.chunked:
            # A bare EOF alone cannot distinguish a complete file from a cut-off.
            expected_length = registration.registered_bytes
        if expected_length is not None and transfer.bytes_received != expected_length:
            return "incompleteTransfer", "truncated-response", None
        if not transfer.bytes_received and registration.registered_bytes != 0:
            return "unexpectedContent", None, None
        actual = digest.hexdigest()
        return ("match" if actual == registration.expected_sha256 else "mismatch"), None, actual
