"""Print texts that a catalog lacks: python scripts/i18n_missing.py de"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
from opstend import i18n
from test_i18n import server_templates, web_templates

lang = sys.argv[1] if len(sys.argv) > 1 else "de"
catalog = i18n.catalog(lang)
for text in sorted((server_templates() | web_templates()) - catalog.keys()):
    print(json.dumps(text, ensure_ascii=False))
