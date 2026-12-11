"""Offline large capture for an actual Codex PTY transport exercise."""
import importlib.util
import time
import sys
from pathlib import Path

source = Path(__file__).resolve().parents[1] / "scripts/dbpedia_catalog_read.py"
spec = importlib.util.spec_from_file_location("reader", source)
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)
reader.stream_capture(reader.encoded_record("pr-evidence", 16, {
    "capture_id": "a" * 32, "acquired_start": time.time_ns(), "acquired_end": time.time_ns(),
    "data": {"fixture": "0123456789abcdef" * (130000 if sys.argv[1:] == ["large"] else 13000)}, "gaps": [],
}))
