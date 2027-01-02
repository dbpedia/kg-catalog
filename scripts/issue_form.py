"""Read submitted values from the New KG issue form."""
import re
from pathlib import Path

import yaml


FORM = Path(__file__).resolve().parents[1] / ".github/ISSUE_TEMPLATE/new-kg-submission.yml"


def parse_issue_fields(body):
    template = yaml.safe_load(FORM.read_text(encoding="utf-8"))
    labels = [entry["attributes"]["label"].strip() for entry in template["body"]
              if "label" in entry.get("attributes", {})]
    lines = body.splitlines(keepends=True)
    headings = {label: [] for label in labels}
    fence = None
    for index, line in enumerate(lines):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\r\n"))
        if marker:
            run, rest = marker.groups()
            if fence is None:
                if run[0] == "~" or "`" not in rest:
                    fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and not rest.strip():
                fence = None
        elif fence is None and line.startswith("### "):
            label = line[4:].strip()
            if label in headings:
                headings[label].append(index)

    # Form fields have a fixed order. Work backwards so a section such as
    # "### License" in the description does not hide the actual License field.
    fields = {}
    end = len(lines)
    for label in reversed(labels):
        candidates = [index for index in headings[label] if index < end]
        if not candidates:
            continue
        start = candidates[-1]
        value = "".join(lines[start + 1:end]).strip()
        fields[label] = None if value in ("", "_No response_") else value
        end = start
    return fields
