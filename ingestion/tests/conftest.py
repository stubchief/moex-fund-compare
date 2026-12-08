"""Makes ingestion modules importable the same way the scripts import each other."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
