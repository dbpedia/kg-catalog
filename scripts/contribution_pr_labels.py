#!/usr/bin/python3 -IS
"""Proposed fixed-scope label writer for dbpedia/kg-catalog pull requests."""

import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys


REPOSITORY = "dbpedia/kg-catalog"
TYPE_LABELS = frozenset({
    "new-kg", "kg-metadata-update", "kg-metadata-correction",
    "bug", "enhancement", "documentation",
})
REVIEW_LABEL = "status: needs-review"
APPROVED_LABELS = TYPE_LABELS | {"community-contribution", REVIEW_LABEL}
DISPOSITIONS = frozenset({
    "done", "done - keep open to validate if all is good", "duplicate", "invalid", "wontfix",
})
EXTERNAL_ASSOCIATIONS = frozenset({"NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER"})
ACCOUNT_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
INSTALL_PATH = ACCOUNT_HOME / ".codex/bin/dbpedia-catalog-pr-labels"
GH = str(ACCOUNT_HOME / ".local/bin/gh")
GH_ENV = {
    "HOME": str(ACCOUNT_HOME),
    "PATH": "/usr/bin:/bin",
    "GH_CONFIG_DIR": str(ACCOUNT_HOME / ".config/gh"),
    "GH_HOST": "github.com",
    "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1",
    "GH_NO_UPDATE_NOTIFIER": "1",
    "GH_PAGER": "/bin/cat",
    "GH_PROMPT_DISABLED": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
}

ADD_LABELS = """
mutation($pr: ID!, $labels: [ID!]!) {
  addLabelsToLabelable(input: {labelableId: $pr, labelIds: $labels}) {
    labelable { __typename ... on PullRequest { id } }
  }
}
"""


class GateError(Exception):
    """The operation was declined or could not be verified."""


def github_api(method, endpoint, *, pages=False, payload=None):
    command = [GH, "api", "--hostname", "github.com", "--method", method, endpoint]
    if pages:
        command.extend(["--paginate", "--slurp"])
    if payload is not None:
        command.extend(["--input", "-"])
    try:
        result = subprocess.run(
            command, input=json.dumps(payload) if payload is not None else "",
            text=True, capture_output=True, check=True, timeout=30,
            cwd=str(INSTALL_PATH.parent.parent), env=GH_ENV,
        )
        data = json.loads(result.stdout)
        if pages:
            if not isinstance(data, list) or not data or not all(isinstance(page, list) for page in data):
                raise GateError("GitHub returned an incomplete paginated response.")
            return [item for page in data for item in page]
        return data
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise GateError("GitHub request failed or returned an invalid response.") from error


def pull_request(api, number):
    pr = api("GET", f"repos/{REPOSITORY}/pulls/{number}")
    if (pr["number"] != number or pr["base"]["repo"]["full_name"].lower() != REPOSITORY
            or not pr["node_id"]):
        raise GateError("GitHub did not return the expected backend pull request.")
    return pr


def check_target(pr, head):
    if pr["state"] != "open" or pr["draft"] is not False:
        raise GateError("A label target must be open and ready for review.")
    if pr["head"]["sha"] != head:
        raise GateError("The PR head changed. Run triage again.")
    author = pr["user"]
    fork = pr["head"]["repo"]
    if (author["type"] != "User" or author["login"].endswith("[bot]")
            or pr["author_association"] not in EXTERNAL_ASSOCIATIONS
            or not fork or fork["fork"] is not True
            or fork["owner"]["login"].lower() != author["login"].lower()):
        raise GateError("The PR fails the external contributor provenance check.")


def add_labels(api, number, head, updated_at, labels):
    if type(number) is not int or not 1 <= number <= 10**19 - 1:
        raise GateError("Provide a positive PR number.")
    if not re.fullmatch(r"[a-f0-9]{40}", head) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", updated_at
    ):
        raise GateError("Provide the GitHub head SHA and updated_at from the triage plan.")
    requested = set(labels)
    if not requested or requested - APPROVED_LABELS:
        raise GateError("Provide only approved label names.")

    pr = pull_request(api, number)
    check_target(pr, head)
    current = {label["name"] for label in pr["labels"]}
    missing = requested - current
    if not missing:
        return "All requested labels are already present."
    if pr["updated_at"] != updated_at:
        raise GateError("The PR changed since triage. Run triage again.")
    if current & DISPOSITIONS or (missing & TYPE_LABELS and (current & TYPE_LABELS) - requested):
        raise GateError("The PR has an existing maintainer disposition or conflicting type label.")

    inventory = api("GET", f"repos/{REPOSITORY}/labels?per_page=100", pages=True)
    label_ids = {label["name"]: label["node_id"] for label in inventory if not label.get("archived_at")}
    if any(not label_ids.get(name) for name in missing):
        raise GateError("A requested addition is missing from the active repository label inventory.")

    events = api("GET", f"repos/{REPOSITORY}/issues/{number}/events?per_page=100", pages=True)
    if any(event["event"] == "unlabeled" and event["label"]["name"] in missing for event in events):
        raise GateError("A requested label was previously removed. Ask the maintainer to decide.")

    if REVIEW_LABEL in missing:
        reviews = api("GET", f"repos/{REPOSITORY}/pulls/{number}/reviews?per_page=100", pages=True)
        if (any(name.startswith("status:") for name in current)
                or pr["requested_teams"] or any(user["type"] == "User" for user in pr["requested_reviewers"])
                or any(review["state"] in {"APPROVED", "CHANGES_REQUESTED", "COMMENTED"}
                       and review.get("user") and review["user"]["type"] == "User"
                       and review["user"]["login"].lower() != pr["user"]["login"].lower()
                       for review in reviews)):
            raise GateError("The PR has review activity or status that requires maintainer judgment.")

    # Recheck the plan after reading the label inventory, events and any reviews.
    fresh = pull_request(api, number)
    check_target(fresh, head)
    evidence = ("node_id", "updated_at", "title", "body", "labels", "requested_reviewers", "requested_teams")
    if fresh["base"]["ref"] != pr["base"]["ref"] or any(fresh[key] != pr[key] for key in evidence):
        raise GateError("The PR changed during preflight. Run triage again.")

    payload = {"query": ADD_LABELS, "variables": {
        "pr": pr["node_id"], "labels": [label_ids[name] for name in sorted(missing)],
    }}
    confirmed = False
    try:
        response = api("POST", "graphql", payload=payload)
        result = response["data"]["addLabelsToLabelable"]["labelable"]
        confirmed = not response.get("errors") and result == {"__typename": "PullRequest", "id": pr["node_id"]}
    except (GateError, KeyError, TypeError):
        pass

    # A failed response may still have applied some or all additions.
    try:
        after = pull_request(api, number)
        remaining = requested - {label["name"] for label in after["labels"]}
    except (GateError, KeyError, TypeError, AttributeError) as error:
        raise GateError("Label outcome is unknown. Refresh triage before retrying.") from error
    if remaining:
        names = ", ".join(sorted(remaining))
        raise GateError(f"Requested labels still missing: {names}. Refresh triage before retrying.")
    return "Verified requested labels." if confirmed else "Verified requested labels after an uncertain response."


def main(arguments):
    if len(arguments) < 5 or arguments[0] != "add" or not re.fullmatch(r"[1-9][0-9]{0,18}", arguments[1]):
        print("Usage: dbpedia-catalog-pr-labels add PR_NUMBER HEAD_SHA UPDATED_AT LABEL [LABEL ...]", file=sys.stderr)
        return 2
    if Path(__file__).resolve() != INSTALL_PATH:
        print("Live use requires a separately reviewed installation outside the checkout.", file=sys.stderr)
        return 2

    _, number, head, updated_at, *labels = arguments
    try:
        print(add_labels(github_api, int(number), head, updated_at, labels))
    except GateError as error:
        print(error, file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError):
        print("GitHub returned incomplete evidence. Refresh triage before retrying.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
