"""Verify an acknowledged helper stream captured as JSON lines by Codex tools."""
import argparse
import base64
import hashlib
import json
from pathlib import Path


MAX_BYTES = 2 * 1024 * 1024 + 128


def assemble(lines):
    chunks = []
    identity = None
    size = 0
    complete = False
    for line in lines:
        packet = json.loads(line)
        if complete:
            raise ValueError("Data after completion")
        if "complete" in packet:
            if identity is None or packet != {"complete": identity[0], "count": identity[1]} or len(chunks) != identity[1]:
                raise ValueError("Incomplete capture")
            complete = True
            continue
        required = {"capture", "index", "count", "bytes", "sha256", "data"}
        if set(packet) != required:
            raise ValueError("Invalid packet")
        current = (packet["capture"], packet["count"], packet["bytes"])
        if identity is None:
            identity = current
        if current != identity or packet["index"] != len(chunks) or not 0 < packet["count"] <= 257:
            raise ValueError("Mixed, duplicated or reordered capture")
        chunk = base64.b64decode(packet["data"], validate=True)
        if not 0 < len(chunk) <= 8192 or hashlib.sha256(chunk).hexdigest() != packet["sha256"]:
            raise ValueError("Truncated or damaged packet")
        size += len(chunk)
        if size > MAX_BYTES:
            raise ValueError("Capture too large")
        chunks.append(chunk)
    result = b"".join(chunks)
    if not complete or size != identity[2] or hashlib.sha256(result).hexdigest() != identity[0]:
        raise ValueError("Capture incomplete")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packets", type=Path)
    parser.add_argument("output", type=Path, help="sandboxed destination for the verified frame")
    args = parser.parse_args()
    with args.packets.open() as source:
        # Limits include base64 and framing overhead.
        text = source.read(4 * 1024 * 1024 + 1)
    if len(text) > 4 * 1024 * 1024:
        parser.error("Packet capture too large")
    data = assemble(text.splitlines())
    with args.output.open("xb") as target:
        target.write(data)
    header, _, body = data.partition(b"\n")
    record = json.loads(body)
    print(json.dumps({"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                      "capture_id": record.get("capture_id"), "acquired_start": record.get("acquired_start")}))


if __name__ == "__main__":
    main()
