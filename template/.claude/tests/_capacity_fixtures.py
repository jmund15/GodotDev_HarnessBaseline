"""The planted provider-capacity world, re-exported from its owner: `tools/provider_capacity.py` writes the cache
format, so a proof of a cache reader imports that tool's writer rather than a second copy of its shapes."""
import os
import sys

_TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)

from provider_capacity import available_reading, write_capacity_cache  # noqa: E402,F401

__all__ = ["available_reading", "write_capacity_cache"]
