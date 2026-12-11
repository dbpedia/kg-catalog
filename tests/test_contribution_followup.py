"""Counterexamples from the independent follow-up review. All network evidence is synthetic."""
import contextlib
import copy
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch, MagicMock
from urllib.error import HTTPError
from email.message import Message

from test_dbpedia_catalog_read import reader, pull, changed_file, FixtureAPI, discussion_responses, ACTOR, HEAD, ROOT
from test_contribution_read_transfer import queue


class FollowupTests(unittest.TestCase):
    def api(self):
        return FixtureAPI({('pulls/16', False): pull(), ('pulls/16/files', True): [[changed_file('scripts/a.py')]],
                           **discussion_responses()})

    def test_conflicting_review_and_missing_dismissal_target(self):
        api = self.api()
        api.responses[('issues/16/timeline', True)][0][-1]['state'] = 'changes_requested'
        self.assertTrue(reader.collect(api, 'pr-review', 16)['gaps'])
        api = self.api()
        api.responses[('issues/16/timeline', True)][0].append({'event': 'review_dismissed', 'actor': ACTOR,
            'created_at': 'now', 'dismissed_review': {'review_id': 999, 'state': 'approved', 'dismissal_message': ''}})
        self.assertTrue(reader.collect(api, 'pr-review', 16)['gaps'])
        # A known dismissal transition is legitimate.
        api = self.api()
        api.responses[('pulls/16/reviews', True)][0][0]['state'] = 'DISMISSED'
        api.responses[('issues/16/timeline', True)][0].append({'event': 'review_dismissed', 'actor': ACTOR,
            'created_at': 'now', 'dismissed_review': {'review_id': 3, 'state': 'approved', 'dismissal_message': ''}})
        self.assertEqual(reader.collect(api, 'pr-review', 16)['gaps'], [])

    def test_inline_provenance_fields_and_unknown_association(self):
        for field in ('commit_id', 'original_commit_id', 'pull_request_review_id', 'path', 'created_at', 'updated_at'):
            api = self.api()
            del api.responses[('pulls/16/comments', True)][0][0][field]
            self.assertTrue(reader.collect(api, 'pr-review', 16)['gaps'], field)
        api = self.api()
        api.responses[('pulls/16/comments', True)][0][0]['author_association'] = None
        self.assertTrue(reader.collect(api, 'pr-review', 16)['gaps'])

    def test_deleted_review_author_is_explicit_uncertainty(self):
        api = self.api()
        api.responses[("pulls/16/reviews", True)][1][0]["user"] = None
        self.assertIn("maintainer-evidence", {g["area"] for g in reader.collect(api, "pr-review", 16)["gaps"]})

    def test_cross_reference_without_repository_identity_holds_decisions(self):
        for repository_fields in ({}, {"repository_url": None}):
            with self.subTest(repository_fields=repository_fields):
                api = self.api()
                event = api.responses[("issues/16/timeline", True)][0][1]
                event["source"] = {"issue": {"number": 15, **repository_fields}}
                result = reader.collect(api, "pr-review", 16)
                self.assertEqual(result["data"]["timeline"][1]["source"], {"repository": None, "number": None})
                self.assertIn("relationships", {gap["area"] for gap in result["gaps"]})

    def test_review_request_removed_without_actor_holds_decisions(self):
        for actor_fields in ({}, {"actor": None}):
            with self.subTest(actor_fields=actor_fields):
                api = self.api()
                events = api.responses[("issues/16/timeline", True)][0]
                events.append({"event": "review_request_removed", "created_at": "now",
                               "requested_reviewer": ACTOR, **actor_fields})
                result = reader.collect(api, "pr-review", 16)
                self.assertIsNone(result["data"]["timeline"][-1]["actor"])
                self.assertIn("maintainer-evidence", {gap["area"] for gap in result["gaps"]})

    def test_numeric_links_verified_once_unquoted_and_ambiguity(self):
        api = reader.GitHub()
        raw = b'HTTP/1.1 200 OK\nLink: <https://api.github.com/repositories/8/labels?per_page=100&page=2>; rel=next\n\n[]'
        with patch.object(api, 'request', side_effect=[raw, json.dumps({'id': 8, 'full_name': reader.BACKEND}).encode()]) as request:
            self.assertEqual(api.page('labels', {'per_page': 100, 'page': 1}), ([], True))
            self.assertEqual(request.call_count, 2)
        for link in ('<https://api.github.com/repositories/9/labels?per_page=100&page=2>; rel=next',
                     '<https://api.github.com/repos/dbpedia/kg-catalog/labels?page=2>; nonsense=next',
                     '<https://api.github.com/repos/dbpedia/kg-catalog/labels?page=2>; rel=next, <https://api.github.com/repos/dbpedia/kg-catalog/labels?page=3>; rel=next'):
            with patch.object(api, 'request', return_value=('HTTP/1.1 200 OK\nLink: '+link+'\n\n[]').encode()), self.assertRaises(reader.ReadError):
                api.page('labels', {'per_page': 100, 'page': 1})

    def test_inventory_preserves_deleted_fork_and_detail_holds(self):
        uncertain = pull(17)
        uncertain['head'] = {**uncertain['head'], 'repo': None}
        api = FixtureAPI({('pulls', True): [[pull(), uncertain]], ('labels', True): [[]]})
        result = reader.collect(api, 'scan', None)
        self.assertEqual([pr['number'] for pr in result['data']['prs'][0]], [16, 17])
        self.assertEqual(result['data']['prs'][0][0]['classification_gaps'], [])
        self.assertTrue(result['data']['prs'][0][1]['classification_gaps'])
        api = self.api()
        api.responses[('pulls/16', False)]['head'] = {**pull()['head'], 'repo': None}
        self.assertIn('classification', {g['area'] for g in reader.collect(api, 'pr-review', 16)['gaps']})

    def test_comparison_rejects_superseded_scan_and_numbered_replay(self):
        now = time.time_ns()
        scan = {'scan_id': 'a'*32, 'acquired_start': now-10, 'acquired_end': now-1}
        previous = {'scan_id': 'b'*32, 'scan_started': now}
        with patch.object(queue, 'inventories', return_value=({}, scan)), patch.object(queue, 'load', return_value=(previous, False)), self.assertRaises(ValueError):
            queue.record_scan(Path('unused'), reader.BACKEND)
        with tempfile.TemporaryDirectory() as working:
            p = Path(working)/'capture'
            result = reader.collect(self.api(), 'pr-review', 16)
            p.write_text(reader.encoded_record('pr-review', 16, result))
            queue.read_result(p, reader.BACKEND, 'pr-review', 16, result['capture_id'])
            with self.assertRaises(ValueError):
                queue.read_result(p, reader.BACKEND, 'pr-review', 16, '0'*32)
            result['acquired_start'] -= 901*10**9
            p.write_text(reader.encoded_record('pr-review', 16, result))
            with self.assertRaises(ValueError):
                queue.read_result(p, reader.BACKEND, 'pr-review', 16, result['capture_id'])

    def test_remaining_bytes_and_redirects(self):
        api = reader.GitHub()
        api.token = 'synthetic'
        api.bytes = reader.MAX_TOTAL_BYTES - 2
        response = MagicMock()
        response.status = 200
        response.read1.return_value = b'xxx'
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value = response
        with patch.object(reader, 'build_opener', return_value=opener), self.assertRaises(reader.ReadError):
            api.request(reader.ROOT)
        response.read1.assert_called_once_with(3)
        request = reader.Request('https://api.github.com/'+reader.ROOT)
        self.assertIsNone(reader.RefuseRedirects().redirect_request(request, None, 301, '', {}, 'https://api.github.com/repos/private/other'))
        opener.open.side_effect = HTTPError(request.full_url, 301, '', {}, None)
        api.bytes = 0
        with patch.object(reader, 'build_opener', return_value=opener), self.assertRaises(reader.ReadError):
            api.request(reader.ROOT)
        self.assertEqual(opener.open.call_count, 2)

    def test_failed_response_exhausts_budget_before_followup_opens(self):
        api = reader.GitHub()
        api.token = "synthetic"
        api.bytes = reader.MAX_TOTAL_BYTES - 4
        response = MagicMock()
        response.status = 200
        response.read1.return_value = b"abcde"
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value = response
        with patch.object(reader, "build_opener", return_value=opener):
            with self.assertRaises(reader.ReadError):
                api.request(reader.ROOT)
            with self.assertRaises(reader.ReadError):
                api.get("pulls/16")
        self.assertEqual(api.bytes, reader.MAX_TOTAL_BYTES)
        self.assertEqual(opener.open.call_count, 1)

    def test_rate_limit_and_truncated_body_hold_evidence(self):
        api = reader.GitHub()
        api.token = "synthetic"
        opener = MagicMock()
        opener.open.side_effect = HTTPError("https://api.github.com/"+reader.ROOT, 429, "", {}, None)
        with patch.object(reader, "build_opener", return_value=opener), self.assertRaises(reader.ReadError):
            api.get("pulls/16")
        self.assertEqual(opener.open.call_count, 1)
        response = MagicMock()
        response.status = 200
        response.length = 5
        response.read1.return_value = b""
        opener.open.side_effect = None
        opener.open.return_value.__enter__.return_value = response
        with patch.object(reader, "build_opener", return_value=opener), self.assertRaises(reader.ReadError):
            api.get("pulls/16")

    def test_catalog_refresh_does_not_require_patch(self):
        api = self.api()
        api.responses[('pulls/16/files', True)][0][0]['patch'] = None
        self.assertEqual(reader.collect(api, 'catalog-context', 16)['gaps'], [])

    def test_actual_preflight_detached_fixture_and_git_hook_disabled(self):
        with tempfile.TemporaryDirectory() as working:
            root = Path(working).resolve()
            def git(*args):
                return subprocess.check_output(['/usr/bin/git', '-C', str(root), *args], stderr=subprocess.DEVNULL, text=True).strip()
            git('init')
            for name in reader.POLICY_PATHS:
                source = ROOT/name
                target = root/name
                target.parent.mkdir(parents=True, exist_ok=True)
                if source.is_dir():
                    shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
                else:
                    shutil.copyfile(source, target)
            git('add', '.')
            # Synthetic fixture commit exists only in this disposable repository.
            tree = git('write-tree')
            commit = git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit-tree', tree, '-m', 'fixture')
            git('checkout', '--detach', commit)
            git('remote', 'add', 'origin', 'https://github.com/dbpedia/kg-catalog.git')
            sentinel = root/'unexpected-hook'
            hook = root/'monitor'
            hook.write_text('#!/bin/sh\ntouch "'+str(sentinel)+'"\n')
            hook.chmod(0o700)
            git('config', 'core.fsmonitor', str(hook))
            with patch.object(reader, 'CODEX', root), patch.object(reader, '__file__', root/'scripts/dbpedia_catalog_read.py'), patch.object(reader, 'load_config', return_value=((), root, commit)), patch.object(reader.Path, 'cwd', return_value=root):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(reader.main(['github-read', 'backend', 'preflight']), 0)
                for name in ('AGENTS.override.md', '.codex/config.toml', '.agents/skills/extra/SKILL.md'):
                    target = root/name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text('unreviewed')
                    with contextlib.redirect_stderr(io.StringIO()):
                        self.assertEqual(reader.main(['github-read', 'backend', 'preflight']), 1)
                    target.unlink()
                    if name.startswith('.codex'):
                        target.parent.rmdir()
                    if name.startswith('.agents/skills/extra'):
                        target.parent.rmdir()
            self.assertFalse(sentinel.exists())
