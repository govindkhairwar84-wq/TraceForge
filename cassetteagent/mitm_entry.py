"""Top-level mitmproxy entry. `mitmdump -s cassetteagent/mitm_entry.py`. No relative imports; no logic change."""
import os, sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root (parent's parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from cassetteagent.proxy import addons, load  # noqa: E402,F401  (mitmproxy reads these)
