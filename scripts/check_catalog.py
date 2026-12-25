#!/usr/bin/env python3
"""Validate the KG Catalog's YAML metadata offline.

Run from the repository root: python3 -B scripts/check_catalog.py
Or point to a clone: python3 -B scripts/check_catalog.py --repo /path/to/kg-catalog

The check reuses the YAML exporter (YAML parsing and directory/ID matching) and
writes its output to a disposable temporary directory that is always removed.
It never modifies the repository and makes no network requests.
"""
import argparse
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from export_yaml_catalog import export


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--repo', type=Path, default=Path('.'),
                        help='Local KG catalog repository root (default: current directory)')
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    try:
        with tempfile.TemporaryDirectory(prefix='kg-catalog-check-') as tmp_dir:
            export(repo, Path(tmp_dir) / 'export', make_zip=False, validate=True)
    except Exception as e:
        print(f'FAILED: {type(e).__name__}: {e}', file=sys.stderr)
        print('Fix the file named above and rerun: python3 -B scripts/check_catalog.py', file=sys.stderr)
        return 1
    count = len(list((repo / 'knowledge-graphs').glob('*/metadata.yaml')))
    print(f'OK: {count} metadata.yaml files parsed; directory names match ids.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
