#!/usr/bin/python3 -IS
"""Fixed-scope label writer for dbpedia/kg-catalog pull requests."""

import argparse
import hashlib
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


def pr_state(pr, number):
    if (pr["number"] != number or pr["base"]["repo"]["full_name"].lower() != REPOSITORY
            or not pr["node_id"]):
        raise GateError("GitHub did not return the expected backend pull request.")
    if any(not re.fullmatch(r"[a-f0-9]{40}", pr[side]["sha"]) for side in ("base", "head")):
        raise GateError("GitHub returned an invalid base or head revision.")
    author = pr["user"]
    fork = pr["head"]["repo"]
    return {
        "number": pr["number"], "node_id": pr["node_id"], "state": pr["state"],
        "draft": pr["draft"], "updated_at": pr["updated_at"], "title": pr["title"], "body": pr["body"],
        "base_ref": pr["base"]["ref"], "base_sha": pr["base"]["sha"], "head_sha": pr["head"]["sha"],
        "author": {key: author[key] for key in ("id", "login", "type")},
        "author_association": pr["author_association"],
        "head_repository": fork["full_name"] if fork else None,
        "fork_owner": fork["owner"]["id"] if fork and fork["fork"] is True else None,
        "changed_files": pr["changed_files"], "comment_count": pr["comments"],
        "review_comment_count": pr["review_comments"],
        "labels": {label["name"]: label["node_id"] for label in pr["labels"]},
        "requested_reviewers": pr["requested_reviewers"], "requested_teams": pr["requested_teams"],
    }


def check_target(pr):
    if pr["state"] != "open" or pr["draft"] is not False:
        raise GateError("A label target must be open and ready for review.")
    author = pr["author"]
    if (author["type"] != "User" or author["login"].lower().endswith("[bot]")
            or pr["author_association"] not in EXTERNAL_ASSOCIATIONS
            or pr["fork_owner"] != author["id"]):
        raise GateError("The PR fails the external contributor provenance check.")
    if pr["base_ref"] != "main":
        raise GateError("A PR targeting another branch requires manual triage.")


def complete_patch(file):
    patch = file.get("patch")
    if patch is None:
        return False
    # GitHub supplies hunks without file headers. Count LF-delimited patch lines so
    # executable or sensitive changes cannot be missed behind an omitted hunk.
    lines = patch.split("\n")
    return (lines[0].startswith("@@ ")
            and sum(line.startswith("+") for line in lines) == file["additions"]
            and sum(line.startswith("-") for line in lines) == file["deletions"])


def main_tip(api):
    ref = api("GET", f"repos/{REPOSITORY}/git/ref/heads/main")
    target = ref["object"]
    if (ref["ref"] != "refs/heads/main" or target["type"] != "commit"
            or not re.fullmatch(r"[a-f0-9]{40}", target["sha"])):
        raise GateError("GitHub did not return the live main branch revision.")
    return target["sha"]


def read_evidence(api, number, names):
    pulls = f"repos/{REPOSITORY}/pulls/{number}"
    issues = f"repos/{REPOSITORY}/issues/{number}"
    pr = pr_state(api("GET", pulls), number)
    base_tip_sha = main_tip(api)
    viewer = api("GET", "user")["id"]
    inventory = api("GET", f"repos/{REPOSITORY}/labels?per_page=100", pages=True)
    label_ids = {label["name"]: label["node_id"] for label in inventory
                 if label["name"] in names and not label.get("archived_at")}
    files = api("GET", f"{pulls}/files?per_page=100", pages=True)
    if (len(files) != pr["changed_files"] or len({file["filename"] for file in files}) != len(files)
            or not files or any(not complete_patch(file) for file in files)):
        raise GateError("Changed file or patch evidence is incomplete. Triage this PR manually.")
    comments = api("GET", f"{issues}/comments?per_page=100", pages=True)
    review_comments = api("GET", f"{pulls}/comments?per_page=100", pages=True)
    if len(comments) != pr["comment_count"] or len(review_comments) != pr["review_comment_count"]:
        raise GateError("GitHub comment evidence is incomplete. Triage this PR manually.")
    reviews = api("GET", f"{pulls}/reviews?per_page=100", pages=True)
    timeline = api("GET", f"{issues}/timeline?per_page=100", pages=True)
    fresh = pr_state(api("GET", pulls), number)
    if fresh != pr or main_tip(api) != base_tip_sha:
        raise GateError("The PR or its base branch changed while gathering evidence. Run triage again.")
    # Keep timeline records with queue or classification context. Fetch canonical
    # comment/review bodies from the dedicated endpoints above.
    events = [event for event in timeline if event["event"] not in {
        "committed", "commented", "reviewed",
    }]
    return {
        "repository": REPOSITORY, "actor_id": viewer, "pr": pr, "base_tip_sha": base_tip_sha,
        "requested": sorted(names),
        "label_ids": label_ids, "files": files, "comments": comments, "review_comments": review_comments,
        "reviews": reviews, "timeline": events,
    }


def plan_digest(evidence):
    encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def validate_request(number, names):
    if type(number) is not int or not 1 <= number <= 10**19 - 1:
        raise GateError("Provide a positive PR number.")
    names = set(names)
    if not names or names - APPROVED_LABELS:
        raise GateError("Provide only approved label names.")
    if not names & TYPE_LABELS:
        raise GateError("Include at least one reviewed contribution type, even if it is already present.")
    return names


def check_decisions(evidence, missing):
    pr = evidence["pr"]
    current = pr["labels"].keys()
    if current & DISPOSITIONS or (current & TYPE_LABELS) - set(evidence["requested"]):
        raise GateError("The PR has an existing maintainer disposition or conflicting type label.")
    if any(not evidence["label_ids"].get(name) for name in missing):
        raise GateError("A requested addition is missing from the active repository label inventory.")
    if any(event["event"] == "unlabeled" and event["label"]["name"] in missing
           for event in evidence["timeline"]):
        raise GateError("A requested label was previously removed. Ask the maintainer to decide.")
    return REVIEW_LABEL in missing and review_confirmation_required(evidence)


def review_confirmation_required(evidence):
    pr = evidence["pr"]
    author_id = pr["author"]["id"]

    def potentially_human(record):
        user = record["user"]
        return user is None or (user["type"] != "Bot" and user["id"] != author_id)

    if (any(name.startswith("status:") for name in pr["labels"])
            or pr["requested_teams"] or any(user["type"] != "Bot" for user in pr["requested_reviewers"])
            or any(review["state"] != "PENDING" and potentially_human(review)
                   for review in evidence["reviews"])):
        raise GateError("The PR has review activity or status that requires maintainer judgment.")
    return any(potentially_human(comment)
               for comment in evidence["comments"] + evidence["review_comments"])


def make_plan(api, number, names):
    names = validate_request(number, names)
    evidence = read_evidence(api, number, names)
    check_target(evidence["pr"])
    missing = names - evidence["pr"]["labels"].keys()
    confirmation_required = bool(missing and check_decisions(evidence, missing))
    return {
        "digest": plan_digest(evidence), "additions": sorted(missing),
        "operator_status_confirmation_required": confirmation_required, "evidence": evidence,
    }


def concurrent_change(before, after, applied):
    before_pr = before["pr"]
    after_pr = after["pr"]
    expected_labels = {**before_pr["labels"], **applied}
    if after_pr["labels"] != expected_labels:
        return True
    # GitHub may update the PR timestamp on our own label write.
    pr_fields = before_pr.keys() - {"labels", "updated_at"}
    if any(before_pr[field] != after_pr[field] for field in pr_fields):
        return True
    # Match only new expected label events attributed to our authenticated identity.
    # An unlabeled event, another actor, or an unexpected name remains a state change.
    prior_events = before["timeline"]
    events = [event for event in after["timeline"] if not (
        event["event"] == "labeled" and event["label"]["name"] in applied
        and (event.get("actor") or {}).get("id") == before["actor_id"] and event not in prior_events
    )]
    return (events != prior_events
            or any(before[key] != after[key] for key in before.keys() - {"pr", "timeline"}))


def add_labels(api, number, digest, names, status_confirmation=None):
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise GateError("Provide the complete digest from the reviewed plan.")
    names = validate_request(number, names)
    before = read_evidence(api, number, names)
    pr = before["pr"]
    check_target(pr)
    missing = names - pr["labels"].keys()
    if not missing:
        return "All requested labels are already present."
    if plan_digest(before) != digest:
        raise GateError("The reviewed evidence has changed. Run fresh triage.")
    if check_decisions(before, missing) and status_confirmation != digest:
        raise GateError("Status addition requires explicit operator confirmation of this plan digest.")

    payload = {"query": ADD_LABELS, "variables": {
        "pr": pr["node_id"], "labels": [before["label_ids"][name] for name in sorted(missing)],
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
        after = read_evidence(api, number, names)
        actual = after["pr"]["labels"]
        applied = {name: before["label_ids"][name] for name in missing if name in actual}
        raced = concurrent_change(before, after, applied)
    except (GateError, KeyError, TypeError, AttributeError) as error:
        raise GateError("Label outcome or post-write evidence is unknown. Ask a maintainer to verify.") from error
    if raced:
        raise GateError("Concurrent change detected after the label request. Stop for manual maintainer follow-up.")
    remaining = names - actual.keys()
    if remaining:
        names = ", ".join(sorted(remaining))
        raise GateError(f"Requested labels still missing: {names}. Refresh triage before retrying.")
    return "Verified requested labels." if confirmed else "Verified requested labels after an uncertain response."


def main(arguments):
    parser = argparse.ArgumentParser(prog="dbpedia-catalog-pr-labels")
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("plan", "add"):
        command = modes.add_parser(mode, allow_abbrev=False)
        command.add_argument("number", type=int)
        if mode == "add":
            command.add_argument("digest")
            command.add_argument("--confirm-status", metavar="DIGEST")
        command.add_argument("labels", nargs="+")
    args = parser.parse_args(arguments)
    if Path(__file__).resolve() != INSTALL_PATH:
        parser.exit(2, "Live use requires a separately reviewed installation outside the checkout.\n")

    try:
        if args.mode == "plan":
            print(json.dumps(make_plan(github_api, args.number, args.labels), indent=2))
        else:
            print(add_labels(github_api, args.number, args.digest, args.labels, args.confirm_status))
    except GateError as error:
        parser.exit(1, f"{error}\n")
    except (KeyError, TypeError, AttributeError):
        parser.exit(1, "GitHub returned incomplete evidence. Refresh triage before retrying.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
