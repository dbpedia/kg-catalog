import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import requests

SCRIPT = Path(__file__).resolve().parents[1] / 'knowledge-graphs/dbnary/dbnary_release_auto_update.py'
spec = importlib.util.spec_from_file_location('dbnary', SCRIPT)
dbnary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dbnary)


class ReleaseSizeTests(unittest.TestCase):
    def test_only_successful_file_size_is_recorded(self):
        for status, length, expected in [(503, '123', None), (302, '42', None), (200, '456', 456), (200, None, None), (200, 'invalid', None)]:
            with self.subTest(status=status, length=length):
                response = requests.Response()
                response.status_code = status
                if length is not None:
                    response.headers['Content-Length'] = length
                with patch.object(dbnary.requests, 'get', return_value=Mock(text='en_dbnary_ontolex_20270101.ttl.bz2')), patch.object(dbnary.requests, 'head', return_value=response) as head:
                    release = dbnary.get_available_versions('en_dbnary_ontolex_')[0]
                    self.assertEqual(release['size'], expected)
                    head.assert_called_once_with(release['url'], allow_redirects=True, timeout=20)
