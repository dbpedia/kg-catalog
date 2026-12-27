import sys
import unittest

sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1] / 'scripts'))
from select_previous_release import select


class ReleaseSelectorTests(unittest.TestCase):
    def test_pagination_limit_counts_only_monthly_releases(self):
        records = '[{"tagName":"v1.0"},{"tagName":"kg-catalog-2026-11"}]'
        self.assertEqual(select('kg-catalog-2026-12', records, '', limit=2),
                         ('comparison', 'kg-catalog-2026-11'))
