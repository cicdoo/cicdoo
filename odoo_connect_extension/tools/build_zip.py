#!/usr/bin/env python3
"""Build odoo_connect_extension-<version>.zip from the extension folder."""
import json
import sys
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else root
version = json.loads((root / 'manifest.json').read_text())['version']
target = out_dir / f'odoo_connect_extension-{version}.zip'
with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as z:
    for p in sorted(root.rglob('*')):
        rel = p.relative_to(root)
        if p.is_dir() or rel.parts[0] == 'tools' or p.suffix == '.zip' or '__pycache__' in rel.parts:
            continue
        z.write(p, rel.as_posix())
print(target)
