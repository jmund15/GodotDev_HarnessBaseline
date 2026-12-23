"""Proof for doc_warning_check.sh: a stub `dotnet` (a function loaded through BASH_ENV, since Git Bash orders its own PATH)
plays a clean build, a build whose compile found a broken doc comment, a failed build and a build that leaves no
diagnostics file. A stub build prints no warning, as an up-to-date build prints none, so each answer comes from the
file the compile wrote. The project file name is read from the script's own PROJ line, so the proof names no project.
No real build runs."""
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _sidecar_launch import launch_env, run_bash  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".claude" / "scripts" / "doc_warning_check.sh"

DOTNET = r'''dotnet() {
  mkdir -p obj/Debug
  case "$STUB_MODE" in
    clean) echo '{"runs": [{"results": []}]}' > obj/Debug/doc_diagnostics.sarif ;;
    defect) printf '{"runs": [{"results": [{"ruleId": "CS1574", "level": "warning", "message": {"text": "planted cref"}, "locations": [{"physicalLocation": {"artifactLocation": {"uri": "%s"}, "region": {"startLine": 3, "startColumn": 5}}}]}]}]}\n' "$STUB_URI" > obj/Debug/doc_diagnostics.sarif ;;
    fail) echo 'planted error CS0103'; return 1 ;;
    undeclared) rm -f obj/Debug/doc_diagnostics.sarif ;;
  esac
}
'''


def contract(temp_root):
    temp_root = Path(temp_root)
    tree = temp_root / "tree"
    script = tree / ".claude" / "scripts" / "doc_warning_check.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_bytes(SCRIPT.read_bytes())
    # The launcher's project path, read from the script itself.
    proj = re.search(r'^PROJ="\$REPO/([^"]+)"', SCRIPT.read_text(encoding="utf-8"), re.M).group(1)
    (tree / proj).write_text("<Project />\n", encoding="utf-8", newline="\n")
    for part in ("scripts/doc_defects.py", "tools/cli_usage.py"):
        target = tree / ".claude" / part
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / ".claude" / part).read_bytes())
    stub = temp_root / "dotnet_stub.sh"
    stub.write_text(DOTNET, encoding="utf-8", newline="\n")
    env = launch_env(temp_root, BASH_ENV=str(stub), STUB_URI=(tree / "Thing.cs").as_uri())
    env["BASH_ENV"] = stub.as_posix()

    def answer(mode, *args):
        done = run_bash(script, tree, dict(env, STUB_MODE=mode), *args)
        return done.returncode, done.stdout + done.stderr

    code, out = answer("clean")
    assert code == 0 and "DOCS=OK" in out, (code, out[-300:])
    code, out = answer("defect")
    assert code == 1 and "FAILED_TEST=DocComment:Thing.cs:CS1574" in out, (code, out[-300:])
    code, out = answer("fail")
    assert code == 2 and "CS0103" in out and "DOCS=OK" not in out, (code, out[-300:])
    code, out = answer("undeclared")
    assert code == 2 and "DOCS=UNREAD" in out, (code, out[-300:])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="doc_warning_check_proof_") as tmp:
        contract(tmp)
    print("ok doc_warning_check.sh")
