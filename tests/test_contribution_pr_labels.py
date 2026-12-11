import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "contribution_pr_labels.py"
SPEC = importlib.util.spec_from_file_location("contribution_pr_labels", SCRIPT)
labels = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(labels)

HEAD = "a" * 40
CHANGED_HEAD = "b" * 40
UPDATED_AT = "2026-12-11T09:00:00Z"
LATER = "2026-12-11T09:01:00Z"
REPO_PATH = "repos/dbpedia/kg-catalog"
NUMBER = 120
KNOWN_LABELS = {
    "bug", "documentation", "enhancement", "done", "help wanted", "status: needs-review",
}


class MockGitHub:
    def __init__(self):
        self.pr = {
            "number": NUMBER, "node_id": "PR_120", "state": "open", "draft": False,
            "updated_at": UPDATED_AT, "title": "Fix catalog", "body": "",
            "base": {"ref": "main", "repo": {"full_name": "dbpedia/kg-catalog"}},
            "head": {"sha": HEAD, "repo": {"fork": True, "owner": {"login": "contributor"}}},
            "user": {"type": "User", "login": "contributor"},
            "author_association": "CONTRIBUTOR", "labels": [],
            "requested_teams": [], "requested_reviewers": [],
        }
        self.events = []
        self.reviews = []
        self.writes = []
        self.issue_only = False
        self.fail_after = None
        self.reject_readback = False
        self.change_during_preflight = False

    def __call__(self, method, endpoint, *, pages=False, payload=None):
        if method == "POST" and endpoint == "graphql":
            self.assert_mutation(payload)
            names = [identifier.removeprefix("LA_") for identifier in payload["variables"]["labels"]]
            self.writes.append(names)
            for name in names[: self.fail_after]:
                self.pr["labels"].append({"name": name})
            self.pr["updated_at"] = LATER
            if self.fail_after is not None:
                raise labels.GateError("Peer disconnected.")
            return {"data": {"addLabelsToLabelable": {
                "labelable": {"__typename": "PullRequest", "id": "PR_120"},
            }}}
        if method != "GET":
            raise AssertionError((method, endpoint))
        if endpoint == f"{REPO_PATH}/pulls/{NUMBER}":
            if self.issue_only or (self.reject_readback and self.writes):
                raise labels.GateError("GitHub read failed.")
            return copy.deepcopy(self.pr)
        if endpoint == f"{REPO_PATH}/labels?per_page=100" and pages:
            return [{"name": name, "node_id": f"LA_{name}"} for name in KNOWN_LABELS]
        if endpoint == f"{REPO_PATH}/issues/{NUMBER}/events?per_page=100" and pages:
            if self.change_during_preflight:
                self.pr["head"]["sha"] = CHANGED_HEAD
            return self.events
        if endpoint == f"{REPO_PATH}/pulls/{NUMBER}/reviews?per_page=100" and pages:
            return self.reviews
        raise AssertionError((method, endpoint))

    def assert_mutation(self, payload):
        if payload["query"] != labels.ADD_LABELS or payload["variables"]["pr"] != self.pr["node_id"]:
            raise AssertionError(payload)
        if not payload["variables"]["labels"]:
            raise AssertionError("An empty mutation must never be sent.")


class ContributionPRLabelsTest(unittest.TestCase):
    def setUp(self):
        self.github = MockGitHub()

    def add(self, *names, updated_at=UPDATED_AT):
        return labels.add_labels(self.github, NUMBER, HEAD, updated_at, names)

    def test_issue_number_cannot_resolve_to_a_write_target(self):
        self.github.issue_only = True
        with self.assertRaises(labels.GateError):
            self.add("bug")
        self.assertEqual(self.github.writes, [])

    def test_other_repository_is_rejected(self):
        self.github.pr["base"]["repo"]["full_name"] = "dbpedia/kg-catalog-web"
        with self.assertRaisesRegex(labels.GateError, "expected backend"):
            self.add("bug")
        self.assertEqual(self.github.writes, [])

    def test_rejects_unapproved_or_missing_labels_without_partial_writes(self):
        for name in ("help wanted", "community-contribution", "--repo"):
            with self.subTest(label=name):
                with self.assertRaises(labels.GateError):
                    self.add("bug", name)
        self.assertEqual(self.github.writes, [])

    def test_closed_and_draft_prs_cannot_receive_any_labels(self):
        for state, draft in (("open", True), ("closed", False), ("merged", False)):
            with self.subTest(state=state, draft=draft):
                self.github.pr.update(state=state, draft=draft)
                with self.assertRaisesRegex(labels.GateError, "open and ready"):
                    self.add("bug")
        self.assertEqual(self.github.writes, [])

    def test_automated_maintainer_and_uncertain_origins_are_rejected(self):
        original = copy.deepcopy(self.github.pr)
        for changes in ({"user": {"type": "Bot", "login": "github-actions[bot]"}},
                        {"author_association": "MEMBER"},
                        {"head": {"sha": HEAD, "repo": None}}):
            with self.subTest(changes=changes):
                self.github.pr = {**original, **changes}
                with self.assertRaisesRegex(labels.GateError, "provenance"):
                    self.add("bug")
        self.assertEqual(self.github.writes, [])

    def test_rejects_stale_head_timestamp_and_midflight_head_change(self):
        self.github.pr["head"]["sha"] = CHANGED_HEAD
        with self.assertRaisesRegex(labels.GateError, "head changed"):
            self.add("bug")
        self.github.pr["head"]["sha"] = HEAD
        with self.assertRaisesRegex(labels.GateError, "changed since triage"):
            self.add("bug", updated_at=LATER)
        self.github.change_during_preflight = True
        with self.assertRaisesRegex(labels.GateError, "head changed"):
            self.add("bug")
        self.assertEqual(self.github.writes, [])

    def test_adds_only_missing_labels_and_repeat_is_noop(self):
        self.github.pr["labels"] = [{"name": "help wanted"}, {"name": "bug"}]
        self.add("bug", "documentation")
        self.add("bug", "documentation")
        self.assertEqual(self.github.writes, [["documentation"]])
        self.assertEqual({label["name"] for label in self.github.pr["labels"]},
                         {"help wanted", "bug", "documentation"})

    def test_partial_failure_requires_fresh_plan_and_retries_only_missing_labels(self):
        self.github.fail_after = 1
        with self.assertRaisesRegex(labels.GateError, "still missing: documentation"):
            self.add("bug", "documentation")
        self.assertEqual(self.github.writes, [["bug", "documentation"]])
        with self.assertRaisesRegex(labels.GateError, "changed since triage"):
            self.add("bug", "documentation")
        self.github.fail_after = None
        self.add("bug", "documentation", updated_at=LATER)
        self.assertEqual(self.github.writes, [["bug", "documentation"], ["documentation"]])

    def test_lost_confirmation_is_reconciled_without_an_extra_write(self):
        self.github.fail_after = 2
        self.assertIn("verified", self.add("bug").lower())
        self.assertEqual(self.github.writes, [["bug"]])

    def test_failed_readback_reports_unknown_without_retrying(self):
        self.github.reject_readback = True
        with self.assertRaisesRegex(labels.GateError, "outcome is unknown"):
            self.add("bug")
        self.assertEqual(self.github.writes, [["bug"]])

    def test_disposition_conflicting_type_and_prior_removal_are_preserved(self):
        for current in ("done", "enhancement"):
            with self.subTest(current=current):
                self.github.pr["labels"] = [{"name": current}]
                with self.assertRaisesRegex(labels.GateError, "disposition or conflicting type"):
                    self.add("bug")
                self.assertEqual(self.github.pr["labels"], [{"name": current}])
        self.github.pr["labels"] = []
        self.github.events = [{"event": "unlabeled", "label": {"name": "bug"}}]
        with self.assertRaisesRegex(labels.GateError, "previously removed"):
            self.add("bug")
        self.assertEqual(self.github.writes, [])

    def test_retry_respects_a_maintainer_decision_made_after_partial_failure(self):
        self.github.fail_after = 1
        with self.assertRaisesRegex(labels.GateError, "still missing"):
            self.add("bug", "documentation")
        self.github.pr["labels"].append({"name": "done"})
        self.github.fail_after = None
        with self.assertRaisesRegex(labels.GateError, "existing maintainer disposition"):
            self.add("bug", "documentation", updated_at=LATER)
        self.assertEqual(self.github.writes, [["bug", "documentation"]])

    def test_human_review_or_existing_status_blocks_needs_review(self):
        self.github.reviews = [{"state": "CHANGES_REQUESTED", "user": {"type": "User", "login": "maintainer"}}]
        with self.assertRaisesRegex(labels.GateError, "maintainer judgment"):
            self.add(labels.REVIEW_LABEL)
        self.github.reviews = []
        self.github.pr["labels"] = [{"name": "status: accepted"}]
        with self.assertRaisesRegex(labels.GateError, "maintainer judgment"):
            self.add(labels.REVIEW_LABEL)
        self.assertEqual(self.github.writes, [])

    def test_repository_copy_cannot_invoke_live_transport(self):
        with patch.object(labels, "github_api") as api, patch("sys.stderr"):
            self.assertEqual(labels.main(["add", str(NUMBER), HEAD, UPDATED_AT, "bug"]), 2)
        api.assert_not_called()

    def test_transport_uses_fixed_binary_and_json_input(self):
        result = subprocess.CompletedProcess([], 0, stdout=json.dumps({"data": {}}))
        with patch.object(labels.subprocess, "run", return_value=result) as run:
            labels.github_api("POST", "graphql", payload={"query": labels.ADD_LABELS})
        args, kwargs = run.call_args
        self.assertEqual(args[0], [labels.GH, "api", "--hostname", "github.com", "--method",
                                   "POST", "graphql", "--input", "-"])
        self.assertEqual(json.loads(kwargs["input"]), {"query": labels.ADD_LABELS})
        self.assertEqual(kwargs["env"], labels.GH_ENV)
        self.assertNotIn("shell", kwargs)
