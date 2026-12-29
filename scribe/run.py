"""Start Scribe by file path, so a repo's own folders can never be imported instead."""

import sys
from pathlib import Path

sys.path[0] = str(Path(__file__).resolve().parents[1])

from scribe.__main__ import main  # noqa: E402

raise SystemExit(main(sys.argv[1:]))
