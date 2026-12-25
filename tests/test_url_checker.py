import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import yaml

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'check_url_update_yaml.py'


class UrlCheckerTests(unittest.TestCase):
    def test_head_and_get_statuses(self):
        cases = [(200, None, 'active'), (405, 200, 'active'),
                 (501, 206, 'active'), (405, 404, 'error'),
                 (404, None, 'error'), (403, None, 'error')]
        for head_status, get_status, expected in cases:
            with self.subTest(head=head_status, get=get_status):
                requests_seen = []

                class Handler(BaseHTTPRequestHandler):
                    def do_HEAD(self):
                        requests_seen.append(('HEAD', None))
                        self.send_response(head_status)
                        self.end_headers()

                    def do_GET(self):
                        requests_seen.append(('GET', self.headers.get('Range')))
                        self.send_response(get_status or 500)
                        self.end_headers()

                    def log_message(self, *args):
                        pass

                with HTTPServer(('127.0.0.1', 0), Handler) as server:
                    thread = threading.Thread(target=server.serve_forever)
                    thread.start()
                    try:
                        with tempfile.TemporaryDirectory() as directory:
                            path = Path(directory) / 'metadata.yaml'
                            url = f'http://127.0.0.1:{server.server_port}/data'
                            path.write_text(yaml.safe_dump({'id': 'example', 'artifacts': [
                                {'versions': [{'distributions': [{'file': url, 'status': 'pending'}]}]}]}))
                            subprocess.run([sys.executable, str(SCRIPT), str(path)],
                                           check=True, capture_output=True, text=True)
                            result = yaml.safe_load(path.read_text())
                            self.assertEqual(result['artifacts'][0]['versions'][0]['distributions'][0]['status'], expected)
                            self.assertEqual(result.get('databus-publish', False), expected == 'active')
                    finally:
                        server.shutdown()
                        thread.join()
                expected_requests = [('HEAD', None)]
                if get_status is not None:
                    expected_requests.append(('GET', 'bytes=0-0'))
                self.assertEqual(requests_seen, expected_requests)
