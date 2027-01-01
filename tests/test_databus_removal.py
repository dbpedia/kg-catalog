from contextlib import redirect_stdout
import io
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
GROUP = "https://databus.dbpedia.org/account/group"
ARTIFACT = GROUP + "/core"
VERSIONS = [ARTIFACT + "/1", ARTIFACT + "/2"]


class DatabusRemoval(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.delete = self.enterContext(patch("requests.delete"))
        sparql = Mock()
        self.enterContext(patch.dict(sys.modules, {"SPARQLWrapper": sparql}))
        self.query = sparql.SPARQLWrapper.return_value.query

    def run_script(self, script, *args):
        argv = [script, "account", "group", *args, "test-key"]
        self.query.return_value.convert.side_effect = [
            {"results": {"bindings": [{"version": {"value": uri}} for uri in VERSIONS]}},
            {"results": {"bindings": [{"artifact": {"value": ARTIFACT}}]}},
        ]

        with patch.object(sys, "argv", argv), patch("builtins.input", return_value="yes"):
            runpy.run_path(str(SCRIPTS / script), run_name="__main__")

    def test_version_rejection_exits_without_done_message(self):
        self.delete.return_value = Mock(status_code=403, text="Forbidden")
        with self.assertRaises(SystemExit) as exit_status:
            self.run_script("remove_version.py", "core", "1")
        self.assertEqual(exit_status.exception.code, 1)
        self.assertIn("403", self.output.getvalue())
        self.assertNotIn("Done.", self.output.getvalue())

    def test_group_stops_at_first_rejection(self):
        resources = VERSIONS + [ARTIFACT, GROUP]
        for index, uri in enumerate(resources):
            with self.subTest(rejected=uri):
                self.delete.reset_mock()
                self.query.reset_mock()
                self.delete.side_effect = [
                    Mock(status_code=503 if resource == uri else 204) for resource in resources
                ]
                with self.assertRaises(SystemExit) as exit_status:
                    self.run_script("remove_group.py")
                self.assertEqual(exit_status.exception.code, 1)
                if uri in VERSIONS:
                    self.query.assert_called_once()
                self.assertEqual([call.args[0] for call in self.delete.call_args_list], resources[:index + 1])
                self.assertNotIn("All deletions completed successfully", self.output.getvalue())

    def test_successful_deletions_accept_200_and_204(self):
        for status in (200, 204):
            self.delete.reset_mock()
            self.delete.return_value = Mock(status_code=status)
            self.run_script("remove_version.py", "core", "1")
            self.delete.assert_called_once()
            self.assertEqual(self.delete.call_args.args[0], VERSIONS[0])
        self.delete.reset_mock()
        self.delete.side_effect = [Mock(status_code=code) for code in (200, 204, 200, 204)]
        self.run_script("remove_group.py")
        self.assertEqual([call.args[0] for call in self.delete.call_args_list], VERSIONS + [ARTIFACT, GROUP])
        self.assertIn("All deletions completed successfully", self.output.getvalue())
