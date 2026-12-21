"""Root entry point so ``streamlit run app.py`` works with or without editable install."""

from __future__ import annotations

import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from energy_consumption.dashboard import main  # noqa: E402

if __name__ == "__main__":
    main()
