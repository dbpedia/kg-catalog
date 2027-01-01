import contextlib
import hashlib
import io
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import check_catalog


def snapshot(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


class CheckCatalog(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name)
        self.write("alpha", "id: alpha\nname: Alpha\n")
        self.write("beta", "id: beta\nname: Beta\n")

    def write(self, directory, text):
        path = self.repo / "knowledge-graphs" / directory / "metadata.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run_check(self):
        out, err = io.StringIO(), io.StringIO()
        created = []
        real = tempfile.TemporaryDirectory

        def recording(*args, **kwargs):
            tmp = real(*args, **kwargs)
            created.append(Path(tmp.name))
            return tmp

        def refuse(*args, **kwargs):
            raise AssertionError("network access attempted")

        with patch.object(check_catalog.tempfile, "TemporaryDirectory", recording), \
                patch.object(socket, "create_connection", refuse), \
                patch.object(socket.socket, "connect", refuse), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = check_catalog.main(["--repo", str(self.repo)])
        return code, out.getvalue(), err.getvalue(), created

    def assert_clean_and_untouched(self, before, created):
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].exists(), "temporary output was not removed")
        self.assertEqual(snapshot(self.repo), before)

    def test_valid_metadata_passes(self):
        before = snapshot(self.repo)
        code, out, err, created = self.run_check()
        self.assertEqual(code, 0, err)
        self.assertIn("OK: 2 metadata.yaml files", out)
        self.assert_clean_and_untouched(before, created)

    def test_malformed_yaml_fails_and_names_file(self):
        self.write("beta", "id: beta\nname: [unclosed\n")
        before = snapshot(self.repo)
        code, out, err, created = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("FAILED", err)
        self.assertIn("Invalid YAML", err)
        self.assertIn("beta", err)
        self.assert_clean_and_untouched(before, created)

    def test_id_directory_mismatch_fails(self):
        self.write("beta", "id: gamma\nname: Beta\n")
        before = snapshot(self.repo)
        code, out, err, created = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("KG ID mismatch", err)
        self.assertIn("'gamma' != 'beta'", err)
        self.assert_clean_and_untouched(before, created)

    def test_non_mapping_yaml_fails(self):
        self.write("beta", "- just\n- a list\n")
        code, out, err, created = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("Not a YAML mapping", err)

    def test_missing_catalog_directory_fails(self):
        empty = Path(self._tmp.name) / "empty"
        empty.mkdir()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = check_catalog.main(["--repo", str(empty)])
        self.assertEqual(code, 1)
        self.assertIn("No knowledge-graphs directory", err.getvalue())


if __name__ == "__main__":
    unittest.main()
