"""Write the sample executive brief to docs/sample_executive_brief.md."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.brief import build_executive_brief


def main() -> Path:
    out = Path(__file__).resolve().parent.parent / "docs" / "sample_executive_brief.md"
    out.write_text(build_executive_brief(), encoding="utf-8")
    return out


if __name__ == "__main__":
    main()
