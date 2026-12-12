"""Pytest bootstrap: make the repository root importable regardless of the
rootdir/import-mode used to collect the unittest-style modules."""

import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
