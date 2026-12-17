"""Load an isolated copy of `orchestration_metrics.py` and the `metrics_report.py` bound to that copy.

A proof that patches the library's path constants or functions on its own copy needs the report tool's
`om.` references to reach the same copy: `import orchestration_metrics` inside the report tool resolves to
whatever `sys.modules` holds while it loads, so the isolated copy sits there for that one load.
"""
import importlib.util
import os
import sys

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(TOOLS, filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load(tag):
    """(om, mr): both modules are fresh copies named for `tag`; `mr.om` is `om`."""
    if TOOLS not in sys.path:
        sys.path.insert(0, TOOLS)
    om = _load("orchestration_metrics_" + tag, "orchestration_metrics.py")
    saved = sys.modules.get("orchestration_metrics")
    sys.modules["orchestration_metrics"] = om
    try:
        mr = _load("metrics_report_" + tag, "metrics_report.py")
    finally:
        if saved is None:
            del sys.modules["orchestration_metrics"]
        else:
            sys.modules["orchestration_metrics"] = saved
    return om, mr
