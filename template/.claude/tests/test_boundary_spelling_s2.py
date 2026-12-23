"""Proof for X3 S2: a payload path in Git Bash `/c/...` spelling decides the same as its `C:/...` spelling.

Each case feeds one guard decision site the `/c/` form a Git Bash payload carries, against a real checkout on
disk, and asserts the same verdict the `C:/` form gets. Windows only: the spelling bug is Windows Python's.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from _platform_skip import skip_proof

HERE = Path(__file__).resolve().parent
HOOKS = HERE.parent / "hooks"
sys.path.insert(0, str(HOOKS))
import approving_gates  # noqa: E402
import composed_output_guard  # noqa: E402


def native(path):
    path = os.fspath(path).replace("\\", "/")
    return path[0].upper() + path[1:] if path[1:2] == ":" else path


def msys(path):
    path = os.fspath(path).replace("\\", "/")
    return "/" + path[0].lower() + path[2:] if path[1:2] == ":" else path


def check(label, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + label + ("" if ok else "  " + detail))
    return ok


def same(a, b):
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


def main():
    if os.name != "nt":
        skip_proof(Path(__file__).name, "Windows-only spelling proof")
    results = []
    root = Path(tempfile.mkdtemp(prefix="x3s2_boundary_")).resolve()
    (root / "plans").mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    os.environ["CLAUDE_PROJECT_DIR"] = native(root)
    spelled = msys(root)

    # approving_gates: the payload cwd is a /c/ spelling of the project root.
    got = approving_gates.trusted_root({"cwd": spelled})
    results.append(check("approving_gates.trusted_root: /c/ cwd is the project root",
                         got is not None and same(got, root), "got %r" % (got,)))

    # composed_output_guard: a ~/.claude path in /c/ form is the user-level Claude dir.
    user_file = os.path.join(os.path.expanduser("~"), ".claude", "x.json")
    results.append(check("composed_output_guard._in_user_claude: /c/ spelling of ~/.claude",
                         composed_output_guard._in_user_claude(msys(user_file))))

    failed = results.count(False)
    print("%d of %d cases failed" % (failed, len(results)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
