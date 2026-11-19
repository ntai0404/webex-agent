"""One-command setup entrypoint for Webex Agent (`python setup.py`)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    from tools.webex_onboarding import main as onboarding_main

    return onboarding_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
