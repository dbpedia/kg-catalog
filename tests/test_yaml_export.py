import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import export_yaml_catalog


class ExportOutputSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / 'catalog'
        self.metadata = self.repo / 'knowledge-graphs' / 'example' / 'metadata.yaml'
        self.metadata.parent.mkdir(parents=True)
        self.metadata.write_text('id: example\n', encoding='utf-8')

    def test_rejects_output_inside_knowledge_graphs_before_deleting_source(self):
        output = self.metadata.parent / 'export'

        with self.assertRaisesRegex(ValueError, 'inside knowledge-graphs'):
            export_yaml_catalog.export(self.repo, output, make_zip=False, validate=False)

        self.assertEqual(self.metadata.read_text(encoding='utf-8'), 'id: example\n')

    def test_rejects_output_that_contains_repository(self):
        with self.assertRaisesRegex(ValueError, 'contain the repository'):
            export_yaml_catalog.export(self.repo, self.root, make_zip=False, validate=False)

        self.assertTrue(self.metadata.is_file())

    def test_allows_output_outside_knowledge_graphs(self):
        output = self.root / 'export'

        export_yaml_catalog.export(self.repo, output, make_zip=False, validate=False)

        self.assertEqual(
            (output / 'knowledge-graphs' / 'example' / 'metadata.yaml').read_text(encoding='utf-8'),
            'id: example\n',
        )
        self.assertTrue(self.metadata.is_file())


if __name__ == '__main__':
    unittest.main()
